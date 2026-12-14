from datetime import datetime, timezone

import logging

import pytest

from digest.config import Settings
from digest.models import new_video
from digest.summarize import gemini, step
from digest.summarize.gemini import GeminiError, Usage
from digest.summarize.step import clean_summary, summarize_pending

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)  # 04:00 in US Pacific, quota day 2026-12-14
LONG_DESCRIPTION = "A walkthrough of the new release with benchmarks and setup steps. " * 5


def answer(**changes) -> dict:
    data = {
        "tldr": "Claude Code gets a new planning mode that cuts review time.",
        "key_points": [
            {"text": "Planning mode writes a plan before editing.", "timestamp_seconds": 10},
            {"text": "Plans can be edited in the terminal.", "timestamp_seconds": 70},
            {"text": "Benchmarks show fewer broken edits.", "timestamp_seconds": None},
        ],
        "tools": ["Claude Code", "VS Code"],
        "topic": "AI coding tools",
        "watch_if": "Watch if you use coding agents daily.",
    }
    data.update(changes)
    return data


class FakeClient:
    """Plays back a shared script of answers (dicts) and failures (GeminiError), one per call."""

    def __init__(self, model: str, script: list, calls: list):
        self.model = model
        self.script = script
        self.calls = calls

    def summarize_video(self, url, prompt, system_instruction, schema, *, fps, end_offset_seconds=None):
        self.calls.append({"model": self.model, "mode": "video", "url": url, "fps": fps, "end": end_offset_seconds})
        return self._next()

    def summarize_text(self, prompt, system_instruction, schema):
        self.calls.append({"model": self.model, "mode": "text", "prompt": prompt})
        return self._next()

    def _next(self):
        if not self.script:
            # pytest.fail, not assert: the step turns any unexpected exception into an unusable
            # answer, and that would hide the extra call.
            pytest.fail("the step made more calls than the test expected")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item, Usage(input_tokens=1000, output_tokens=200, total_tokens=1200)


class Fake:
    """A client factory for the step, plus the record of every call.

    By default all models share one script. With by_model={"model-a": [...]} each model plays
    its own script instead, so a test can say exactly what each model of the ladder answers.
    """

    def __init__(self, *script, by_model: dict | None = None):
        self.script = list(script)
        self.by_model = by_model
        self.calls: list[dict] = []

    def __call__(self, api_key, model):
        assert api_key == "test-key"
        script = self.script if self.by_model is None else self.by_model.setdefault(model, [])
        return FakeClient(model, script, self.calls)

    def models(self) -> list[str]:
        return [call["model"] for call in self.calls]


def error(kind, retry_after=None, timed_out=False, http_status=None):
    return GeminiError(kind, f"fake {kind}", http_status=http_status, retry_after_seconds=retry_after, timed_out=timed_out)


def busy():
    """The service is overloaded (HTTP 503): costs nothing and says nothing about the video."""
    return error(gemini.SERVER, http_status=503)


def gone():
    """The API cannot open the video (measured: 403 for a removed video or an upcoming premiere)."""
    return error(gemini.VIDEO_UNAVAILABLE, http_status=403)


def settings(**changes) -> Settings:
    values = {"gemini_api_key": "test-key", "gemini_models": ("model-a", "model-b")}
    values.update(changes)
    return Settings(**values)


def video(number: int, duration: int | None = 300, description: str = LONG_DESCRIPTION, attempts: int = 0):
    item = new_video(
        video_id=f"vid{number:08d}",
        title=f"Video {number}",
        channel_id="UCsBjURrPoezykLs9EqgamOA",
        channel_name="Fireship",
        published_at=f"2026-12-{10 + number:02d}T10:00:00Z",  # higher number = newer
        thumbnail_url=None,
        duration_seconds=duration,
        description=description,
        source="api",
        seen_at="2026-12-14T11:00:00Z",
    )
    item.attempts = attempts
    return item


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    pauses: list[float] = []
    monkeypatch.setattr(step, "sleep", pauses.append)
    return pauses


# ---- success and cost controls ----------------------------------------------------------


def test_success_stores_contract_shape():
    videos = [video(1, duration=600)]
    fake = Fake(answer())
    report = summarize_pending(videos, settings(), None, NOW, fake)

    stored = videos[0].to_dict()
    assert stored["summary_status"] == "ok" and stored["summary_mode"] == "video"
    assert stored["status_reason"] is None and stored["status_detail"] is None
    assert stored["attempts"] == 1 and stored["last_attempt_at"] == "2026-12-14T12:00:00Z"
    assert stored["summary"] == {
        "tldr": "Claude Code gets a new planning mode that cuts review time.",
        "key_points": [
            {"text": "Planning mode writes a plan before editing.", "t": 10},
            {"text": "Plans can be edited in the terminal.", "t": 70},
            {"text": "Benchmarks show fewer broken edits.", "t": None},
        ],
        "tools": ["Claude Code", "VS Code"],
        "topic": "AI coding tools",
        "watch_if": "Watch if you use coding agents daily.",
        "model": "model-a",
        "created_at": "2026-12-14T12:00:00Z",
        "coverage": None,
    }
    assert report.status_block() == {
        "state": "ok", "message": None, "model": "model-a",
        "day": "2026-12-14", "requests_today": 1, "video_seconds_today": 600, "models_off": {},
    }
    assert report.summarized_ids == ["vid00000001"]
    assert fake.calls[0]["url"] == "https://www.youtube.com/watch?v=vid00000001"


@pytest.mark.parametrize(
    "duration, fps, end, coverage",
    [
        (600, 1.0, None, None), (601, 0.5, None, None), (1800, 0.5, None, None), (1801, 0.2, None, None),
        (3600, 0.2, None, None), (5400, 0.2, 3600, {"end_seconds": 3600}),
        (None, 0.2, 3600, None),  # unknown length: cut too, but nothing is known to be cut, so no coverage
    ],
)
def test_fps_and_clipping_by_duration(duration, fps, end, coverage):
    videos = [video(1, duration=duration)]
    fake = Fake(answer())
    summarize_pending(videos, settings(), None, NOW, fake)
    assert (fake.calls[0]["fps"], fake.calls[0]["end"]) == (fps, end)
    assert videos[0].summary.coverage == coverage


def test_per_run_cap_and_newest_first():
    videos = [video(1), video(2), video(3)]
    fake = Fake(answer(), answer())
    report = summarize_pending(videos, settings(max_summaries_per_run=2), None, NOW, fake)
    assert [v.summary_status for v in videos] == ["pending", "ok", "ok"]
    assert videos[0].status_reason == "not_started"
    assert report.state == "ok" and report.summarized == 2


