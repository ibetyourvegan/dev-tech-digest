"""The summarize step: give each pending video an LLM summary, within budget, without crashing.

How one run goes:
1. Take the pending videos from the store, in the store's queue order.
2. For each one (at most MAX_SUMMARIES_PER_RUN): check our daily budget, then walk down the model
   ladder (GEMINI_MODELS, best first) until one model gives a usable answer; check, clean, store it.
3. A model that cannot serve is skipped. For the rest of the quota day when its daily quota is used
   up or it cannot be used with our key (remembered in status.json, see budget.py). For the rest of
   this run when it is busy: rate limited after one retry, timed out, or failing on the server side
   SERVER_FAILURES_BEFORE_SKIP times. When no model is left, the step stops.
4. No new video is started after MAX_SUMMARIZE_MINUTES, so the scheduled job always finishes
   and saves its work.
5. Rewrite pass: when a weaker model had to write a summary, whatever is left of the run's limits
   after the pending videos is used to have a better model write it again. A summary written from
   the description only (the model could not open the video at that moment: a premiere, a stream
   that was still being processed) is written again from the video on a later run, while attempts
   are left.

Every failure has one planned reaction (see ask and handle_failure). Problems with one video only
affect that video: a refusal, an unusable answer or a video the API cannot open is counted against
that video, and the loop goes on. Only four things stop the step for every video: a key the API
does not accept, our own daily ceiling, no model of the ladder being left to ask, and the safety
net (the first videos of a run are all refused, see handle_rejected_video). Anything unexpected is
caught in summarize_pending, so the run still saves its work. A run that could write nothing, or
could not open a single video, says so in its status (see close).
The videos are updated in place. Every video that is left waiting gets a short status_detail the
page shows on its card, and the step returns an LlmReport for status.json.
"""

import logging
import math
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
SERVER_FAILURES_BEFORE_SKIP = 2  # a model failing this often on the server side is skipped for the run
REJECTIONS_BEFORE_STOP = 3  # see the safety net in handle_rejected_video
REWRITE_RESERVE_SECONDS = 3 * 3600  # of today's video budget, kept free for new videos (see the rewrite pass)
MIN_DESCRIPTION_CHARS = 200  # shorter descriptions are too thin to summarize from
MAX_TOOLS = 12
GENERIC_TOOLS = {"ai", "llm", "api", "gpt", "the cloud"}
# Length caps for the answer. The prompt asks for at most 30 words (tldr) and 22 words (a key
# point); the longest real answers so far were 224, 165, 145 and 31 characters. Text far past
# these caps is not a summary any more, so a long tldr or key point makes the answer unusable,
# while a long watch_if or tool name is only dropped.
MAX_TLDR_CHARS = 400
MAX_POINT_CHARS = 300
MAX_WATCH_IF_CHARS = 240
MAX_TOOL_CHARS = 60

# One short sentence per waiting reason, written for a visitor of the page.
DETAILS = {
    "no_api_key": "Summaries are switched off right now because no AI key is set.",
    "daily_quota": "Waiting for the free AI quota. It resets daily; the summary will be written then.",
    "rate_limited": "The AI service asked us to slow down. The summary will be written on the next run.",
    "llm_error": "The AI service had a problem with this video. It will try again on the next run.",
    "busy": "The AI service was too busy. It will try again on the next run.",
    "timeout": "The AI service took too long. It will be retried on the next run.",
    "setup_error": "Summaries are paused by a setup problem on our side. They resume once it is fixed.",
    "invalid_output": "The AI answer could not be used. It will try again on the next run.",
    "gave_up": "The summary could not be written after several tries.",
    "video_unavailable": "The AI could not open this video (it may be private, age restricted, removed or live).",
    "video_unavailable_yet": "The AI could not open this video yet (it may be a premiere or a live stream). It will try again on the next run.",
}

