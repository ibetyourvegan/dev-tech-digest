import json
from datetime import datetime, timezone

from digest.models import KeyPoint, Summary
from digest.summarize import gemini
from digest.summarize.budget import DailyBudget
from digest.summarize.daily import DAILY_MODEL, update_daily
from test_summarize_step import Fake, settings, video

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
DAILY_ANSWER = {"headline": "Coding agents get planning modes", "bullets": ["One.", "Two.", "Three."]}


def summarized(number, day="2026-12-14", tools=("Claude Code",)):
    item = video(number)
    item.published_at = f"{day}T{number:02d}:00:00Z"
    item.summary_status = "ok"
    item.summary = Summary(
        tldr=f"Takeaway {number}.", key_points=[KeyPoint("p")] * 3, tools=list(tools),
        topic="AI coding tools", model="m", created_at="2026-12-14T11:00:00Z",
    )
    return item


def budget(requests=0):
    return DailyBudget(day="2026-12-14", max_requests=60, max_video_seconds=25200, requests_today=requests)


def read_daily(tmp_path):
    return json.loads((tmp_path / "daily.json").read_text(encoding="utf-8"))


def test_writes_the_newest_day_with_two_summaries(tmp_path):
    videos = [summarized(1), summarized(2), summarized(3, day="2026-12-13"), summarized(4, day="2026-12-15")]
    fake = Fake(DAILY_ANSWER)
    spent = budget()
    update_daily(tmp_path, videos, settings(), spent, ["vid00000001"], NOW, fake)

    assert fake.calls[0]["model"] == DAILY_MODEL and fake.calls[0]["mode"] == "text"
    assert "Takeaway 1." in fake.calls[0]["prompt"] and "Takeaway 3." not in fake.calls[0]["prompt"]
    assert "Claude Code" in fake.calls[0]["prompt"]
    assert read_daily(tmp_path) == {
        "schema_version": 1,
        "days": [{
            "date": "2026-12-14", "headline": "Coding agents get planning modes",
            "bullets": ["One.", "Two.", "Three."], "video_count": 2, "created_at": "2026-12-14T12:00:00Z",
        }],
    }
    assert spent.requests_today == 1


def test_skipped_when_the_day_has_an_entry_and_nothing_new(tmp_path):
    (tmp_path / "daily.json").write_text(json.dumps({"schema_version": 1, "days": [{"date": "2026-12-14", "headline": "old"}]}))
    fake = Fake()
    update_daily(tmp_path, [summarized(1), summarized(2)], settings(), budget(), [], NOW, fake)
    assert fake.calls == [] and read_daily(tmp_path)["days"][0]["headline"] == "old"


def test_written_when_the_day_has_no_entry_yet_and_keeps_14_days(tmp_path):
    old_days = [{"date": f"2026-11-{day:02d}", "headline": "h", "bullets": []} for day in range(1, 21)]
    (tmp_path / "daily.json").write_text(json.dumps({"schema_version": 1, "days": old_days}))
    update_daily(tmp_path, [summarized(1), summarized(2)], settings(), budget(), [], NOW, Fake(DAILY_ANSWER))
    days = read_daily(tmp_path)["days"]
    assert len(days) == 14 and days[0]["date"] == "2026-12-14" and days[1]["date"] == "2026-11-20"


def test_failures_are_ignored(tmp_path):
    for answer in (gemini.GeminiError(gemini.SERVER, "down"), {"headline": "x", "bullets": ["only one"]}):
        update_daily(tmp_path, [summarized(1), summarized(2)], settings(), budget(), ["vid00000001"], NOW, Fake(answer))
        assert not (tmp_path / "daily.json").exists()


def test_needs_two_summaries_a_key_and_budget(tmp_path):
    fake = Fake()
    update_daily(tmp_path, [summarized(1)], settings(), budget(), ["vid00000001"], NOW, fake)
    update_daily(tmp_path, [summarized(1), summarized(2)], settings(gemini_api_key=None), budget(), ["vid00000001"], NOW, fake)
    update_daily(tmp_path, [summarized(1), summarized(2)], settings(), budget(requests=60), ["vid00000001"], NOW, fake)
    assert fake.calls == [] and not (tmp_path / "daily.json").exists()
