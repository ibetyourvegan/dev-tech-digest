from datetime import datetime, timezone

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
        assert self.script, "the step made more calls than the test expected"
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item, Usage(input_tokens=1000, output_tokens=200, total_tokens=1200)


class Fake:
    """A client factory for the step, plus the record of every call."""

    def __init__(self, *script):
        self.script = list(script)
        self.calls: list[dict] = []

    def __call__(self, api_key, model):
        assert api_key == "test-key"
        return FakeClient(model, self.script, self.calls)


def error(kind, retry_after=None, timed_out=False):
    return GeminiError(kind, f"fake {kind}", retry_after_seconds=retry_after, timed_out=timed_out)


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
        "day": "2026-12-14", "requests_today": 1, "video_seconds_today": 600,
    }
    assert report.summarized_ids == ["vid00000001"]
    assert fake.calls[0]["url"] == "https://www.youtube.com/watch?v=vid00000001"


@pytest.mark.parametrize(
    "duration, fps, end",
    [(600, 1.0, None), (601, 0.5, None), (1800, 0.5, None), (1801, 0.2, None), (3600, 0.2, None), (5400, 0.2, 3600), (None, 0.2, None)],
)
def test_fps_and_clipping_by_duration(duration, fps, end):
    videos = [video(1, duration=duration)]
    fake = Fake(answer())
    summarize_pending(videos, settings(), None, NOW, fake)
    assert (fake.calls[0]["fps"], fake.calls[0]["end"]) == (fps, end)
    assert videos[0].summary.coverage == ({"end_seconds": end} if end else None)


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
    report = summarize_pending(videos, settings(), previous, NOW, Fake(answer()))
    assert videos[1].summary_status == "ok"
    assert (videos[0].summary_status, videos[0].status_reason) == ("pending", "daily_quota")
    assert videos[0].status_detail.startswith("Waiting for the free AI quota")
    assert report.state == "daily_quota"
    # The carried 20000 video seconds are ignored: only today's video summaries count.
    assert report.budget.status_fields() == {"day": "2026-12-14", "requests_today": 60, "video_seconds_today": 300}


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
    report = summarize_pending(videos, settings(), None, NOW, Fake(error(gemini.REJECTED), answer()))
    assert videos[0].summary_mode == "description" and report.budget.video_seconds_today == 0


# ---- daily quota and rate limits --------------------------------------------------------


def test_daily_quota_on_first_model_falls_to_second():
    videos = [video(1), video(2)]
    fake = Fake(error(gemini.DAILY_QUOTA), answer(), answer())
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert [c["model"] for c in fake.calls] == ["model-a", "model-b", "model-b"]  # model-a not asked again
    assert all(v.summary.model == "model-b" for v in videos)
    assert report.state == "ok" and report.model == "model-b"


def test_all_models_out_of_quota_marks_the_rest_and_stops():
    videos = [video(1), video(2), video(3)]
    fake = Fake(answer(), error(gemini.DAILY_QUOTA), error(gemini.DAILY_QUOTA))
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert [c["model"] for c in fake.calls] == ["model-a", "model-a", "model-b"]
    assert videos[2].summary_status == "ok"
    assert report.state == "daily_quota" and report.message
    assert {(v.summary_status, v.status_reason) for v in videos[:2]} == {("pending", "daily_quota")}
    assert all(v.attempts == 0 for v in videos[:2])


def test_rate_limit_waits_and_retries_once(no_sleep):
    videos = [video(1)]
    fake = Fake(error(gemini.RATE_LIMITED, retry_after=30), answer())
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert no_sleep == [30] and videos[0].summary_status == "ok" and report.state == "ok"


def test_rate_limit_twice_stops_the_step(no_sleep):
    videos = [video(1), video(2)]
    fake = Fake(error(gemini.RATE_LIMITED, retry_after=600), error(gemini.RATE_LIMITED))
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert no_sleep == [60]  # capped
    assert len(fake.calls) == 2
    assert (videos[1].summary_status, videos[1].status_reason) == ("pending", "rate_limited")
    assert videos[1].attempts == 0
    assert videos[0].status_reason == "not_started"
    assert report.state == "rate_limited"


def test_rate_limit_without_header_waits_20_seconds(no_sleep):
    summarize_pending([video(1)], settings(), None, NOW, Fake(error(gemini.RATE_LIMITED), answer()))
    assert no_sleep == [20]


# ---- server errors -----------------------------------------------------------------------


def test_server_error_is_retried_once(no_sleep):
    videos = [video(1)]
    summarize_pending(videos, settings(), None, NOW, Fake(error(gemini.SERVER), answer()))
    assert videos[0].summary_status == "ok" and no_sleep == [step.SERVER_RETRY_PAUSE_SECONDS]


def test_server_error_twice_counts_an_attempt_and_moves_on():
    videos = [video(1), video(2)]
    report = summarize_pending(videos, settings(), None, NOW, Fake(error(gemini.SERVER), error(gemini.SERVER), answer()))
    assert (videos[1].summary_status, videos[1].status_reason, videos[1].attempts) == ("pending", "llm_error", 1)
    assert videos[0].summary_status == "ok" and report.state == "ok"


def test_server_error_at_max_attempts_fails_the_video():
    assert settings().max_attempts == 6
    videos = [video(1, attempts=5)]
    summarize_pending(videos, settings(), None, NOW, Fake(error(gemini.SERVER), error(gemini.SERVER)))
    assert (videos[0].summary_status, videos[0].status_reason, videos[0].attempts) == ("failed", "llm_error", 6)


