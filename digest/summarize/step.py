"""The summarize step: give each pending video an LLM summary, within budget, without crashing.

How one run goes:
1. Take the pending videos from the store, in the store's queue order.
2. For each one (at most MAX_SUMMARIES_PER_RUN): check our daily budget, send the YouTube URL
   to the first model that still has quota, check and clean the answer, store it.
3. No new video is started after MAX_SUMMARIZE_MINUTES, so the scheduled job always finishes
   and saves its work.
4. Every failure has one planned reaction (see handle_failure). Limits that affect the whole
   service (daily quota, rate limit, bad configuration) stop the step, so we never hammer the API.
   Problems with one video only affect that video.

The videos are updated in place. Every video that is left waiting gets a short status_detail
the page shows on its card, and the step returns an LlmReport for status.json.
"""

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from digest import store
from digest.config import Settings
from digest.models import QUEUED_DETAIL, KeyPoint, Summary, Video
from digest.summarize import gemini, prompt
from digest.summarize.budget import DailyBudget, video_cost_seconds
from digest.timeutil import format_time

log = logging.getLogger(__name__)

sleep = time.sleep  # tests replace these two so they do not wait
clock = time.monotonic

DEFAULT_RETRY_AFTER_SECONDS = 20  # when a rate limit answer does not say how long to wait
MAX_RETRY_AFTER_SECONDS = 60
SERVER_RETRY_PAUSE_SECONDS = 5  # when a server error does not say how long to wait
MAX_SERVER_RETRY_AFTER_SECONDS = 30
HANDOVER_AFTER_ATTEMPTS = 2  # see models_for
SERVER_FAILURES_BEFORE_STOP = 3  # this many videos in a row failing on the server side ends the step
REJECTIONS_BEFORE_STOP = 3  # see the safety net in handle_rejected_video
MIN_DESCRIPTION_CHARS = 200  # shorter descriptions are too thin to summarize from
MAX_TOOLS = 12
GENERIC_TOOLS = {"ai", "llm", "api", "gpt", "the cloud"}

# One short sentence per waiting reason, written for a visitor of the page.
DETAILS = {
    "no_api_key": "Summaries are switched off right now because no AI key is set.",
    "daily_quota": "Waiting for the free AI quota. It resets daily; the summary will be written then.",
    "rate_limited": "The AI service asked us to slow down. The summary will be written on the next run.",
    "llm_error": "The AI service had a problem with this video. It will try again on the next run.",
    "timeout": "The AI service took too long. It will be retried on the next run.",
    "setup_error": "Summaries are paused by a setup problem on our side. They resume once it is fixed.",
    "invalid_output": "The AI answer could not be used. It will try again on the next run.",
    "gave_up": "The summary could not be written after several tries.",
    "video_unavailable": "The AI could not open this video (it may be private, age restricted, removed or live).",
}

# One message per step state, shown as a notice on the page.
MESSAGES = {
    "no_api_key": "No Gemini API key is set, so new videos wait for a summary.",
    "daily_quota": "The free daily AI quota is used up. New summaries continue after it resets (midnight US Pacific time).",
    "rate_limited": "The AI service asked us to slow down. The remaining summaries will be written on the next run.",
    "server": "The AI service kept failing in this run. Summaries will be tried again on the next run.",
    "config": "Summaries are paused: the AI service did not accept our key, permissions or model name. A person has to fix the configuration.",
    "all_rejected": "Summaries are paused: the AI service refused every video in this run, which points to a problem on our side.",
}


class BudgetUsedUp(Exception):
    """Our own daily ceiling is reached. Handled like the provider's daily quota."""


@dataclass
class LlmReport:
    """What run.py needs from the step: the `llm` block of status.json and a few counts for the log."""

    budget: DailyBudget
    state: str = "ok"
    message: str | None = None
    model: str | None = None  # the model that answered last
    summarized: int = 0
    deferred: int = 0
    failed: int = 0
    summarized_ids: list[str] = field(default_factory=list)

    def status_block(self) -> dict:
        return {"state": self.state, "message": self.message, "model": self.model, **self.budget.status_fields()}