def test_cap_reached_clears_stale_wait_reason():
    old = video(1)
    old.status_reason, old.status_detail = "daily_quota", step.DETAILS["daily_quota"]
    summarize_pending([old, video(2)], settings(max_summaries_per_run=1), None, NOW, Fake(answer()))
    assert old.status_reason == "not_started"


def test_no_api_key_calls_nothing():
    videos = [video(1), video(2)]
    fake = Fake()
    report = summarize_pending(videos, settings(gemini_api_key=None), None, NOW, fake)
    assert fake.calls == []
    assert report.state == "no_api_key" and report.message
    assert {(v.summary_status, v.status_reason) for v in videos} == {("pending", "no_api_key")}


# ---- budget ---------------------------------------------------------------------------


def test_budget_carries_requests_over_and_stops_when_used_up():
    previous = {"llm": {"day": "2026-12-14", "requests_today": 59, "video_seconds_today": 20000}}
    videos = [video(1), video(2)]
    report = summarize_pending(videos, settings(max_llm_requests_per_day=60), previous, NOW, Fake(answer()))
    assert videos[1].summary_status == "ok"
    assert (videos[0].summary_status, videos[0].status_reason) == ("pending", "daily_quota")
    assert videos[0].status_detail.startswith("Waiting for the free AI quota")
    assert report.state == "daily_quota"
    # The carried 20000 video seconds are ignored: only today's video summaries count.
    assert report.budget.status_fields() == {
        "day": "2026-12-14", "requests_today": 60, "video_seconds_today": 300, "models_off": {},
    }


def summarized_today(number, seconds):
    """A video already summarized from the video today, worth `seconds` of the video budget."""
    item = video(number, duration=seconds)
    item.summary_status, item.summary_mode = "ok", "video"
    item.summary = clean(answer())
    item.summary.created_at = "2026-12-14T11:00:00Z"
    return item


def test_video_hours_budget_comes_from_todays_summaries():
    done = summarized_today(9, 7 * 3600 - 1200)
    videos = [video(1, duration=None), video(2, duration=None), done]
    report = summarize_pending(videos, settings(), None, NOW, Fake(answer()))
    assert videos[1].summary_status == "ok" and videos[0].status_reason == "daily_quota"
    assert report.budget.video_seconds_today == 7 * 3600  # unknown length counted as 20 minutes


def test_failed_requests_add_no_video_seconds():
    videos = [video(1, duration=900)]
    fake = Fake(error(gemini.SERVER), error(gemini.SERVER))
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert report.budget.requests_today == 2 and report.budget.video_seconds_today == 0


def test_success_adds_the_part_that_was_sent():
    videos = [video(1, duration=5400), video(2, duration=900), video(3, duration=None)]
    report = summarize_pending(videos, settings(), None, NOW, Fake(answer(), answer(), answer()))
    assert videos[0].summary.coverage == {"end_seconds": 3600}
    assert report.budget.video_seconds_today == 3600 + 900 + 1200


def test_description_summaries_add_no_video_seconds():
    videos = [video(1, duration=900)]
    report = summarize_pending(videos, settings(), None, NOW, Fake(error(gemini.REJECTED), error(gemini.REJECTED), answer()))
    assert videos[0].summary_mode == "description" and report.budget.video_seconds_today == 0


# ---- the model ladder: daily quota and models that cannot be used ----------------------


def test_daily_quota_on_first_model_falls_to_second():
    videos = [video(1), video(2)]
    fake = Fake(error(gemini.DAILY_QUOTA), answer(), answer())
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert fake.models() == ["model-a", "model-b", "model-b"]  # model-a not asked again
    assert all(v.summary.model == "model-b" for v in videos)
    assert report.state == "ok" and report.model == "model-b"
    assert report.budget.models_off == {"model-a": "daily_quota"}
    assert report.status_block()["models_off"] == {"model-a": "daily_quota"}
    assert all(v.attempts == 1 for v in videos)


def test_all_models_out_of_quota_marks_the_rest_and_stops():
    videos = [video(1), video(2), video(3)]
    fake = Fake(answer(), error(gemini.DAILY_QUOTA), error(gemini.DAILY_QUOTA))
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert fake.models() == ["model-a", "model-a", "model-b"]
    assert videos[2].summary_status == "ok"
    assert report.state == "daily_quota" and report.message == step.MESSAGES["daily_quota"]
    assert {(v.summary_status, v.status_reason) for v in videos[:2]} == {("pending", "daily_quota")}
    assert all(v.attempts == 0 for v in videos[:2])


def test_switched_off_models_carry_over_on_the_same_quota_day():
    previous = {"llm": {"day": "2026-12-14", "requests_today": 3, "models_off": {"model-a": "daily_quota"}}}
    fake = Fake(answer())
    report = summarize_pending([video(1)], settings(), previous, NOW, fake)
    assert fake.models() == ["model-b"]
    assert report.budget.models_off == {"model-a": "daily_quota"}


def test_switched_off_models_come_back_on_a_new_quota_day():
    previous = {"llm": {"day": "2026-12-13", "requests_today": 3, "models_off": {"model-a": "daily_quota"}}}
    fake = Fake(answer())
    report = summarize_pending([video(1)], settings(), previous, NOW, fake)
    assert fake.models() == ["model-a"]
    assert report.budget.models_off == {}


def test_every_model_off_for_today_waits_for_the_quota():
    previous = {"llm": {"day": "2026-12-14", "models_off": {"model-a": "model_unavailable", "model-b": "daily_quota"}}}
    videos = [video(1), video(2)]
    fake = Fake()
    report = summarize_pending(videos, settings(), previous, NOW, fake)
    assert fake.calls == []
    assert report.state == "daily_quota" and report.message == step.MESSAGES["daily_quota"]
    assert {(v.summary_status, v.status_reason, v.attempts) for v in videos} == {("pending", "daily_quota", 0)}


def test_no_usable_model_at_all_is_a_setup_error():
    videos = [video(1), video(2)]
    fake = Fake(error(gemini.MODEL_UNAVAILABLE), error(gemini.MODEL_UNAVAILABLE))
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert fake.models() == ["model-a", "model-b"]
    assert report.budget.models_off == {"model-a": "model_unavailable", "model-b": "model_unavailable"}
    assert report.state == "error" and report.message == step.MESSAGES["config"]
    assert {(v.summary_status, v.status_reason, v.attempts) for v in videos} == {("pending", "llm_error", 0)}
    assert all(v.status_detail == step.DETAILS["setup_error"] for v in videos)


