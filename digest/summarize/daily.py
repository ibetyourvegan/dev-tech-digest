"""The "what happened today" block (daily.json): one short headline and a few bullets per day.

Why it is cheap and safe: it is one text-only call that sees only the summaries we already
stored (TL;DRs, topics, tools), never the videos, so it cannot add facts the summaries do not
have. It runs only when the day got a new summary. It is optional: any failure is logged and
ignored, and it never changes the run's LLM status.
"""

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Callable

from digest import store
from digest.config import Settings
from digest.models import Video
from digest.summarize.budget import DailyBudget
from digest.summarize import step
from digest.timeutil import format_time

log = logging.getLogger(__name__)

DAILY_FILE = "daily.json"
DAILY_MODEL = "gemini-3.5-flash-lite"  # fast, and its quota is separate from the summary model's
DAYS_KEPT = 14
MIN_VIDEOS_PER_DAY = 2

DAILY_SCHEMA = {
    "type": "object",
    "properties": {
        "headline": {"type": "string", "description": "At most 16 words: the main story of the day for developers."},
        "bullets": {
            "type": "array",
            "minItems": 3,
            "maxItems": 5,
            "description": "3 to 5 bullets, at most 24 words each, the most useful developments first.",
            "items": {"type": "string"},
        },
    },
    "required": ["headline", "bullets"],
    "additionalProperties": False,
}

DAILY_SYSTEM_INSTRUCTION = """\
You write the daily overview of "Dev Tech Digest" for busy software developers.
You get the one-sentence summaries of the day's videos, with their topic and the tools they name.
Use only what these summaries say. Do not add facts, numbers or names that are not in them.
Group related videos into one bullet when they cover the same news. Plain English, no hype.
"""


def update_daily(
    data_dir: Path,
    videos: list[Video],
    settings: Settings,
    budget: DailyBudget,
    new_summary_ids: list[str],
    now: datetime,
    client_factory: Callable[[str, str], object] | None = None,
) -> None:
    """Write or refresh today's entry in daily.json. Never raises."""
    try:
        _update(data_dir, videos, settings, budget, set(new_summary_ids), now, client_factory)
    except Exception as error:  # optional block: whatever goes wrong, the run carries on
        log.warning("Daily digest skipped: %s: %s", type(error).__name__, error)


def _update(data_dir, videos, settings, budget, new_ids, now, client_factory) -> None:
    if not settings.gemini_api_key:
        return
    day, day_videos = newest_day(videos)
    if day is None:
        log.info("Daily digest: no day has %d summaries yet", MIN_VIDEOS_PER_DAY)
        return
    days = load_days(Path(data_dir))
    has_entry = any(entry.get("date") == day for entry in days)
    if has_entry and not any(video.id in new_ids for video in day_videos):
        log.info("Daily digest for %s is up to date", day)
        return
    if not budget.may_request():
        log.info("Daily digest skipped: our daily AI budget is used up")
        return

    budget.record_request()
    client = (client_factory or step.make_client)(settings.gemini_api_key, DAILY_MODEL)
    data, usage = client.summarize_text(build_daily_prompt(day, day_videos), DAILY_SYSTEM_INSTRUCTION, DAILY_SCHEMA)
    headline, bullets = clean_daily(data)
    entry = {
        "date": day,
        "headline": headline,
        "bullets": bullets,
        "video_count": len(day_videos),
        "created_at": format_time(now),
    }
    days = [other for other in days if other.get("date") != day] + [entry]
    days.sort(key=lambda other: str(other.get("date")), reverse=True)
    store.write_json_atomic(Path(data_dir) / DAILY_FILE, {"schema_version": store.SCHEMA_VERSION, "days": days[:DAYS_KEPT]})
    log.info("Daily digest for %s written from %d videos (input_tokens=%s)", day, len(day_videos), usage.input_tokens)


def newest_day(videos: list[Video]) -> tuple[str | None, list[Video]]:
    """The newest UTC publish date with at least MIN_VIDEOS_PER_DAY summarized videos."""
    by_day: dict[str, list[Video]] = {}
    for video in videos:
        if video.summary_status == "ok" and video.summary:
            by_day.setdefault(video.published_at[:10], []).append(video)
    for day in sorted(by_day, reverse=True):
        if len(by_day[day]) >= MIN_VIDEOS_PER_DAY:
            return day, by_day[day]
    return None, []


def build_daily_prompt(day: str, videos: list[Video]) -> str:
    lines = [f"Videos published on {day}:"]
    for video in videos:
        tools = ", ".join(video.summary.tools) or "none"
        lines.append(f"- [{video.summary.topic}] {video.summary.tldr} (tools: {tools})")
    return "\n".join(lines)


def clean_daily(data: dict) -> tuple[str, list[str]]:
    """Check the answer: a headline and 3 to 5 non-empty bullets. Raises ValueError otherwise."""
    headline = " ".join(str(data.get("headline") or "").split())
    raw_bullets = data.get("bullets") if isinstance(data.get("bullets"), list) else []
    bullets = [" ".join(item.split()) for item in raw_bullets if isinstance(item, str) and item.strip()]
    if not headline or len(bullets) < 3:
        raise ValueError("the daily answer needs a headline and at least 3 bullets")
    return headline, bullets[:5]


def load_days(data_dir: Path) -> list[dict]:
    """Earlier entries. A missing or unreadable file means we start a fresh list."""
    path = data_dir / DAILY_FILE
    if not path.exists():
        return []
    try:
        days = json.loads(path.read_text(encoding="utf-8"))["days"]
        return [entry for entry in days if isinstance(entry, dict)]
    except (OSError, ValueError, KeyError, TypeError) as error:
        log.warning("daily.json is unreadable (%s), starting a fresh one", type(error).__name__)
        return []