def make_client(api_key: str, model: str) -> gemini.GeminiClient:
    """The real client. A video call takes 20 s to 2 minutes; the client gives up after 180 s."""
    return gemini.GeminiClient(api_key, model, timeout=gemini.DEFAULT_TIMEOUT_SECONDS)


def summarize_pending(
    videos: list[Video],
    settings: Settings,
    previous_status: dict | None,
    now: datetime,
    client_factory: Callable[[str, str], object] | None = None,
) -> LlmReport:
    """Summarize pending videos in place and report how it went. Never raises for API problems.

    client_factory(api_key, model) builds the API client; tests pass a fake one.
    """
    client_factory = client_factory or make_client
    report = LlmReport(budget=DailyBudget.for_today(previous_status, videos, settings, now))
    queue = store.pending_videos(videos)
    if not settings.gemini_api_key:
        step = SummarizeRun(settings, report, client_factory, now)
        step.stop(queue, "no_api_key", "no_api_key", MESSAGES["no_api_key"])
        return report
    if not queue:
        return report
    SummarizeRun(settings, report, client_factory, now).go(queue)
    log.info(
        "Summaries: %d written, %d waiting, %d failed, state=%s, %d requests today",
        report.summarized, report.deferred, report.failed, report.state, report.budget.requests_today,
    )
    return report