def test_unavailable_model_is_skipped_and_the_next_one_answers():
    videos = [video(1)]
    fake = Fake(error(gemini.MODEL_UNAVAILABLE), answer())
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert videos[0].summary.model == "model-b" and report.state == "ok"
    assert report.budget.models_off == {"model-a": "model_unavailable"}


# ---- rate limits -----------------------------------------------------------------------------


def test_rate_limit_waits_and_retries_once(no_sleep):
    videos = [video(1)]
    fake = Fake(error(gemini.RATE_LIMITED, retry_after=30), answer())
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert no_sleep == [30] and videos[0].summary_status == "ok" and report.state == "ok"
    assert fake.models() == ["model-a", "model-a"]


def test_rate_limit_without_header_waits_20_seconds(no_sleep):
    summarize_pending([video(1)], settings(), None, NOW, Fake(error(gemini.RATE_LIMITED), answer()))
    assert no_sleep == [20]


def test_rate_limited_model_is_skipped_for_the_run_and_the_next_model_answers(no_sleep):
    videos = [video(1), video(2)]
    fake = Fake(by_model={
        "model-a": [error(gemini.RATE_LIMITED, retry_after=600), error(gemini.RATE_LIMITED)],
        "model-b": [answer(), answer()],
    })
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert no_sleep == [60]  # capped
    assert fake.models() == ["model-a", "model-a", "model-b", "model-b"]  # model-a not asked for video 1
    assert all(v.summary.model == "model-b" for v in videos)
    assert report.state == "ok" and report.budget.models_off == {}  # skipped for this run only


def test_rate_limit_on_the_only_model_ends_the_step(no_sleep):
    videos = [video(1), video(2)]
    fake = Fake(error(gemini.RATE_LIMITED, retry_after=600), error(gemini.RATE_LIMITED))
    report = summarize_pending(videos, settings(gemini_models=("model-a",)), None, NOW, fake)
    assert len(fake.calls) == 2
    assert (videos[1].summary_status, videos[1].status_reason, videos[1].attempts) == ("pending", "rate_limited", 0)
    assert (videos[0].status_reason, videos[0].attempts) == ("not_started", 0)
    assert report.state == "rate_limited" and report.message == step.MESSAGES["rate_limited"]


# ---- server errors and timeouts --------------------------------------------------------------


def test_server_error_moves_on_to_the_next_model(no_sleep):
    videos = [video(1)]
    fake = Fake(error(gemini.SERVER, retry_after=30), answer())
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert fake.models() == ["model-a", "model-b"] and no_sleep == []
    assert videos[0].summary.model == "model-b" and videos[0].attempts == 1
    assert report.state == "ok" and report.failed == 0 and report.deferred == 0


def test_busy_on_every_model_leaves_the_video_waiting_and_moves_on():
    videos = [video(1), video(2)]
    report = summarize_pending(videos, settings(), None, NOW, Fake(busy(), busy(), answer()))
    assert (videos[1].summary_status, videos[1].status_reason, videos[1].attempts) == ("pending", "llm_error", 0)
    assert videos[1].status_detail == "The AI service was too busy. It will try again on the next run."
    assert videos[0].summary_status == "ok"
    # A video had to wait because of the service, so the run does not report "ok".
    assert report.state == "error" and report.message == step.MESSAGES["server"]


def test_busy_service_never_fails_a_video_but_timeouts_do():
    assert settings().max_attempts == 6
    busy, slow = [video(1, attempts=5)], [video(1, attempts=5)]
    summarize_pending(busy, settings(), None, NOW, Fake(error(gemini.SERVER, http_status=503), error(gemini.SERVER, http_status=503)))
    assert (busy[0].summary_status, busy[0].status_reason, busy[0].attempts) == ("pending", "llm_error", 5)
    timeouts = Fake(error(gemini.SERVER, timed_out=True), error(gemini.SERVER, timed_out=True))
    summarize_pending(slow, settings(), None, NOW, timeouts)
    assert (slow[0].summary_status, slow[0].status_reason, slow[0].attempts) == ("failed", "llm_error", 6)


def test_model_failing_twice_on_the_server_is_not_asked_a_third_time():
    videos = [video(1), video(2), video(3)]
    fake = Fake(by_model={
        "model-a": [error(gemini.SERVER), error(gemini.SERVER)],
        "model-b": [answer(), answer(), answer()],
    })
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert fake.models() == ["model-a", "model-b", "model-a", "model-b", "model-b"]
    assert all(v.summary_status == "ok" for v in videos) and report.state == "ok"


def test_timeout_skips_the_model_at_once(no_sleep):
    videos = [video(1), video(2)]
    fake = Fake(by_model={"model-a": [error(gemini.SERVER, timed_out=True)], "model-b": [answer(), answer()]})
    summarize_pending(videos, settings(), None, NOW, fake)
    assert fake.models() == ["model-a", "model-b", "model-b"] and no_sleep == []
    assert all(v.summary.model == "model-b" for v in videos)


def test_every_model_timing_out_fails_one_video_then_ends_the_step():
    videos = [video(1), video(2), video(3)]
    fake = Fake(error(gemini.SERVER, timed_out=True), error(gemini.SERVER, timed_out=True))
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert len(fake.calls) == 2
    assert (videos[2].summary_status, videos[2].status_reason, videos[2].attempts) == ("pending", "llm_error", 1)
    assert videos[2].status_detail == "The AI service took too long. It will be retried on the next run."
    assert [(v.status_reason, v.attempts, v.last_attempt_at) for v in videos[:2]] == [("not_started", 0, None)] * 2
    assert report.state == "error" and report.message == step.MESSAGES["server"]


def test_every_model_busy_ends_the_step_after_the_second_video():
    videos = [video(n) for n in range(1, 5)]
    fake = Fake(*[busy() for _ in range(4)])
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert len(fake.calls) == 4  # two videos, two models each; then both models are skipped
    assert [v.attempts for v in videos] == [0, 0, 0, 0]  # a busy service is not the videos' fault
    assert [(v.summary_status, v.status_reason) for v in videos[2:]] == [("pending", "llm_error")] * 2
    assert [v.status_reason for v in videos[:2]] == ["not_started"] * 2
    assert report.state == "error" and report.message == step.MESSAGES["server"]