def test_server_retry_waits_for_retry_after_capped_at_30(no_sleep):
    summarize_pending([video(1)], settings(), None, NOW, Fake(error(gemini.SERVER, retry_after=12), answer()))
    summarize_pending([video(2)], settings(), None, NOW, Fake(error(gemini.SERVER, retry_after=300), answer()))
    assert no_sleep == [12, 30]


def test_timeout_is_not_retried_and_the_step_moves_on(no_sleep):
    videos = [video(1), video(2)]
    fake = Fake(error(gemini.SERVER, timed_out=True), answer())
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert len(fake.calls) == 2 and no_sleep == []
    assert (videos[1].summary_status, videos[1].status_reason, videos[1].attempts) == ("pending", "llm_error", 1)
    assert videos[1].status_detail == "The AI service took too long. It will be retried on the next run."
    assert videos[0].summary_status == "ok" and report.state == "ok"


# ---- handing a failing video to the lighter model ------------------------------------------------


def failing(number, attempts, reason="llm_error"):
    item = video(number, attempts=attempts)
    item.status_reason = reason
    return item


def test_video_that_failed_twice_on_the_server_goes_to_the_next_model():
    videos = [failing(1, attempts=2)]
    fake = Fake(answer())
    summarize_pending(videos, settings(), None, NOW, fake)
    assert [c["model"] for c in fake.calls] == ["model-b"] and videos[0].summary.model == "model-b"


def test_best_model_keeps_videos_that_failed_once_or_for_other_reasons():
    fake = Fake(answer(), answer())
    summarize_pending([failing(1, attempts=1), failing(2, attempts=3, reason="invalid_output")], settings(), None, NOW, fake)
    assert [c["model"] for c in fake.calls] == ["model-a", "model-a"]


def test_handover_needs_a_second_model():
    fake = Fake(answer())
    summarize_pending([failing(1, attempts=4)], settings(gemini_models=("model-a",)), None, NOW, fake)
    assert [c["model"] for c in fake.calls] == ["model-a"]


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


def test_three_server_failures_in_a_row_stop_the_step():
    videos = [video(n) for n in range(1, 5)]
    fake = Fake(*[error(gemini.SERVER)] * 6)
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert len(fake.calls) == 6
    assert videos[0].status_reason == "not_started"  # the fourth was never tried
    assert report.state == "error" and report.message


# ---- rejected videos -------------------------------------------------------------------------


def test_rejected_video_falls_back_to_description_after_a_success():
    videos = [video(1), video(2)]  # video 2 is newest, tried first
    fake = Fake(answer(), error(gemini.REJECTED), answer(topic="Other"))
    summarize_pending(videos, settings(), None, NOW, fake)
    assert [c["mode"] for c in fake.calls] == ["video", "video", "text"]
    assert (videos[0].summary_status, videos[0].summary_mode) == ("ok", "description")
    assert videos[0].summary.coverage is None


def test_rejected_without_description_is_unavailable():
    videos = [video(1, description="short"), video(2)]
    summarize_pending(videos, settings(), None, NOW, Fake(answer(), error(gemini.REJECTED)))
    assert (videos[0].summary_status, videos[0].status_reason, videos[0].attempts) == ("failed", "video_unavailable", 1)


def test_single_rejection_without_success_still_falls_back():
    videos = [video(1)]
    summarize_pending(videos, settings(), None, NOW, Fake(error(gemini.REJECTED), answer()))
    assert videos[0].summary_mode == "description"


def test_three_first_rejections_trip_the_safety_net():
    videos = [video(n) for n in range(1, 5)]
    fake = Fake(error(gemini.REJECTED), error(gemini.REJECTED), error(gemini.REJECTED))
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert len(fake.calls) == 3 and all(c["mode"] == "video" for c in fake.calls)
    assert [v.status_reason for v in videos[1:]] == ["llm_error"] * 3
    assert all(v.summary_status == "pending" and v.attempts == 1 for v in videos[1:])
    assert videos[0].status_reason == "not_started"
    assert report.state == "error" and "our side" in report.message


def test_rejected_video_tried_before_is_not_held():
    videos = [video(1, attempts=1)]
    fake = Fake(error(gemini.REJECTED), answer())
    summarize_pending(videos, settings(), None, NOW, fake)
    assert videos[0].summary_mode == "description"


# ---- configuration and bad output ---------------------------------------------------------


def test_config_error_stops_and_says_a_person_must_fix_it():
    videos = [video(1), video(2)]
    fake = Fake(error(gemini.CONFIG))
    report = summarize_pending(videos, settings(), None, NOW, fake)
    assert len(fake.calls) == 1
    assert {(v.summary_status, v.status_reason) for v in videos} == {("pending", "llm_error")}
    assert report.state == "error" and "person" in report.message


def test_bad_output_is_retried_once_then_invalid_output():
    videos = [video(1)]
    report = summarize_pending(videos, settings(), None, NOW, Fake(error(gemini.BAD_OUTPUT), answer(tldr="  ")))
    assert (videos[0].summary_status, videos[0].status_reason, videos[0].attempts) == ("pending", "invalid_output", 1)
    assert report.state == "ok"


def test_bad_output_retry_can_succeed():
    videos = [video(1)]
    summarize_pending(videos, settings(), None, NOW, Fake(answer(topic="Gossip"), answer()))
    assert videos[0].summary_status == "ok"


def test_bad_output_at_max_attempts_fails():
    videos = [video(1, attempts=5)]
    summarize_pending(videos, settings(), None, NOW, Fake(error(gemini.BAD_OUTPUT), error(gemini.BAD_OUTPUT)))
    assert (videos[0].summary_status, videos[0].status_reason) == ("failed", "invalid_output")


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