class SummarizeRun:
    """The state of one pass over the queue: which models are out of quota, what failed in a row."""

    def __init__(self, settings: Settings, report: LlmReport, client_factory, now: datetime):
        self.settings = settings
        self.report = report
        self.budget = report.budget
        self.client_factory = client_factory
        self.now = format_time(now)
        self.clients: dict[str, object] = {}
        self.exhausted_models: set[str] = set()
        self.videos_tried = 0
        self.server_failures_in_row = 0
        self.any_video_worked = False
        self.held: list[Video] = []  # rejected videos waiting for the safety net decision
        self.stopped = False
        self.started = clock()

    # ---- the loop ------------------------------------------------------------------

    def go(self, queue: list[Video]) -> None:
        not_reached: list[Video] = []
        for position, video in enumerate(queue):
            rest = queue[position + 1:]
            if self.videos_tried >= self.settings.max_summaries_per_run:
                not_reached = queue[position:]
                self.requeue(not_reached)
                break
            if clock() - self.started > self.settings.max_summarize_minutes * 60:
                log.info("Summaries stop for this run: the %d minute time budget is used", self.settings.max_summarize_minutes)
                self.requeue(queue[position:])
                return  # held refusals also wait for the next run, to keep the job inside its time limit
            cost = video_cost_seconds(video.duration_seconds, self.settings.max_video_minutes)
            if not self.budget.may_request() or not self.budget.may_send_video(cost):
                log.info("Our daily AI budget is used up, stopping")
                self.stop([video, *rest, *self.held], "daily_quota", "daily_quota", MESSAGES["daily_quota"])
                return
            self.videos_tried += 1
            self.summarize_one(video, rest)
            if self.stopped:
                return
        # Fewer than REJECTIONS_BEFORE_STOP rejections and no success: too few to blame ourselves.
        self.release_held(not_reached)

    def summarize_one(self, video: Video, rest: list[Video]) -> None:
        video.last_attempt_at = self.now
        try:
            summary, model = self.ask(video, "video")
        except BudgetUsedUp:
            self.stop([video, *rest, *self.held], "daily_quota", "daily_quota", MESSAGES["daily_quota"])
            return
        except gemini.GeminiError as error:
            self.handle_failure(video, "video", error, rest)
            return
        self.store_summary(video, summary, "video", model)
        self.server_failures_in_row = 0
        if not self.any_video_worked:
            self.any_video_worked = True
            self.release_held(rest)

    # ---- one request, with at most one retry -------------------------------------------

    def ask(self, video: Video, mode: str) -> tuple[Summary, str]:
        """Try the models in order. A model that is out of daily quota is skipped for the rest of the run."""
        for model in self.models_for(video):
            if model in self.exhausted_models:
                continue
            try:
                return self.ask_with_one_retry(model, video, mode), model
            except gemini.GeminiError as error:
                if error.kind != gemini.DAILY_QUOTA:
                    raise
                log.warning("%s is out of its daily quota, trying the next model", model)
                self.exhausted_models.add(model)
        raise gemini.GeminiError(gemini.DAILY_QUOTA, "Every model is out of its daily quota")

    def models_for(self, video: Video) -> tuple[str, ...]:
        """Best model first. But when a video already failed in HANDOVER_AFTER_ATTEMPTS earlier runs
        because of server errors or timeouts, the next model in GEMINI_MODELS takes it over in this
        run, so its card does not stay empty for hours while the best model is overloaded.
        """
        models = self.settings.gemini_models
        keeps_failing = video.status_reason == "llm_error" and video.attempts >= HANDOVER_AFTER_ATTEMPTS
        if keeps_failing and len(models) > 1:
            log.info("%s failed %d times, handing it to %s", video.id, video.attempts, models[1])
            return models[1:]
        return models

    def ask_with_one_retry(self, model: str, video: Video, mode: str) -> Summary:
        try:
            return self.ask_once(model, video, mode)
        except gemini.GeminiError as error:
            if error.kind == gemini.RATE_LIMITED:
                pause = min(error.retry_after_seconds or DEFAULT_RETRY_AFTER_SECONDS, MAX_RETRY_AFTER_SECONDS)
            elif error.kind == gemini.SERVER and error.timed_out:
                raise  # waiting another full timeout would eat the run's time budget
            elif error.kind == gemini.SERVER:
                pause = min(error.retry_after_seconds or SERVER_RETRY_PAUSE_SECONDS, MAX_SERVER_RETRY_AFTER_SECONDS)
            elif error.kind == gemini.BAD_OUTPUT:
                pause = 0
            else:
                raise
            log.info("%s: %s (%s), trying once more in %d s", video.id, error.kind, error, pause)
            sleep(pause)
            return self.ask_once(model, video, mode)

    def ask_once(self, model: str, video: Video, mode: str) -> Summary:
        """One HTTP request: count it, send it, check the answer, log one line."""
        end_offset = self.end_offset(video) if mode == "video" else None
        cost = video_cost_seconds(video.duration_seconds, self.settings.max_video_minutes) if mode == "video" else 0
        if not self.budget.may_request() or not self.budget.may_send_video(cost):
            raise BudgetUsedUp()
        self.budget.record_request()  # video seconds count only once a summary is written
        client = self.client(model)
        started = clock()
        result, input_tokens = "ok", "-"
        try:
            if mode == "video":
                data, usage = client.summarize_video(
                    video.url,
                    prompt.build_video_prompt(video.title, video.channel_name, video.description),
                    prompt.VIDEO_SYSTEM_INSTRUCTION,
                    prompt.SUMMARY_SCHEMA,
                    fps=choose_fps(video.duration_seconds),
                    end_offset_seconds=end_offset,
                )
            else:
                data, usage = client.summarize_text(
                    prompt.build_description_prompt(video.title, video.channel_name, video.description),
                    prompt.DESCRIPTION_SYSTEM_INSTRUCTION,
                    prompt.SUMMARY_SCHEMA,
                )
            input_tokens = usage.input_tokens
            try:
                return clean_summary(
                    data,
                    time_limit=end_offset or video.duration_seconds,
                    model=model,
                    created_at=self.now,
                    coverage={"end_seconds": end_offset} if end_offset else None,
                )
            except ValueError as error:
                raise gemini.GeminiError(gemini.BAD_OUTPUT, f"Answer failed our checks: {error}") from None
        except gemini.GeminiError as error:
            result = error.kind
            raise
        finally:
            log.info(
                "%s model=%s mode=%s %.1fs input_tokens=%s result=%s",
                video.id, model, mode, clock() - started, input_tokens, result,
            )

    def client(self, model: str):
        if model not in self.clients:
            self.clients[model] = self.client_factory(self.settings.gemini_api_key, model)
        return self.clients[model]

    def end_offset(self, video: Video) -> int | None:
        """For a video longer than MAX_VIDEO_MINUTES, only the first part is sent."""
        limit = self.settings.max_video_minutes * 60
        if video.duration_seconds is not None and video.duration_seconds > limit:
            return limit
        return None

    # ---- what each failure means ----------------------------------------------------

    def handle_failure(self, video: Video, mode: str, error: gemini.GeminiError, rest: list[Video]) -> None:
        kind = error.kind
        log.warning("%s: %s in %s mode: %s", video.id, kind, mode, error)
        if kind == gemini.DAILY_QUOTA:
            self.stop([video, *rest, *self.held], "daily_quota", "daily_quota", MESSAGES["daily_quota"])
        elif kind == gemini.RATE_LIMITED:
            self.stop([video], "rate_limited", "rate_limited", MESSAGES["rate_limited"])
        elif kind == gemini.CONFIG:
            self.stop([video, *rest, *self.held], "error", "llm_error", MESSAGES["config"], DETAILS["setup_error"])
        elif kind == gemini.REJECTED and mode == "video":
            self.handle_rejected_video(video, rest)
        elif kind == gemini.REJECTED:
            self.fail(video, "video_unavailable")
        elif kind == gemini.SERVER:
            self.count_failed_attempt(video, "llm_error", DETAILS["timeout"] if error.timed_out else None)
            self.server_failures_in_row += 1
            if self.server_failures_in_row >= SERVER_FAILURES_BEFORE_STOP:
                self.finish("error", MESSAGES["server"])
        else:  # BAD_OUTPUT, including answers that failed our checks
            self.count_failed_attempt(video, "invalid_output")

    def handle_rejected_video(self, video: Video, rest: list[Video]) -> None:
        """The model refused this video (HTTP 400): usually private, age restricted, removed or live.

        Safety net: when the first videos of a run are all refused and nothing has worked yet, the
        likelier cause is our own request, not bad videos. So the first refusals are held back, and
        when REJECTIONS_BEFORE_STOP of them pile up the step stops instead of failing good videos.
        Only videos never tried before are held, so a truly unwatchable video cannot block the queue.
        """
        if self.any_video_worked or video.attempts > 0:
            self.summarize_from_description(video, rest)
            return
        self.held.append(video)
        if len(self.held) >= REJECTIONS_BEFORE_STOP:
            held, self.held = self.held, []
            for held_video in held:
                held_video.attempts += 1
            self.stop(held, "error", "llm_error", MESSAGES["all_rejected"], DETAILS["setup_error"])

    def release_held(self, rest: list[Video]) -> None:
        """The held refusals were about those videos after all: try their descriptions."""
        while self.held and not self.stopped:
            video = self.held.pop(0)
            self.summarize_from_description(video, rest)

    def summarize_from_description(self, video: Video, rest: list[Video]) -> None:
        """Fallback when the model cannot watch a video: summarize its title and description."""
        if len((video.description or "").strip()) < MIN_DESCRIPTION_CHARS:
            self.fail(video, "video_unavailable")
            return
        try:
            summary, model = self.ask(video, "description")
        except BudgetUsedUp:
            self.stop([video, *rest, *self.held], "daily_quota", "daily_quota", MESSAGES["daily_quota"])
            return
        except gemini.GeminiError as error:
            self.handle_failure(video, "description", error, rest)
            return
        self.store_summary(video, summary, "description", model)

    # ---- writing results onto the video ------------------------------------------------

    def store_summary(self, video: Video, summary: Summary, mode: str, model: str) -> None:
        video.summary = summary
        video.summary_status = "ok"
        video.summary_mode = mode
        video.status_reason = None
        video.status_detail = None
        video.attempts += 1
        video.last_attempt_at = self.now
        if mode == "video":
            self.budget.record_video_summary(video)
        self.report.model = model
        self.report.summarized += 1
        self.report.summarized_ids.append(video.id)

    def count_failed_attempt(self, video: Video, reason: str, detail: str | None = None) -> None:
        """A try that did not work. After MAX_ATTEMPTS tries the video is given up."""
        video.attempts += 1
        if video.attempts >= self.settings.max_attempts:
            self.fail(video, reason, DETAILS["gave_up"], count_attempt=False)
        else:
            self.wait(video, reason, detail or DETAILS[reason])

    def fail(self, video: Video, reason: str, detail: str | None = None, count_attempt: bool = True) -> None:
        if count_attempt:
            video.attempts += 1
        video.summary_status = "failed"
        video.status_reason = reason
        video.status_detail = detail or DETAILS[reason]
        self.report.failed += 1

    def wait(self, video: Video, reason: str, detail: str) -> None:
        video.summary_status = "pending"
        video.status_reason = reason
        video.status_detail = detail
        self.report.deferred += 1

    def stop(self, videos: list[Video], state: str, reason: str, message: str, detail: str | None = None) -> None:
        """End the step: every listed video waits with the same reason."""
        for video in videos:
            if video.summary_status == "pending":
                self.wait(video, reason, detail or DETAILS[reason])
        self.finish(state, message)

    def finish(self, state: str, message: str) -> None:
        self.report.state = state
        self.report.message = message
        self.stopped = True

    def requeue(self, videos: list[Video]) -> None:
        """Videos this run did not reach. A wait reason from an earlier run would now be stale."""
        for video in videos:
            if video.status_reason in ("no_api_key", "daily_quota", "rate_limited"):
                video.status_reason = "not_started"
                video.status_detail = QUEUED_DETAIL