def test_a_500_from_every_model_counts_an_attempt_and_six_runs_fail_the_video():
    videos = [video(1)]
    for run in range(1, 7):
        fake = Fake(error(gemini.SERVER, http_status=500), error(gemini.SERVER, http_status=500))
        report = summarize_pending(videos, settings(), None, NOW, fake)
        assert len(fake.calls) == 2 and videos[0].attempts == run
        assert report.state == "error" and report.message == step.MESSAGES["server"]
    assert (videos[0].summary_status, videos[0].status_reason) == ("failed", "llm_error")


def test_a_503_from_every_model_stays_free():
    videos = [video(1)]
    for _ in range(7):
        summarize_pending(videos, settings(), None, NOW, Fake(busy(), busy()))
    assert (videos[0].summary_status, videos[0].status_reason, videos[0].attempts) == ("pending", "llm_error", 0)


def test_unusable_answer_from_a_lower_model_is_not_hidden_by_a_busy_one():
    videos = [video(1)]
    fake = Fake(by_model={"model-a": [busy()], "model-b": [error(gemini.BAD_OUTPUT), error(gemini.BAD_OUTPUT)]})
    summarize_pending(videos, settings(), None, NOW, fake)
    assert fake.models() == ["model-a", "model-b", "model-b"]
    assert (videos[0].summary_status, videos[0].status_reason, videos[0].attempts) == ("pending", "invalid_output", 1)


def test_one_pending_video_and_every_model_rate_limited_reports_rate_limited(no_sleep):
    videos = [video(1)]
    report = summarize_pending(videos, settings(), None, NOW, Fake(*[error(gemini.RATE_LIMITED) for _ in range(4)]))
    assert (videos[0].summary_status, videos[0].status_reason, videos[0].attempts) == ("pending", "rate_limited", 0)
    assert report.state == "rate_limited" and report.message == step.MESSAGES["rate_limited"]


def test_one_pending_video_and_every_model_busy_or_slow_reports_an_error():
    for failure in (busy, lambda: error(gemini.SERVER, timed_out=True)):
        videos = [video(1)]
        report = summarize_pending(videos, settings(), None, NOW, Fake(failure(), failure()))
        assert videos[0].summary_status == "pending"
        assert report.state == "error" and report.message == step.MESSAGES["server"]


def test_report_names_the_models_skipped_for_this_run(no_sleep):
    fake = Fake(by_model={"model-a": [error(gemini.RATE_LIMITED), error(gemini.RATE_LIMITED)], "model-b": [answer()]})
    report = summarize_pending([video(1)], settings(), None, NOW, fake)
    assert report.skipped_models == ["model-a"] and report.out_of_time is False


# ---- time budget per run ---------------------------------------------------------------------


def test_time_budget_stops_before_the_next_video(monkeypatch):
    minutes = [0.0]
    monkeypatch.setattr(step, "clock", lambda: minutes[0] * 60)

    class SlowFake(Fake):
        def __call__(self, api_key, model):
            client = super().__call__(api_key, model)
            original = client._next

            def slow_next():
                minutes[0] += 7  # every call takes 7 minutes
                return original()

            client._next = slow_next
            return client

    stale = video(1)
    stale.status_reason = "daily_quota"
    videos = [stale, video(2), video(3)]
    fake = SlowFake(answer(), answer(), answer())
    report = summarize_pending(videos, settings(max_summarize_minutes=12), None, NOW, fake)
    assert len(fake.calls) == 2  # started at minute 0 and 7; at minute 14 no new video starts
    assert [v.summary_status for v in videos] == ["pending", "ok", "ok"]
    assert stale.status_reason == "not_started" and stale.attempts == 0
    assert report.state == "ok"
    assert report.out_of_time is True  # so run.py does not start the daily digest


def test_walk_starts_no_other_model_when_the_time_is_used(monkeypatch):
    minutes = [0.0]
    monkeypatch.setattr(step, "clock", lambda: minutes[0] * 60)

    def late_failure():
        minutes[0] += 13  # the first model fails after 13 minutes
        raise busy()

    class LateFake(Fake):
        def __call__(self, api_key, model):
            client = super().__call__(api_key, model)
            client._next = late_failure
            return client

    videos = [video(1)]
    fake = LateFake()
    summarize_pending(videos, settings(max_summarize_minutes=12), None, NOW, fake)
    assert fake.models() == ["model-a"]
    assert (videos[0].status_reason, videos[0].attempts) == ("llm_error", 0)  # busy, so no attempt is counted


# ---- rejected videos -------------------------------------------------------------------------

REJECTED_BY_ALL = (error(gemini.REJECTED), error(gemini.REJECTED))  # model-a and model-b


def test_refusal_by_one_model_moves_on_and_is_logged(caplog):
    videos = [video(1)]
    fake = Fake(error(gemini.REJECTED), answer())
    with caplog.at_level(logging.WARNING, logger="digest.summarize.step"):
        report = summarize_pending(videos, settings(), None, NOW, fake)
    assert [(c["model"], c["mode"]) for c in fake.calls] == [("model-a", "video"), ("model-b", "video")]
    assert (videos[0].summary_status, videos[0].summary_mode, videos[0].summary.model) == ("ok", "video", "model-b")
    assert report.state == "ok"
    assert any("refused by an earlier model" in r.getMessage() and r.levelno == logging.WARNING for r in caplog.records)


def test_rejected_video_falls_back_to_description_after_a_success():
    videos = [video(1), video(2)]  # video 2 is newest, tried first
    fake = Fake(answer(), *REJECTED_BY_ALL, answer(topic="Other"))
    summarize_pending(videos, settings(), None, NOW, fake)
    assert [c["mode"] for c in fake.calls] == ["video", "video", "video", "text"]
    assert (videos[0].summary_status, videos[0].summary_mode) == ("ok", "description")
    assert videos[0].summary.coverage is None


def test_rejected_without_description_waits_for_another_try():
    videos = [video(1, description="short"), video(2)]
    summarize_pending(videos, settings(), None, NOW, Fake(answer(), *REJECTED_BY_ALL))
    assert (videos[0].summary_status, videos[0].status_reason, videos[0].attempts) == ("pending", "video_unavailable", 1)


def test_single_rejection_without_success_still_falls_back():
    videos = [video(1)]
    summarize_pending(videos, settings(), None, NOW, Fake(*REJECTED_BY_ALL, answer()))
    assert videos[0].summary_mode == "description"


