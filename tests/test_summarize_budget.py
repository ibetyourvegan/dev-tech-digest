from datetime import datetime, timezone

from digest.config import Settings, load_settings
from digest.summarize.budget import DailyBudget, video_cost_seconds

SETTINGS = Settings(max_llm_requests_per_day=10, max_video_hours_per_day=1)


def test_carries_over_on_the_same_pacific_day():
    previous = {"llm": {"day": "2026-12-13", "requests_today": 4, "video_seconds_today": 900}}
    # 07:59 UTC on 14 Dec is still 23:59 on 13 Dec in US Pacific time.
    budget = DailyBudget.from_status(previous, SETTINGS, datetime(2026, 12, 14, 7, 59, tzinfo=timezone.utc))
    assert (budget.day, budget.requests_today, budget.video_seconds_today) == ("2026-12-13", 4, 900)


def test_resets_when_the_pacific_day_changes():
    previous = {"llm": {"day": "2026-12-13", "requests_today": 4, "video_seconds_today": 900}}
    budget = DailyBudget.from_status(previous, SETTINGS, datetime(2026, 12, 14, 8, 0, tzinfo=timezone.utc))
    assert (budget.day, budget.requests_today, budget.video_seconds_today) == ("2026-12-14", 0, 0)


def test_missing_or_odd_previous_status_starts_at_zero():
    now = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    for previous in (None, {}, {"llm": "x"}, {"llm": {"day": "2026-12-14", "requests_today": -3, "video_seconds_today": "a"}}):
        budget = DailyBudget.from_status(previous, SETTINGS, now)
        assert (budget.requests_today, budget.video_seconds_today) == (0, 0)


def test_limits():
    budget = DailyBudget(day="2026-12-14", max_requests=2, max_video_seconds=3600)
    assert budget.may_request() and budget.may_send_video(3600)
    budget.record(3000)
    budget.record()
    assert not budget.may_request()
    assert budget.may_send_video(600) and not budget.may_send_video(601)
    assert budget.status_fields() == {"day": "2026-12-14", "requests_today": 2, "video_seconds_today": 3000}


def test_video_cost():
    assert video_cost_seconds(300, 60) == 300
    assert video_cost_seconds(9000, 60) == 3600
    assert video_cost_seconds(None, 60) == 1200
    assert video_cost_seconds(None, 10) == 600


def test_summary_settings_from_env():
    settings = load_settings({"GEMINI_MODELS": " a , b,,", "MAX_SUMMARIES_PER_RUN": "3", "MAX_ATTEMPTS": "5"})
    assert settings.gemini_models == ("a", "b")
    assert settings.max_summaries_per_run == 3 and settings.max_attempts == 5
    defaults = load_settings({})
    assert defaults.gemini_models == ("gemini-3.8-flash", "gemini-3.5-flash-lite")
    assert (defaults.max_llm_requests_per_day, defaults.max_video_hours_per_day, defaults.max_video_minutes) == (60, 7, 60)
    assert (defaults.max_attempts, defaults.max_summarize_minutes) == (6, 12)
    assert load_settings({"MAX_SUMMARIZE_MINUTES": "5"}).max_summarize_minutes == 5
