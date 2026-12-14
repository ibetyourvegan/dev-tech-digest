"""Our own daily ceiling for model calls, kept between runs in status.json.

Why: the free tier does not publish exact per-model limits, and each run is a fresh process
on GitHub Actions. Counting our own requests and video seconds per quota day, and saving the
counts in status.json, lets every run know how much of today is already spent.
The quota day follows US Pacific time, because that is when the free quota resets.
"""

from dataclasses import dataclass
from datetime import datetime

from digest.config import Settings
from digest.timeutil import quota_day

# A video from the public feed has no known length. We count it as 20 minutes,
# a typical length for these channels, so it still uses up part of the video budget.
UNKNOWN_DURATION_SECONDS = 20 * 60


@dataclass
class DailyBudget:
    day: str  # quota day, YYYY-MM-DD in US Pacific time
    max_requests: int
    max_video_seconds: int
    requests_today: int = 0
    video_seconds_today: int = 0

    @classmethod
    def from_status(cls, previous_status: dict | None, settings: Settings, now: datetime) -> "DailyBudget":
        """Continue today's counts from the last run, or start at zero on a new quota day."""
        budget = cls(
            day=quota_day(now),
            max_requests=settings.max_llm_requests_per_day,
            max_video_seconds=settings.max_video_hours_per_day * 3600,
        )
        llm = (previous_status or {}).get("llm") if isinstance(previous_status, dict) else None
        if isinstance(llm, dict) and llm.get("day") == budget.day:
            budget.requests_today = _count(llm.get("requests_today"))
            budget.video_seconds_today = _count(llm.get("video_seconds_today"))
        return budget

    def may_request(self) -> bool:
        return self.requests_today < self.max_requests

    def may_send_video(self, seconds: int) -> bool:
        return self.video_seconds_today + seconds <= self.max_video_seconds

    def record(self, video_seconds: int = 0) -> None:
        """Count one request. Failed requests count too: they may still use up the provider's quota."""
        self.requests_today += 1
        self.video_seconds_today += video_seconds

    def status_fields(self) -> dict:
        """The budget part of the `llm` block in status.json."""
        return {"day": self.day, "requests_today": self.requests_today, "video_seconds_today": self.video_seconds_today}


def video_cost_seconds(duration_seconds: int | None, max_video_minutes: int) -> int:
    """How many seconds of video one request sends: the length, cut at the per-video limit."""
    limit = max_video_minutes * 60
    if duration_seconds is None:
        return min(UNKNOWN_DURATION_SECONDS, limit)
    return min(duration_seconds, limit)


def _count(value) -> int:
    """A stored count, or 0 when the old file holds something unexpected."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0