def test_three_first_rejections_trip_the_safety_net():
    videos = [video(n) for n in range(1, 5)]
    fake = Fake(*REJECTED_BY_ALL * 3)
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert len(fake.calls) == 6 and all(c["mode"] == "video" for c in fake.calls)
    assert [v.status_reason for v in videos[1:]] == ["llm_error"] * 3
    assert all(v.summary_status == "pending" and v.attempts == 1 for v in videos[1:])
    assert videos[0].status_reason == "not_started"
    assert report.state == "error" and "our side" in report.message


def test_rejected_video_tried_before_is_not_held():
    videos = [video(1, attempts=1)]
    fake = Fake(*REJECTED_BY_ALL, answer())
    summarize_pending(videos, settings(), None, NOW, fake)
    assert videos[0].summary_mode == "description"


# ---- videos the API cannot open ----------------------------------------------------------------


def test_removed_video_falls_back_to_its_description_with_two_requests():
    videos = [video(1)]
    fake = Fake(by_model={"model-a": [gone(), answer()]})
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert [(c["model"], c["mode"]) for c in fake.calls] == [("model-a", "video"), ("model-a", "text")]
    assert (videos[0].summary_status, videos[0].summary_mode, videos[0].attempts) == ("ok", "description", 1)
    assert report.state == "ok" and report.budget.models_off == {}


def test_unopened_video_with_a_short_description_waits_and_is_asked_again():
    videos = [video(1, description="short")]
    fake = Fake(gone(), answer())
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert len(fake.calls) == 1  # no text request: there is too little text to summarize from
    assert (videos[0].summary_status, videos[0].status_reason, videos[0].attempts) == ("pending", "video_unavailable", 1)
    assert videos[0].status_detail == step.DETAILS["video_unavailable_yet"] and report.state == "ok"
    # A later run: the premiere has aired, and the same video is summarized from the video.
    summarize_pending(videos, settings(), None, NOW, fake)
    assert (videos[0].summary_status, videos[0].summary_mode, videos[0].attempts) == ("ok", "video", 2)


def test_video_that_never_opens_is_given_up_after_max_attempts():
    videos = [video(1, description="short", attempts=5)]
    report = summarize_pending(videos, settings(), None, NOW, Fake(gone()))
    assert (videos[0].summary_status, videos[0].status_reason, videos[0].attempts) == ("failed", "video_unavailable", 6)
    assert videos[0].status_detail == step.DETAILS["video_unavailable"] and report.failed == 1


def test_removed_video_is_not_hidden_by_a_busy_best_model():
    videos = [video(1)]
    fake = Fake(by_model={"model-a": [busy(), answer()], "model-b": [gone()]})
    summarize_pending(videos, settings(), None, NOW, fake)
    assert [(c["model"], c["mode"]) for c in fake.calls] == [("model-a", "video"), ("model-b", "video"), ("model-a", "text")]
    assert (videos[0].summary_status, videos[0].summary_mode) == ("ok", "description")


def test_removed_video_then_a_rejected_key_stops_the_step():
    videos = [video(1)]
    fake = Fake(gone(), error(gemini.CONFIG, http_status=401))
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert [c["mode"] for c in fake.calls] == ["video", "text"]
    assert report.state == "error" and report.message == step.MESSAGES["config"]
    assert (videos[0].summary_status, videos[0].status_reason, videos[0].attempts) == ("pending", "llm_error", 0)


def test_refused_text_request_counts_an_attempt_and_is_reported():
    videos = [video(1)]
    fake = Fake(gone(), error(gemini.REJECTED), error(gemini.REJECTED))
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert [c["mode"] for c in fake.calls] == ["video", "text", "text"]
    assert (videos[0].summary_status, videos[0].status_reason, videos[0].attempts) == ("pending", "llm_error", 1)
    assert report.state == "error" and report.message == step.MESSAGES["all_rejected"]


def test_refused_text_request_after_a_success_keeps_the_run_ok():
    videos = [video(1), video(2)]  # video 2 is newest, tried first
    fake = Fake(answer(), gone(), error(gemini.REJECTED), error(gemini.REJECTED))
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert videos[1].summary_status == "ok"
    assert (videos[0].summary_status, videos[0].status_reason, videos[0].attempts) == ("pending", "llm_error", 1)
    assert report.state == "ok" and report.message is None


def test_refused_text_request_before_a_success_keeps_the_run_ok():
    videos = [video(1), video(2)]  # video 2 is newest, tried first
    fake = Fake(gone(), error(gemini.REJECTED), error(gemini.REJECTED), answer())
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert (videos[1].summary_status, videos[1].status_reason) == ("pending", "llm_error")
    assert videos[0].summary_status == "ok"
    assert report.state == "ok" and report.message is None


def test_a_run_that_could_not_open_any_video_says_so():
    videos = [video(n) for n in range(1, 4)]
    fake = Fake(*[gone(), answer()] * 3)
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert [v.summary_mode for v in videos] == ["description"] * 3
    assert report.state == "error" and report.message == step.MESSAGES["no_video_opened"]


def test_two_unopened_videos_are_too_few_to_report():
    videos = [video(1), video(2)]
    report = summarize_pending(videos, settings(), None, NOW, Fake(*[gone(), answer()] * 2))
    assert [v.summary_mode for v in videos] == ["description"] * 2
    assert report.state == "ok" and report.message is None


def test_unopened_videos_next_to_an_opened_one_keep_the_run_ok():
    videos = [video(n) for n in range(1, 5)]  # video 4 is newest, tried first
    report = summarize_pending(videos, settings(), None, NOW, Fake(answer(), *[gone(), answer()] * 3))
    assert [v.summary_mode for v in videos] == ["description"] * 3 + ["video"]
    assert report.state == "ok" and report.message is None


# ---- nothing unexpected ends the run -------------------------------------------------------------


def test_unexpected_exception_from_the_client_is_an_unusable_answer():
    videos = [video(1)]
    fake = Fake(TypeError("odd"), TypeError("odd"), answer())
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert fake.models() == ["model-a", "model-a", "model-b"]
    assert videos[0].summary.model == "model-b" and report.state == "ok"


def test_odd_answer_shapes_end_as_invalid_output():
    videos = [video(1)]
    one_model = settings(gemini_models=("model-a",))
    fake = Fake(answer(key_points=5), TypeError("odd"))
    summarize_pending(videos, one_model, None, NOW, fake)
    assert (videos[0].summary_status, videos[0].status_reason, videos[0].attempts) == ("pending", "invalid_output", 1)


