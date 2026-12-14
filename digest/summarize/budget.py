"""Our own daily ceiling for model calls, so one day's work stays inside the free tier.

Three things are tracked per quota day. The quota day follows US Pacific time, because that is
when the free quota resets.

- Requests: every HTTP request we send, failed ones included. Each run is a fresh process on
  GitHub Actions, so this count is carried from one run to the next in status.json.
- Video seconds: how much video we have summarized today. This is NOT a running counter. It is
  worked out from the stored videos: every summary written today from the video itself adds the
  part of the video that was sent. Failed requests, timeouts and retries add nothing, because a
  busy service answering 503 should not use up our day. If Google's real cap is ever reached it
  answers 429 with "per day", and the step handles that, so this number does not need to be
  pessimistic. (Known small undercount: a summary written and rewritten on the same day counts
  once.)
- Models switched off: each model has its own free daily quota, and the API tells us when a
  model's day is used up or when a model cannot be used with our key. Such a model is listed
  here with the reason and carried to the next runs of the same quota day in status.json, so no
  request is wasted on it; a new quota day starts with an empty list, which is how it comes back.
"""

from dataclasses import dataclass, field
from datetime import datetime

from digest.config import Settings
from digest.models import Video
from digest.timeutil import parse_time, quota_day

# A video from the public feed has no known length. We count it as 20 minutes,
# a typical length for these channels, so it still uses up part of the video budget.
# (The request itself is cut at MAX_VIDEO_MINUTES, so a much longer video costs more than this
# estimate; Google's own daily cap, answered with 429, is the backstop for that.)
UNKNOWN_DURATION_SECONDS = 20 * 60

# Why a model is switched off for the rest of the quota day (the failure kinds of the same name).
OFF_REASONS = ("daily_quota", "model_unavailable")


@dataclass
class DailyBudget:
    day: str  # quota day, YYYY-MM-DD in US Pacific time
    max_requests: int
    max_video_seconds: int
    requests_today: int = 0
    video_seconds_today: int = 0
    models_off: dict[str, str] = field(default_factory=dict)  # model id -> one of OFF_REASONS

    @classmethod
    def for_today(cls, previous_status: dict | None, videos: list[Video], settings: Settings, now: datetime) -> "DailyBudget":
        """Requests and switched-off models continue from the last run's status.json (reset on a
        new quota day); video seconds are counted from today's video summaries in the store."""
        budget = cls(
            day=quota_day(now),
            max_requests=settings.max_llm_requests_per_day,
            max_video_seconds=settings.max_video_hours_per_day * 3600,
        )
        llm = previous_status.get("llm") if isinstance(previous_status, dict) else None
        if isinstance(llm, dict) and llm.get("day") == budget.day:
            budget.requests_today = _count(llm.get("requests_today"))
            models_off = llm.get("models_off")
            if isinstance(models_off, dict):
                budget.models_off = {
                    model: reason for model, reason in models_off.items()
                    if isinstance(model, str) and reason in OFF_REASONS
                }
        budget.video_seconds_today = sum(
            summarized_seconds(video) for video in videos if _summarized_from_video_on(video, budget.day)
        )
        return budget

    def may_request(self) -> bool:
        return self.requests_today < self.max_requests

    def may_send_video(self, seconds: int) -> bool:
        return self.video_seconds_today + seconds <= self.max_video_seconds

    def record_request(self) -> None:
        """Count one HTTP request, whether it worked or not."""
        self.requests_today += 1

    def record_video_summary(self, video: Video) -> None:
        """A video summary was just written: its video now counts toward today's hours."""
        self.video_seconds_today += summarized_seconds(video)

    def switch_off(self, model: str, reason: str) -> None:
        """This model cannot serve for the rest of the quota day (reason: one of OFF_REASONS)."""
        self.models_off[model] = reason

    def is_off(self, model: str) -> bool:
        return model in self.models_off

    def status_fields(self) -> dict:
        """The budget part of the `llm` block in status.json."""
        return {
            "day": self.day,
            "requests_today": self.requests_today,
            "video_seconds_today": self.video_seconds_today,
            "models_off": dict(sorted(self.models_off.items())),
        }


def video_cost_seconds(duration_seconds: int | None, max_video_minutes: int) -> int:
    """How many seconds of video one request would send: the length, cut at the per-video limit."""
    limit = max_video_minutes * 60
    if duration_seconds is None:
        return min(UNKNOWN_DURATION_SECONDS, limit)
    return min(duration_seconds, limit)


def summarized_seconds(video: Video) -> int:
    """The part of a summarized video that was sent: up to the cut for long videos, else its length."""
    coverage = video.summary.coverage if video.summary else None
    if isinstance(coverage, dict) and isinstance(coverage.get("end_seconds"), int):
        return coverage["end_seconds"]
    if video.duration_seconds is not None:
        return video.duration_seconds
    return UNKNOWN_DURATION_SECONDS


def _summarized_from_video_on(video: Video, day: str) -> bool:
    """True for a summary written on this quota day from the video itself (not its description)."""
    if video.summary is None or video.summary_status != "ok" or video.summary_mode != "video":
        return False
    try:
        return quota_day(parse_time(video.summary.created_at)) == day
    except (TypeError, ValueError):
        return False


def _count(value) -> int:
    """A stored count, or 0 when the old file holds something unexpected."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0
