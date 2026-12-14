"""Time helpers.

Every time in our JSON files is UTC, ISO-8601, with a "Z" suffix and no fractional seconds,
for example 2026-12-14T12:17:05Z. Keeping one format in one place means the page and the
pipeline never disagree about it.
"""

import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

# The Gemini free tier resets its daily quota at midnight US Pacific time.
QUOTA_TIMEZONE = ZoneInfo("America/Los_Angeles")

_DURATION_RE = re.compile(
    r"^P(?:(?P<days>\d+)D)?"
    r"(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?$"
)


def utc_now() -> datetime:
    """Current UTC time, rounded down to whole seconds so it formats cleanly."""
    return datetime.now(timezone.utc).replace(microsecond=0)


def format_time(moment: datetime) -> str:
    """Format a datetime as 2026-12-14T12:17:05Z. Naive datetimes are treated as UTC."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(text: str) -> datetime:
    """Parse the ISO-8601 times YouTube sends ("...Z" or "...+00:00", maybe with fractions).

    Raises ValueError on anything else, so a bad payload is noticed instead of stored.
    """
    cleaned = text.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    moment = datetime.fromisoformat(cleaned)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).replace(microsecond=0)


def normalize_time(text: str) -> str:
    """Turn any YouTube time string into our one storage format."""
    return format_time(parse_time(text))


def parse_duration(text: str | None) -> int | None:
    """Turn an ISO-8601 duration such as PT1H2M3S into seconds.

    Returns None when the text is missing or not a duration we understand, because
    a missing length is better than a wrong one.
    """
    if not text:
        return None
    match = _DURATION_RE.match(text.strip())
    if not match or text.strip() in ("P", "PT"):
        return None
    parts = {name: int(value or 0) for name, value in match.groupdict().items()}
    return parts["days"] * 86400 + parts["hours"] * 3600 + parts["minutes"] * 60 + parts["seconds"]


def quota_day(moment: datetime) -> str:
    """The LLM quota day (US Pacific date) for a moment, as YYYY-MM-DD."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(QUOTA_TIMEZONE).date().isoformat()