def test_unexpected_exception_is_logged_with_its_traceback(caplog):
    with caplog.at_level(logging.ERROR, logger="digest.summarize.step"):
        summarize_pending([video(1)], settings(), None, NOW, Fake(TypeError("odd"), answer()))
    assert any(r.exc_info and "unexpected error while asking model-a" in r.getMessage() for r in caplog.records)


def test_a_run_of_nothing_but_unusable_answers_is_not_reported_as_ok():
    videos = [video(1)]
    report = summarize_pending(videos, settings(), None, NOW, Fake(*[TypeError("odd")] * 4))
    assert (videos[0].summary_status, videos[0].status_reason, videos[0].attempts) == ("pending", "invalid_output", 1)
    assert report.state == "error" and report.message == step.MESSAGES["unusable"]


def test_infinite_timestamp_is_dropped():
    points = [{"text": f"p{n}", "timestamp_seconds": float("inf")} for n in range(3)]
    videos = [video(1)]
    summarize_pending(videos, settings(), None, NOW, Fake(answer(key_points=points)))
    assert [p.t for p in videos[0].summary.key_points] == [None, None, None]
    huge = [{"text": f"p{n}", "timestamp_seconds": 10**400} for n in range(3)]  # too big even for a float
    assert [p.t for p in clean(answer(key_points=huge)).key_points] == [None, None, None]
    assert [p.t for p in clean(answer(key_points=points), time_limit=None).key_points] == [None, None, None]
    with pytest.raises(ValueError):
        clean(answer(key_points={"text": "not a list"}))


def test_a_crash_inside_the_step_returns_an_error_report():
    def broken_factory(api_key, model):
        raise RuntimeError("bug")

    videos = [video(1)]
    report = summarize_pending(videos, settings(), None, NOW, broken_factory)
    assert report.state == "error" and report.message == step.MESSAGES["unexpected"]
    assert report.budget.requests_today == 1  # the request count so far is kept


# ---- configuration and bad output ---------------------------------------------------------


def test_config_error_stops_and_says_a_person_must_fix_it():
    videos = [video(1), video(2)]
    fake = Fake(error(gemini.CONFIG))
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert len(fake.calls) == 1  # the key itself is wrong: the next model is not tried
    assert {(v.summary_status, v.status_reason) for v in videos} == {("pending", "llm_error")}
    assert report.state == "error" and "person" in report.message


def test_bad_output_is_retried_once_then_invalid_output():
    videos = [video(1)]
    one_model = settings(gemini_models=("model-a",))
    report = summarize_pending(videos, one_model, None, NOW, Fake(error(gemini.BAD_OUTPUT), answer(tldr="  ")))
    assert (videos[0].summary_status, videos[0].status_reason, videos[0].attempts) == ("pending", "invalid_output", 1)
    assert report.state == "error" and report.message == step.MESSAGES["unusable"]  # nothing was written


@pytest.mark.parametrize("script", [
    (error(gemini.BAD_OUTPUT), error(gemini.BAD_OUTPUT), answer()),  # the unusable answers come first
    (answer(), error(gemini.BAD_OUTPUT), error(gemini.BAD_OUTPUT)),  # or last: the order must not matter
])
def test_one_unusable_answer_among_good_ones_keeps_the_run_ok(script):
    videos = [video(1), video(2)]
    report = summarize_pending(videos, settings(gemini_models=("model-a",)), None, NOW, Fake(*script))
    assert sorted(v.summary_status for v in videos) == ["ok", "pending"]
    assert report.state == "ok" and report.message is None


def test_bad_output_twice_moves_on_to_the_next_model():
    videos = [video(1)]
    fake = Fake(error(gemini.BAD_OUTPUT), error(gemini.BAD_OUTPUT), answer())
    summarize_pending(videos, settings(), None, NOW, fake)
    assert fake.models() == ["model-a", "model-a", "model-b"] and videos[0].summary.model == "model-b"


def test_bad_output_retry_can_succeed():
    videos = [video(1)]
    summarize_pending(videos, settings(), None, NOW, Fake(answer(topic="Gossip"), answer()))
    assert videos[0].summary_status == "ok"


def test_bad_output_at_max_attempts_fails():
    videos = [video(1, attempts=5)]
    one_model = settings(gemini_models=("model-a",))
    summarize_pending(videos, one_model, None, NOW, Fake(error(gemini.BAD_OUTPUT), error(gemini.BAD_OUTPUT)))
    assert (videos[0].summary_status, videos[0].status_reason) == ("failed", "invalid_output")


# ---- the rewrite pass ----------------------------------------------------------------------


def stand_in(number, model="model-b", attempts=1, mode="video"):
    """A video summarized yesterday by the stand-in (the last model of the ladder)."""
    item = video(number, attempts=attempts)
    item.summary_status, item.summary_mode = "ok", mode
    item.status_reason, item.status_detail = None, None
    item.summary = clean(answer(), time_limit=None)
    item.summary.model, item.summary.created_at = model, "2026-12-13T09:00:00Z"
    item.last_attempt_at = "2026-12-13T09:00:00Z"
    return item


def test_stand_in_summary_is_rewritten_by_a_better_model():
    videos = [stand_in(1)]
    fake = Fake(answer(tldr="A better summary of the planning mode."))
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert [(c["model"], c["mode"]) for c in fake.calls] == [("model-a", "video")]
    summary = videos[0].summary
    assert (summary.model, summary.created_at, summary.tldr) == ("model-a", "2026-12-14T12:00:00Z", "A better summary of the planning mode.")
    assert (videos[0].summary_status, videos[0].summary_mode, videos[0].attempts) == ("ok", "video", 2)
    assert (report.rewritten, report.summarized, report.summarized_ids) == (1, 0, [])
    assert report.state == "ok" and report.budget.requests_today == 1


def test_pending_videos_come_before_rewrites_and_share_the_cap():
    pending = video(1)
    videos = [stand_in(3), stand_in(2), pending]  # store order: newest first
    fake = Fake(answer(), answer(), answer())
    report = summarize_pending(videos, settings(max_summaries_per_run=2), None, NOW, fake)
    assert [c["url"][-3:] for c in fake.calls] == ["001", "003"]
    assert pending.summary.model == "model-a"
    assert (videos[0].summary.model, videos[1].summary.model) == ("model-a", "model-b")
    assert (report.summarized, report.rewritten) == (1, 1)