# One message per step state, shown as a notice on the page.
MESSAGES = {
    "no_api_key": "No Gemini API key is set, so new videos wait for a summary.",
    "daily_quota": "Today's free AI quota is used up. New summaries continue after the reset (midnight US Pacific time).",
    "rate_limited": "The AI service asked us to slow down. The remaining summaries will be written on the next run.",
    "server": "The AI service was too busy in this run. Summaries will be tried again on the next run.",
    "config": "Summaries are paused: the AI service did not accept our key, permissions or model name. A person has to fix the configuration.",
    "all_rejected": "Summaries are paused: the AI service refused every video in this run, which points to a problem on our side.",
    "unusable": "No summary could be written in this run because the AI answers were unusable. The videos will be tried again on the next run.",
    "no_video_opened": "The AI service could not open any of the videos it was asked about in this run. Summaries are written from the video descriptions until it can.",
    "unexpected": "Summaries stopped early in this run because of an unexpected error on our side. They will be tried again on the next run.",
}


class BudgetUsedUp(Exception):
    """Our own daily ceiling is reached. Handled like the provider's daily quota."""


class NoModelLeft(Exception):
    """No model of the ladder can take a request any more in this run."""


@dataclass
class LlmReport:
    """What run.py needs from the step: the `llm` block of status.json and a few counts for the log."""

    budget: DailyBudget
    state: str = "ok"
    message: str | None = None
    model: str | None = None  # the model that answered last
    summarized: int = 0
    rewritten: int = 0  # summaries written again by a better model
    deferred: int = 0
    failed: int = 0
    summarized_ids: list[str] = field(default_factory=list)  # new summaries only, not rewrites
    # For the daily digest that runs after the step: it must not ask a model the step skipped
    # for the rest of this run, and it is not asked at all when the step used up the run's time.
    skipped_models: list[str] = field(default_factory=list)  # sorted
    out_of_time: bool = False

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
    """Summarize pending videos in place and report how it went. Never raises.

    client_factory(api_key, model) builds the API client; tests pass a fake one.
    """
    client_factory = client_factory or make_client
    report = LlmReport(budget=DailyBudget.for_today(previous_status, videos, settings, now))
    queue = store.pending_videos(videos)
    step = SummarizeRun(settings, report, client_factory, now)
    if not settings.gemini_api_key:
        step.stop(queue, "no_api_key", "no_api_key", MESSAGES["no_api_key"])
        return report
    try:
        step.go(queue)
        if not step.stopped:
            step.rewrite_with_better_models(videos)
        step.close()
    except Exception:
        # A bug of ours, or an answer we did not plan for, must not lose the whole run: the videos
        # fetched in this run and the request count so far are still saved.
        log.exception("Summaries stopped early because of an unexpected error")
        report.state = "error"
        report.message = MESSAGES["unexpected"]
    report.skipped_models = sorted(step.skipped_this_run)
    report.out_of_time = step.out_of_time()
    log.info(
        "Summaries: %d written, %d rewritten, %d waiting, %d failed, state=%s, %d requests today",
        report.summarized, report.rewritten, report.deferred, report.failed, report.state,
        report.budget.requests_today,
    )
    return report


