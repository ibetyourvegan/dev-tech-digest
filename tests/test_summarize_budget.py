from datetime import datetime, timezone

from digest.config import Settings, load_settings
from digest.models import KeyPoint, Summary, new_video
from digest.summarize.budget import DailyBudget, summarized_seconds, video_cost_seconds

SETTINGS = Settings(max_llm_requests_per_day=10, max_video_hours_per_day=1)
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)  # quota day 2026-12-14 (US Pacific)


def stored(number, *, created_at="2026-12-14T11:00:00Z", mode="video", duration=600, coverage=None, status="ok"):
    video = new_video(
        video_id=f"vid{number:08d}", title="t", channel_id="UCsBjURrPoezykLs9EqgamOA", channel_name="c",
        published_at="2026-12-14T10:00:00Z", thumbnail_url=None, duration_seconds=duration, description="",
        source="api", seen_at="2026-12-14T10:00:00Z",
    )
    video.summary_status, video.summary_mode = status, mode
    video.summary = Summary(
        tldr="x", key_points=[KeyPoint("p")] * 3, tools=[], topic="Other", model="m",
        created_at=created_at, coverage=coverage,
    )
    return video


def test_requests_carry_over_on_the_same_pacific_day():
    previous = {"llm": {"day": "2026-12-13", "requests_today": 4, "video_seconds_today": 900}}
    # 07:59 UTC on 14 Dec is still 23:59 on 13 Dec in US Pacific time.
    budget = DailyBudget.for_today(previous, [], SETTINGS, datetime(2026, 12, 14, 7, 59, tzinfo=timezone.utc))
    assert (budget.day, budget.requests_today) == ("2026-12-13", 4)


def test_requests_reset_when_the_pacific_day_changes():
    previous = {"llm": {"day": "2026-12-13", "requests_today": 4, "video_seconds_today": 900}}
    budget = DailyBudget.for_today(previous, [], SETTINGS, datetime(2026, 12, 14, 8, 0, tzinfo=timezone.utc))
    assert (budget.day, budget.requests_today) == ("2026-12-14", 0)


def test_carried_video_seconds_are_ignored():
    previous = {"llm": {"day": "2026-12-14", "requests_today": 4, "video_seconds_today": 23484}}
    assert DailyBudget.for_today(previous, [], SETTINGS, NOW).video_seconds_today == 0


def test_missing_or_odd_previous_status_starts_at_zero():
    for previous in (None, {}, {"llm": "x"}, {"llm": {"day": "2026-12-14", "requests_today": -3}}):
        budget = DailyBudget.for_today(previous, [], SETTINGS, NOW)
        assert (budget.requests_today, budget.video_seconds_today) == (0, 0)


def test_video_seconds_count_only_todays_video_summaries():
    videos = [
        stored(1, duration=600),                                    # counts 600
        stored(2, duration=5400, coverage={"end_seconds": 3600}),   # counts the part sent: 3600
        stored(3, duration=None),                                   # unknown length: 1200
        stored(4, created_at="2026-12-14T07:59:00Z"),               # 13 Dec in US Pacific: yesterday
        stored(5, mode="description"),                              # no video was sent
        stored(6, status="pending"),                                # not a summary
    ]
    assert DailyBudget.for_today(None, videos, SETTINGS, NOW).video_seconds_today == 600 + 3600 + 1200


def test_limits_and_recording():
    budget = DailyBudget(day="2026-12-14", max_requests=2, max_video_seconds=3600)
    assert budget.may_request() and budget.may_send_video(3600)
    budget.record_request()
    budget.record_video_summary(stored(1, duration=3000))
    budget.record_request()
    assert not budget.may_request()
    assert budget.may_send_video(600) and not budget.may_send_video(601)
    assert budget.status_fields() == {"day": "2026-12-14", "requests_today": 2, "video_seconds_today": 3000, "models_off": {}}


def test_switch_off_and_status_fields():
    budget = DailyBudget(day="2026-12-14", max_requests=2, max_video_seconds=3600)
    assert not budget.is_off("model-b")
    budget.switch_off("model-b", "daily_quota")
    budget.switch_off("model-a", "model_unavailable")
    assert budget.is_off("model-b") and budget.is_off("model-a") and not budget.is_off("model-c")
    fields = budget.status_fields()
    assert fields["models_off"] == {"model-a": "model_unavailable", "model-b": "daily_quota"}
    assert list(fields["models_off"]) == ["model-a", "model-b"]  # sorted, so status.json is stable


def test_models_off_carry_over_only_on_the_same_quota_day_and_only_when_valid():
    models_off = {"model-a": "daily_quota", "model-b": "model_unavailable", "model-c": "busy", "model-d": None}
    same_day = {"llm": {"day": "2026-12-14", "requests_today": 4, "models_off": models_off}}
    assert DailyBudget.for_today(same_day, [], SETTINGS, NOW).models_off == {"model-a": "daily_quota", "model-b": "model_unavailable"}
    older_day = {"llm": {"day": "2026-12-13", "requests_today": 4, "models_off": models_off}}
    assert DailyBudget.for_today(older_day, [], SETTINGS, NOW).models_off == {}
    for odd in (None, "model-a", ["model-a"], 3):
        previous = {"llm": {"day": "2026-12-14", "models_off": odd}}
        assert DailyBudget.for_today(previous, [], SETTINGS, NOW).models_off == {}


def test_video_cost_and_summarized_seconds():
    assert video_cost_seconds(300, 60) == 300
    assert video_cost_seconds(9000, 60) == 3600
    assert video_cost_seconds(None, 60) == 1200
    assert video_cost_seconds(None, 10) == 600
    assert summarized_seconds(stored(1, duration=None, coverage={"end_seconds": 3600})) == 3600


def test_summary_settings_from_env():
    settings = load_settings({"GEMINI_MODELS": " a , b,,", "MAX_SUMMARIES_PER_RUN": "3", "MAX_ATTEMPTS": "5"})
    assert settings.gemini_models == ("a", "b")
    assert settings.max_summaries_per_run == 3 and settings.max_attempts == 5
    defaults = load_settings({})
    assert defaults.gemini_models == ("gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite")
    assert (defaults.max_llm_requests_per_day, defaults.max_video_hours_per_day, defaults.max_video_minutes) == (240, 7, 60)
    assert Settings().max_llm_requests_per_day == 240
    assert (defaults.max_attempts, defaults.max_summarize_minutes) == (6, 12)
    assert load_settings({"MAX_SUMMARIZE_MINUTES": "5"}).max_summarize_minutes == 5