@pytest.mark.parametrize("failure", [error(gemini.SERVER, timed_out=True), error(gemini.BAD_OUTPUT), error(gemini.REJECTED)])
def test_failed_rewrite_keeps_the_old_summary_and_counts_an_attempt(failure):
    videos = [stand_in(1)]
    before = videos[0].to_dict()
    report = summarize_pending(videos, settings(), None, NOW, Fake(failure, failure))
    after = videos[0].to_dict()
    assert after["attempts"] == before["attempts"] + 1 and after["last_attempt_at"] == "2026-12-14T12:00:00Z"
    for name in ("summary", "summary_status", "summary_mode", "status_reason", "status_detail"):
        assert after[name] == before[name]
    assert report.state == "ok" and report.rewritten == 0 and report.failed == 0


@pytest.mark.parametrize("failure", [error(gemini.SERVER, http_status=503), error(gemini.RATE_LIMITED)])
def test_busy_better_model_does_not_use_up_a_rewrite_attempt(failure, no_sleep):
    videos = [stand_in(1)]
    before = videos[0].to_dict()
    report = summarize_pending(videos, settings(), None, NOW, Fake(failure, failure))
    assert videos[0].to_dict() == before  # nothing counted, nothing changed: the next run tries again
    assert report.state == "ok" and report.rewritten == 0


def test_config_error_in_a_rewrite_stops_the_step():
    videos = [stand_in(1)]
    report = summarize_pending(videos, settings(), None, NOW, Fake(error(gemini.CONFIG)))
    assert report.state == "error" and report.message == step.MESSAGES["config"]
    assert videos[0].summary.model == "model-b" and videos[0].attempts == 1


def test_videos_that_need_no_rewrite_are_not_asked():
    previous_off = {"llm": {"day": "2026-12-14", "models_off": {"model-a": "daily_quota"}}}
    cases = [
        ([stand_in(1, attempts=6)], settings(), None),                     # at MAX_ATTEMPTS
        ([stand_in(1, model="model-a")], settings(), None),                # already by a better model
        ([stand_in(1, model="model-a")], settings(gemini_models=("model-a",)), None),  # one-model ladder
        ([stand_in(1)], settings(), previous_off),                         # no better model usable
    ]
    for videos, chosen, previous in cases:
        fake = Fake()
        report = summarize_pending(videos, chosen, previous, NOW, fake)
        assert fake.calls == [] and report.rewritten == 0


def test_summary_written_by_the_stand_in_in_this_run_is_not_rewritten_at_once():
    videos = [video(1)]
    fake = Fake(error(gemini.BAD_OUTPUT), error(gemini.BAD_OUTPUT), answer())
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert fake.models() == ["model-a", "model-a", "model-b"]
    assert videos[0].summary.model == "model-b" and report.rewritten == 0


THREE = ("model-a", "model-b", "model-c")


def test_summary_by_a_middle_model_is_rewritten_only_by_a_better_one():
    videos = [stand_in(1, model="model-b")]
    fake = Fake(by_model={"model-a": [answer()]})
    report = summarize_pending(videos, settings(gemini_models=THREE), None, NOW, fake)
    assert fake.models() == ["model-a"] and videos[0].summary.model == "model-a" and report.rewritten == 1
    # With the best model off for today there is nobody better: no request, the summary stays.
    videos = [stand_in(1, model="model-b")]
    previous_off = {"llm": {"day": "2026-12-14", "models_off": {"model-a": "daily_quota"}}}
    fake = Fake()
    summarize_pending(videos, settings(gemini_models=THREE), previous_off, NOW, fake)
    assert fake.calls == [] and videos[0].summary.model == "model-b"


def test_summary_by_the_best_model_is_never_rewritten():
    videos = [stand_in(1, model="model-a")]
    fake = Fake()
    summarize_pending(videos, settings(gemini_models=THREE), None, NOW, fake)
    assert fake.calls == []


def test_weakest_summaries_are_rewritten_first_and_the_newest_among_equals():
    videos = [stand_in(4, model="model-b"), stand_in(3, model="model-c"), stand_in(2, model="model-c")]
    fake = Fake(answer(), answer())
    summarize_pending(videos, settings(gemini_models=THREE, max_summaries_per_run=2), None, NOW, fake)
    assert [c["url"][-3:] for c in fake.calls] == ["003", "002"]
    assert [v.summary.model for v in videos] == ["model-b", "model-a", "model-a"]


def test_rewrite_climbs_as_far_as_the_models_allow():
    videos = [stand_in(1, model="model-c")]
    fake = Fake(by_model={"model-a": [error(gemini.SERVER)], "model-b": [answer()]})
    summarize_pending(videos, settings(gemini_models=THREE), None, NOW, fake)
    assert fake.models() == ["model-a", "model-b"] and videos[0].summary.model == "model-b"


def test_summary_by_a_model_outside_the_ladder_is_rewritten():
    videos = [stand_in(1, model="retired-model")]
    fake = Fake(answer())
    summarize_pending(videos, settings(), None, NOW, fake)
    assert fake.models() == ["model-a"] and videos[0].summary.model == "model-a"


@pytest.mark.parametrize("seconds_today, rewrites", [(14_100, 1), (14_101, 0)])
def test_rewrites_leave_three_hours_of_video_for_new_videos(seconds_today, rewrites):
    assert settings().max_video_hours_per_day == 7 and step.REWRITE_RESERVE_SECONDS == 3 * 3600
    done = summarized_today(2, seconds_today)
    done.summary.model = "model-a"  # written by the best model: not a candidate itself
    videos = [done, stand_in(1)]  # the candidate is 300 s long: 14100 + 300 is exactly 4 hours
    fake = Fake(answer())
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert (len(fake.calls), report.rewritten) == (rewrites, rewrites)


def test_description_summary_is_written_again_from_the_video():
    videos = [stand_in(1, mode="description")]
    fake = Fake(answer(tldr="Now from the video itself."))
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert [(c["model"], c["mode"]) for c in fake.calls] == [("model-a", "video")]
    assert (videos[0].summary_mode, videos[0].summary.model, videos[0].summary.tldr) == ("video", "model-a", "Now from the video itself.")
    assert (report.rewritten, report.summarized, report.state) == (1, 0, "ok")
    assert report.budget.video_seconds_today == 300


def test_description_summary_by_the_best_model_is_also_tried():
    videos = [stand_in(1, model="model-a", mode="description")]
    fake = Fake(answer())
    summarize_pending(videos, settings(), None, NOW, fake)
    assert fake.models() == ["model-a"] and videos[0].summary_mode == "video"