class SummarizeRun:
    """The state of one pass over the queue: which models are skipped for this run, and why."""

    def __init__(self, settings: Settings, report: LlmReport, client_factory, now: datetime, *, logger=log):
        # A paste runs in a public log where provider errors and tracebacks must stay private.
        self.log = logger
        self.video_requested = False
        self.last_failure_busy = False
        self.settings = settings
        self.report = report
        self.budget = report.budget
        self.client_factory = client_factory
        self.now = format_time(now)
        self.clients: dict[str, object] = {}
        self.skipped_this_run: dict[str, str] = {}  # model -> the failure kind that made us skip it
        self.server_failures: dict[str, int] = {}  # model -> server-side failures in this run
        self.videos_tried = 0
        self.any_video_worked = False
        self.unopened = 0  # video requests answered with "cannot open this video" in this run
        self.if_nothing_written: str | None = None  # the notice if the run ends without a summary (see close)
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
            if self.out_of_time():
                self.log.info("Summaries stop for this run: the %d minute time budget is used", self.settings.max_summarize_minutes)
                self.requeue(queue[position:])
                return  # held refusals also wait for the next run, to keep the job inside its time limit
            cost = video_cost_seconds(video.duration_seconds, self.settings.max_video_minutes)
            if not self.budget.may_request() or not self.budget.may_send_video(cost):
                self.log.info("Our daily AI budget is used up, stopping")
                self.stop([video, *rest, *self.held], "daily_quota", "daily_quota", MESSAGES["daily_quota"])
                return
            self.videos_tried += 1
            self.summarize_one(video, rest)
            if self.stopped:
                return
        # Fewer than REJECTIONS_BEFORE_STOP rejections and no success: too few to blame ourselves.
        self.release_held(not_reached)

    def summarize_one(self, video: Video, rest: list[Video]) -> None:
        last_attempt_at, video.last_attempt_at = video.last_attempt_at, self.now
        try:
            summary, model = self.ask(video, "video")
        except BudgetUsedUp:
            self.stop([video, *rest, *self.held], "daily_quota", "daily_quota", MESSAGES["daily_quota"])
            return
        except NoModelLeft:
            video.last_attempt_at = last_attempt_at  # nothing was sent, so its place in the queue stays
            self.no_model_left([video, *rest, *self.held])
            return
        except gemini.GeminiError as error:
            self.handle_failure(video, "video", error, rest)
            return
        self.store_summary(video, summary, "video", model)
        if not self.any_video_worked:
            self.any_video_worked = True
            self.release_held(rest)

    def out_of_time(self) -> bool:
        return clock() - self.started > self.settings.max_summarize_minutes * 60

    # ---- the model ladder ----------------------------------------------------------------

    def usable(self, model: str) -> bool:
        """False for a model switched off for today or skipped for the rest of this run."""
        return not self.budget.is_off(model) and model not in self.skipped_this_run

    def ask(self, video: Video, mode: str, models: tuple[str, ...] | None = None) -> tuple[Summary, str]:
        """Walk down the ladder (best model first) until one model gives a usable answer.

        A model whose day is used up, or that cannot be used with our key, is switched off for the
        quota day. A rate limited model is skipped for the rest of this run, and so is a model that
        timed out or failed on the server side SERVER_FAILURES_BEFORE_SKIP times. A refusal or an
        unusable answer only moves on to the next model. A video the API cannot open ends the walk
        at once, because every other model would answer the same.

        When the walk ends without an answer it raises the last failure of the most telling sort:
        a refusal (or a video that cannot be opened) first, then an unusable answer, then a server
        failure that was not "busy" (a timeout, a 500, a failed interaction, a dropped connection),
        and a busy model (rate limited or 503) last; NoModelLeft when no model was asked. Why this
        order: a model that looked at the request tells us something about it, a busy model tells
        us nothing. On the free tier the best model can be busy for days, so a busy answer must
        never hide what a lower model said, or the same video would be asked again every hour.
        """
        refused = unusable = broken = busy = None  # the last failure of each sort met in this walk
        for model in self.settings.gemini_models if models is None else models:
            if not self.usable(model):
                continue
            if (refused or unusable or broken or busy) and self.out_of_time():
                break  # never start another model when the run's time is used
            try:
                summary = self.ask_with_one_retry(model, video, mode)
            except gemini.GeminiError as error:
                if error.kind in (gemini.DAILY_QUOTA, gemini.MODEL_UNAVAILABLE):
                    self.log.warning("%s is switched off for today (%s), trying the next model", model, error.kind)
                    if error.kind == gemini.MODEL_UNAVAILABLE:
                        self.log.warning("%s cannot be used with our API key: remove it from GEMINI_MODELS", model)
                    self.budget.switch_off(model, error.kind)
                elif error.kind == gemini.RATE_LIMITED:
                    self.log.info("%s is rate limited, skipping it for this run", model)
                    self.skipped_this_run[model] = gemini.RATE_LIMITED
                    busy = error
                elif error.kind == gemini.SERVER:
                    self.server_failures[model] = self.server_failures.get(model, 0) + 1
                    if error.timed_out or self.server_failures[model] >= SERVER_FAILURES_BEFORE_SKIP:
                        self.log.info("%s keeps failing on the server side, skipping it for this run", model)
                        self.skipped_this_run[model] = gemini.SERVER
                    if error.busy:
                        busy = error
                    else:
                        broken = error
                elif error.kind == gemini.BAD_OUTPUT:
                    unusable = error
                elif error.kind == gemini.REJECTED:
                    refused = error
                elif error.kind == gemini.VIDEO_UNAVAILABLE:
                    refused = error
                    break  # the other models would answer the same: one request instead of one per model
                else:  # CONFIG: the key itself is wrong, so no model will work
                    raise
                continue
            if refused:
                # An earlier model refused, yet this one answered, so the refusal was not about
                # the video. Logged, because a request shape that one model dislikes should
                # show up in the run log.
                self.log.warning("%s: refused by an earlier model, but %s answered in %s mode", video.id, model, mode)
            return summary, model
        if refused:
            raise refused
        if unusable:
            raise unusable
        if broken:
            raise broken
        if busy:
            raise busy
        raise NoModelLeft()

    def ask_with_one_retry(self, model: str, video: Video, mode: str) -> Summary:
        """A rate limit or an unusable answer gets one more try on the same model. A server error
        does not: the next model of the ladder is its retry."""
        try:
            return self.ask_once(model, video, mode)
        except gemini.GeminiError as error:
            if error.kind == gemini.RATE_LIMITED:
                pause = min(error.retry_after_seconds or DEFAULT_RETRY_AFTER_SECONDS, MAX_RETRY_AFTER_SECONDS)
            elif error.kind == gemini.BAD_OUTPUT:
                pause = 0
            else:
                raise
            self.log.info("%s: %s (%s), trying once more in %d s", video.id, error.kind, error, pause)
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
                self.video_requested = True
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
                    coverage=self.coverage(video, end_offset),
                )
            except ValueError as error:
                raise gemini.GeminiError(gemini.BAD_OUTPUT, f"Answer failed our checks: {error}") from None
        except gemini.GeminiError as error:
            result = error.kind
            raise
        except Exception as error:
            # An answer shape we did not plan for (or a bug in reading it) is treated like any
            # unusable answer: retry, then the next model. It must never end the run, but it
            # must be easy to find, so the full traceback goes to the run log.
            self.log.exception("%s: unexpected error while asking %s", video.id, model)
            result = gemini.BAD_OUTPUT
            raise gemini.GeminiError(gemini.BAD_OUTPUT, f"Unexpected reply: {type(error).__name__}") from error
        finally:
            self.log.info(
                "%s model=%s mode=%s %.1fs input_tokens=%s result=%s",
                video.id, model, mode, clock() - started, input_tokens, result,
            )

    def client(self, model: str):
        if model not in self.clients:
            self.clients[model] = self.client_factory(self.settings.gemini_api_key, model)
        return self.clients[model]

    def end_offset(self, video: Video) -> int | None:
        """For a video longer than MAX_VIDEO_MINUTES, only the first part is sent.

        A video of unknown length (from the public feed) is cut at the same limit, because it may
        be hours long. The API accepts an end offset past the end of a video (measured), so a
        short video is not harmed by it.
        """
        limit = self.settings.max_video_minutes * 60
        if video.duration_seconds is None or video.duration_seconds > limit:
            return limit
        return None

    @staticmethod
    def coverage(video: Video, end_offset: int | None) -> dict | None:
        """Stored only when the video is known to be longer than what was sent. For a video of
        unknown length we do not know that anything was cut, so nothing is stored."""
        if end_offset and video.duration_seconds is not None:
            return {"end_seconds": end_offset}
        return None

    # ---- what each failure means ----------------------------------------------------

    def handle_failure(self, video: Video, mode: str, error: gemini.GeminiError, rest: list[Video]) -> None:
        """The walk down the ladder ended without an answer; `error` is the failure it raised."""
        kind = error.kind
        self.last_failure_busy = error.busy or error.timed_out
        self.log.warning("%s: %s in %s mode: %s", video.id, kind, mode, error)
        if kind == gemini.RATE_LIMITED:
            # Not this video's fault, so no attempt is counted. The loop goes on: when no model
            # is left, the next video's walk raises NoModelLeft and that ends the step.
            self.wait(video, "rate_limited", DETAILS["rate_limited"])
            self.note("rate_limited", MESSAGES["rate_limited"])
        elif kind == gemini.CONFIG:
            self.stop([video, *rest, *self.held], "error", "llm_error", MESSAGES["config"], DETAILS["setup_error"])
        elif kind == gemini.VIDEO_UNAVAILABLE and mode == "video":
            # The API cannot open this video. No holding back as in the safety net: the text
            # request that follows proves whether our key works.
            self.unopened += 1
            self.summarize_from_description(video, rest)
        elif kind == gemini.REJECTED and mode == "video":
            self.handle_rejected_video(video, rest)
        elif kind in (gemini.REJECTED, gemini.VIDEO_UNAVAILABLE):
            # A text request was refused. We cannot prove that this is the video's fault, so it
            # counts as one failed attempt, and the video gets more chances on later runs.
            self.count_failed_attempt(video, "llm_error")
            self.if_nothing_written = self.if_nothing_written or MESSAGES["all_rejected"]
        elif kind == gemini.SERVER:
            if error.timed_out:
                self.count_failed_attempt(video, "llm_error", DETAILS["timeout"])
            elif error.busy:
                # Every model that was asked answered "busy" (503). That says nothing about this
                # video, so no attempt is counted: busy hours on the free tier must not push a
                # good video to "failed".
                self.wait(video, "llm_error", DETAILS["busy"])
            else:
                # A 500, a failed interaction or a dropped connection: counted, so one video
                # cannot be tried for ever.
                self.count_failed_attempt(video, "llm_error")
            self.note("error", MESSAGES["server"])
        else:  # BAD_OUTPUT, including answers that failed our checks
            self.count_failed_attempt(video, "invalid_output")
            self.if_nothing_written = self.if_nothing_written or MESSAGES["unusable"]

    def note(self, state: str, message: str) -> None:
        """A video had to wait because of the service, so the run must not report 'ok'. The loop goes on.

        Only the first such note is kept, and only while the state is still "ok": a state that
        stops the step (set by stop or finish) is never overwritten.
        """
        if self.report.state == "ok":
            self.report.state = state
            self.report.message = message

    def close(self) -> None:
        """The run is over. Two cases where "ok" would be untrue although nothing stopped the step:

        1. Nothing was written, and at least one video got an unusable answer or a refused text
           request. One such video among good ones is normal; a run with nothing else is not.
           This is decided here, at the end, so the order of the videos does not matter.
        2. Not one video could be opened, and REJECTIONS_BEFORE_STOP of them or more were tried.
           Then every summary of this run comes from a description, which points to the service
           or our key rather than to the videos.
        """
        wrote_nothing = self.report.summarized == 0 and self.report.rewritten == 0
        if wrote_nothing and self.if_nothing_written:
            self.note("error", self.if_nothing_written)
        opened_a_video = self.any_video_worked or self.report.rewritten > 0  # a rewrite is always from the video
        if self.unopened >= REJECTIONS_BEFORE_STOP and not opened_a_video:
            self.note("error", MESSAGES["no_video_opened"])

    def no_model_left(self, videos: list[Video]) -> None:
        """Every model of the ladder is switched off or skipped: end the step with the reason that
        fits. No attempt is counted, because the videos were not the problem."""
        ladder = self.settings.gemini_models
        if all(self.budget.is_off(model) for model in ladder):
            if any(self.budget.models_off[model] == gemini.DAILY_QUOTA for model in ladder):
                self.stop(videos, "daily_quota", "daily_quota", MESSAGES["daily_quota"])
            else:  # no model of the list can be used with our key at all
                self.stop(videos, "error", "llm_error", MESSAGES["config"], DETAILS["setup_error"])
            return
        # What is left is only skipped for this run: the next run tries again.
        self.requeue(videos)
        if gemini.RATE_LIMITED in self.skipped_this_run.values():
            self.finish("rate_limited", MESSAGES["rate_limited"])
        else:
            self.finish("error", MESSAGES["server"])

    def handle_rejected_video(self, video: Video, rest: list[Video]) -> None:
        """Every model refused this video with a plain refusal (HTTP 400 or 416, kind REJECTED).

        Only these go through the safety net. A video the API cannot open (VIDEO_UNAVAILABLE: a
        removed or private video, a premiere, a live stream) goes straight to its description.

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
            # Too little text to summarize from. The video may open later (a premiere that has
            # aired, a stream that has ended), so it is asked again on later runs, and only
            # given up after MAX_ATTEMPTS tries.
            video.attempts += 1
            if video.attempts >= self.settings.max_attempts:
                self.fail(video, "video_unavailable", count_attempt=False)
            else:
                self.wait(video, "video_unavailable", DETAILS["video_unavailable_yet"])
            return
        try:
            summary, model = self.ask(video, "description")
        except BudgetUsedUp:
            self.stop([video, *rest, *self.held], "daily_quota", "daily_quota", MESSAGES["daily_quota"])
            return
        except NoModelLeft:
            self.no_model_left([video, *rest, *self.held])
            return
        except gemini.GeminiError as error:
            self.handle_failure(video, "description", error, rest)
            return
        self.store_summary(video, summary, "description", model)

    # ---- the rewrite pass --------------------------------------------------------------

    def rewrite_with_better_models(self, videos: list[Video]) -> None:
        """A summary is written again as soon as a better model than its writer can take it.

        So a busy hour only costs quality for a while: afterwards the summaries climb the ladder.
        Pending videos always come first: this pass runs after them, only uses what is left of the
        run's limits, and leaves REWRITE_RESERVE_SECONDS of today's video budget for new videos.
        Summaries of the weakest model go first (they gain the most), the newest first among equals.
        A summary written from the description only ranks below every model, so it goes first of
        all: the model could not open the video at that moment (a premiere, a stream that was still
        being processed), and on a later run it is written again from the video, while attempts
        are left. A successful rewrite of it is stored as a video summary.
        Whatever goes wrong, the existing summary stays. A failed rewrite (a refusal, a video that
        cannot be opened, an unusable answer, a timeout or another server failure) counts as an
        attempt, so one video cannot be retried for ever. The exception is a better model that was
        only busy (503, rate limit): that costs nothing and says nothing about the video, and busy
        hours on the free tier must not use up a video's chances of a better summary.
        """
        ladder = self.settings.gemini_models
        candidates = [video for video in videos if self.can_be_rewritten(video)]
        candidates.sort(key=self.rank, reverse=True)  # stable: store order (newest first) among equals
        for video in candidates:
            if self.stopped or self.videos_tried >= self.settings.max_summaries_per_run or self.out_of_time():
                return
            better = ladder[: self.rank(video)]
            if not any(self.usable(model) for model in better):
                continue  # every better model is off or busy; this summary waits for another run
            cost = video_cost_seconds(video.duration_seconds, self.settings.max_video_minutes)
            if not self.budget.may_request() or not self.budget.may_send_video(cost + REWRITE_RESERVE_SECONDS):
                return
            self.videos_tried += 1
            try:
                summary, model = self.ask(video, "video", models=better)
            except (BudgetUsedUp, NoModelLeft):
                return
            except gemini.GeminiError as error:
                self.log.warning("%s: rewrite failed (%s: %s), the existing summary stays", video.id, error.kind, error)
                if error.kind == gemini.CONFIG:
                    self.finish("error", MESSAGES["config"])
                    return
                if error.kind == gemini.VIDEO_UNAVAILABLE:
                    self.unopened += 1
                if not error.busy:
                    video.attempts += 1
                    video.last_attempt_at = self.now
                continue
            self.store_summary(video, summary, "video", model, rewrite=True)

    def rank(self, video: Video) -> int:
        """Ladder position of the model that wrote the summary (0 is the best model). A model that
        is no longer in the ladder counts as below all of them, and so does a summary written from
        the description only: any model that can open the video does better."""
        ladder = self.settings.gemini_models
        if video.summary_mode == "description":
            return len(ladder)
        model = video.summary.model if video.summary else None
        return ladder.index(model) if model in ladder else len(ladder)

    def can_be_rewritten(self, video: Video) -> bool:
        """A summary from the video not written by the best model, or a summary from the description
        only; not written in this very run, with attempts left."""
        return (
            video.summary_status == "ok"
            and video.summary_mode in ("video", "description")
            and video.summary is not None
            and self.rank(video) > 0
            and video.attempts < self.settings.max_attempts
            and video.id not in self.report.summarized_ids  # the better models just failed or were skipped
        )

    # ---- writing results onto the video ------------------------------------------------

    def store_summary(self, video: Video, summary: Summary, mode: str, model: str, rewrite: bool = False) -> None:
        """Put a summary on the video. A rewrite is counted apart and does not refresh daily.json."""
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
        if rewrite:
            self.report.rewritten += 1
        else:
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
    if len(tldr) > MAX_TLDR_CHARS:
        raise ValueError(f"tldr has {len(tldr)} characters, at most {MAX_TLDR_CHARS} allowed")

    key_points = []
    raw_points = data.get("key_points")
    for item in raw_points if isinstance(raw_points, list) else []:
        if isinstance(item, dict) and _text(item.get("text")):
            text = _text(item["text"])
            if len(text) > MAX_POINT_CHARS:
                raise ValueError(f"a key point has {len(text)} characters, at most {MAX_POINT_CHARS} allowed")
            key_points.append(KeyPoint(text=text, t=_timestamp(item.get("timestamp_seconds"), time_limit)))
    if len(key_points) < 3:
        raise ValueError(f"{len(key_points)} usable key points, need 3 to 5")
    key_points = key_points[:5]
    # The schema asks for the order the points appear, but real answers break it; the page links
    # each point to its moment, so they are put in video order when every point has a timestamp.
    if all(point.t is not None for point in key_points):
        key_points.sort(key=lambda point: point.t)

    watch_if = _text(data.get("watch_if"))
    if len(watch_if) > MAX_WATCH_IF_CHARS:
        watch_if = ""

    topic = _text(data.get("topic"))
    if topic not in prompt.TOPICS:
        raise ValueError(f"unknown topic {topic!r}")

    return Summary(
        tldr=tldr,
        key_points=key_points,
        tools=clean_tools(data.get("tools")),
        topic=topic,
        watch_if=watch_if or None,
        model=model,
        created_at=created_at,
        coverage=coverage,
    )


def clean_tools(tools) -> list[str]:
    """Strip, drop generic words, names longer than MAX_TOOL_CHARS and duplicates (ignoring
    case), keep at most MAX_TOOLS."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for tool in tools if isinstance(tools, list) else []:
        name = _text(tool)
        key = name.lower()
        if not name or len(name) > MAX_TOOL_CHARS or key in GENERIC_TOOLS or key in seen:
            continue
        seen.add(key)
        cleaned.append(name)
    return cleaned[:MAX_TOOLS]


def _timestamp(value, time_limit: int | None) -> int | None:
    """A timestamp we can link to, or None when it is missing or outside the video."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None  # infinity or NaN cannot be turned into a second
    seconds = int(value)
    if seconds < 0 or (time_limit is not None and seconds > time_limit):
        return None
    return seconds


def _text(value) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""