def choose_fps(duration_seconds: int | None) -> float:
    """Frames per second sent to the model. Fewer frames for longer videos keeps the token cost flat."""
    if duration_seconds is not None and duration_seconds <= 10 * 60:
        return 1.0
    if duration_seconds is not None and duration_seconds <= 30 * 60:
        return 0.5
    return 0.2


# ---- checking the answer -----------------------------------------------------------------


def clean_summary(data: dict, *, time_limit: int | None, model: str, created_at: str, coverage: dict | None) -> Summary:
    """Check and tidy a model answer. Raises ValueError when it is not usable.

    The API enforces our JSON schema, but we still check: a schema cannot stop an empty
    sentence, a timestamp past the end of the video, or a generic word listed as a tool.
    """
    tldr = _text(data.get("tldr"))
    if not tldr:
        raise ValueError("tldr is empty")

    key_points = []
    for item in data.get("key_points") or []:
        if isinstance(item, dict) and _text(item.get("text")):
            key_points.append(KeyPoint(text=_text(item["text"]), t=_timestamp(item.get("timestamp_seconds"), time_limit)))
    if len(key_points) < 3:
        raise ValueError(f"{len(key_points)} usable key points, need 3 to 5")

    topic = _text(data.get("topic"))
    if topic not in prompt.TOPICS:
        raise ValueError(f"unknown topic {topic!r}")

    return Summary(
        tldr=tldr,
        key_points=key_points[:5],
        tools=clean_tools(data.get("tools")),
        topic=topic,
        watch_if=_text(data.get("watch_if")) or None,
        model=model,
        created_at=created_at,
        coverage=coverage,
    )


def clean_tools(tools) -> list[str]:
    """Strip, drop generic words and duplicates (ignoring case), keep at most MAX_TOOLS."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for tool in tools if isinstance(tools, list) else []:
        name = _text(tool)
        key = name.lower()
        if not name or key in GENERIC_TOOLS or key in seen:
            continue
        seen.add(key)
        cleaned.append(name)
    return cleaned[:MAX_TOOLS]


def _timestamp(value, time_limit: int | None) -> int | None:
    """A timestamp we can link to, or None when it is missing or outside the video."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    seconds = int(value)
    if seconds < 0 or (time_limit is not None and seconds > time_limit):
        return None
    return seconds


def _text(value) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""