def test_refused_description_upgrade_keeps_the_summary_and_counts_an_attempt():
    videos = [stand_in(1, mode="description")]
    before = videos[0].to_dict()
    report = summarize_pending(videos, settings(), None, NOW, Fake(gone()))
    after = videos[0].to_dict()
    assert after["attempts"] == before["attempts"] + 1 and after["summary_mode"] == "description"
    assert after["summary"] == before["summary"] and report.state == "ok" and report.rewritten == 0


def test_description_summary_at_max_attempts_is_not_tried():
    fake = Fake()
    summarize_pending([stand_in(1, mode="description", attempts=6)], settings(), None, NOW, fake)
    assert fake.calls == []


def test_busy_description_upgrade_costs_nothing():
    videos = [stand_in(1, mode="description")]
    before = videos[0].to_dict()
    summarize_pending(videos, settings(), None, NOW, Fake(busy(), busy()))
    assert videos[0].to_dict() == before


def test_description_summaries_are_tried_before_the_weakest_model():
    videos = [stand_in(3, model="model-c"), stand_in(2, model="model-a", mode="description")]
    fake = Fake(answer())
    summarize_pending(videos, settings(gemini_models=THREE, max_summaries_per_run=1), None, NOW, fake)
    assert [c["url"][-3:] for c in fake.calls] == ["002"]


def test_removed_video_in_the_rewrite_pass_keeps_its_summary_and_the_pass_goes_on():
    videos = [stand_in(2), stand_in(1)]  # both by model-b; the newest is tried first
    fake = Fake(by_model={"model-a": [gone(), answer()]})
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert [c["url"][-3:] for c in fake.calls] == ["002", "001"]
    assert (videos[0].summary.model, videos[0].attempts) == ("model-b", 2)
    assert videos[1].summary.model == "model-a"
    assert report.state == "ok" and report.rewritten == 1


def test_description_summaries_whose_videos_all_stay_closed_are_reported():
    videos = [stand_in(n, mode="description") for n in (3, 2, 1)]
    fake = Fake(gone(), gone(), gone())
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert len(fake.calls) == 3 and [v.summary_mode for v in videos] == ["description"] * 3
    assert report.state == "error" and report.message == step.MESSAGES["no_video_opened"]


# ---- validation ---------------------------------------------------------------------------


def clean(data, time_limit=300):
    return clean_summary(data, time_limit=time_limit, model="m", created_at="2026-12-14T12:00:00Z", coverage=None)


def test_validation_nulls_timestamps_outside_the_video():
    points = [{"text": "a", "timestamp_seconds": -5}, {"text": "b", "timestamp_seconds": 301}, {"text": "c", "timestamp_seconds": 300}]
    assert [p.t for p in clean(answer(key_points=points)).key_points] == [None, None, 300]
    assert [p.t for p in clean(answer(key_points=points), time_limit=None).key_points] == [None, 301, 300]


def test_validation_cleans_tools():
    tools = [" Claude Code ", "claude code", "AI", "llm", "API", "GPT", "The Cloud", "", "Cursor"] + [f"T{n}" for n in range(20)]
    cleaned = clean(answer(tools=tools)).tools
    assert cleaned[:2] == ["Claude Code", "Cursor"] and len(cleaned) == 12


def test_validation_rejects_wrong_topic_and_too_few_points():
    with pytest.raises(ValueError):
        clean(answer(topic="Gossip"))
    with pytest.raises(ValueError):
        clean(answer(key_points=[{"text": "a", "timestamp_seconds": 1}, {"text": " ", "timestamp_seconds": 2}, {"text": "b", "timestamp_seconds": 3}]))


def test_validation_keeps_five_points_and_trims_watch_if():
    points = [{"text": f"p{n}", "timestamp_seconds": None} for n in range(7)]
    summary = clean(answer(key_points=points, watch_if="  Watch if   you ship agents. "))
    assert len(summary.key_points) == 5 and summary.watch_if == "Watch if you ship agents."
    assert clean(answer(watch_if="")).watch_if is None


def test_unknown_length_drops_a_timestamp_past_the_cut():
    points = [{"text": "a", "timestamp_seconds": 10}, {"text": "b", "timestamp_seconds": 4000}, {"text": "c", "timestamp_seconds": 3600}]
    videos = [video(1, duration=None)]
    fake = Fake(answer(key_points=points))
    summarize_pending(videos, settings(), None, NOW, fake)
    assert fake.calls[0]["end"] == 3600
    assert [p.t for p in videos[0].summary.key_points] == [10, None, 3600]
    assert videos[0].summary.coverage is None


def test_long_tldr_or_key_point_makes_the_answer_unusable():
    assert step.MAX_TLDR_CHARS == 400 and step.MAX_POINT_CHARS == 300
    clean(answer(tldr="x" * 400))
    with pytest.raises(ValueError, match="tldr"):
        clean(answer(tldr="x" * 401))
    points = answer()["key_points"]
    points[1] = {"text": "y" * 301, "timestamp_seconds": 70}
    with pytest.raises(ValueError, match="key point"):
        clean(answer(key_points=points))
    points[1] = {"text": "y" * 300, "timestamp_seconds": 70}
    assert len(clean(answer(key_points=points)).key_points[1].text) == 300


def test_long_watch_if_and_tool_names_are_dropped():
    assert step.MAX_WATCH_IF_CHARS == 240 and step.MAX_TOOL_CHARS == 60
    assert clean(answer(watch_if="w" * 241)).watch_if is None
    assert clean(answer(watch_if="w" * 240)).watch_if == "w" * 240
    assert clean(answer(tools=["t" * 61, "t" * 60, "Cursor"])).tools == ["t" * 60, "Cursor"]


def test_key_points_are_put_in_video_order_when_every_point_has_a_timestamp():
    times = [98, 499, 444, 834, 952]
    points = [{"text": f"p{t}", "timestamp_seconds": t} for t in times]
    summary = clean(answer(key_points=points), time_limit=None)
    assert [p.t for p in summary.key_points] == [98, 444, 499, 834, 952]
    same = [{"text": name, "timestamp_seconds": 5} for name in ("first", "second", "third")]
    assert [p.text for p in clean(answer(key_points=same)).key_points] == ["first", "second", "third"]  # stable


def test_key_points_keep_their_order_when_a_timestamp_is_missing():
    points = [{"text": "a", "timestamp_seconds": 499}, {"text": "b", "timestamp_seconds": None}, {"text": "c", "timestamp_seconds": 98}]
    assert [p.text for p in clean(answer(key_points=points), time_limit=None).key_points] == ["a", "b", "c"]
