"""The daily brief (daily.json): one short headline and a few bullets for one UTC publish day.

The day is the newest UTC publish date that has at least MIN_VIDEOS_PER_DAY (2) summarized
videos (see newest_day), so it is not always today. Each day keeps its own entry; the newest
DAYS_KEPT entries are kept.

Why it is cheap and safe: it is one text-only call that sees only the summaries we already
stored (TL;DRs, topics, tools), never the videos, so it cannot add facts the summaries do not
have. It runs only when the day got a new summary, or when the day's entry does not cover all
of the day's summaries yet (the call failed in an earlier run, so the next run makes up for it).
It uses the same model ladder as the summaries (GEMINI_MODELS, best first) and skips the models
switched off for today, and the models the summarize step skipped for the rest of this run. It
is optional: any failure is logged and ignored, and it never changes the state or message of
the run's LLM status. It does share the daily budget with the summaries: its request is counted,
and a model whose day is used up (or that cannot be used with our key) is switched off for the
day, as in the step.
"""

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Callable

from digest import store
from digest.config import Settings
from digest.models import Video
from digest.summarize import gemini, step
from digest.summarize.budget import DailyBudget
from digest.timeutil import format_time

log = logging.getLogger(__name__)

DAILY_FILE = "daily.json"
DAYS_KEPT = 14
MIN_VIDEOS_PER_DAY = 2
# The prompt asks for at most 16 words (headline) and 24 words (a bullet); text far past these
# caps is not an overview any more.
MAX_HEADLINE_CHARS = 200
MAX_BULLET_CHARS = 300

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
    skip_models: list[str] | tuple[str, ...] = (),
) -> None:
    """Write or refresh the daily.json entry of the newest day with enough summaries (see
    newest_day). Never raises.

    skip_models: models the summarize step skipped for the rest of this run (busy right now).
    """
    try:
        _update(data_dir, videos, settings, budget, set(new_summary_ids), now, client_factory, skip_models)
    except Exception as error:  # optional block: whatever goes wrong, the run carries on
        log.warning("Daily digest skipped: %s: %s", type(error).__name__, error)


def _update(data_dir, videos, settings, budget, new_ids, now, client_factory, skip_models=()) -> None:
    if not settings.gemini_api_key:
        return
    day, day_videos = newest_day(videos)
    if day is None:
        log.info("Daily digest: no day has %d summaries yet", MIN_VIDEOS_PER_DAY)
        return
    days = load_days(Path(data_dir))
    entry = next((other for other in days if other.get("date") == day), None)
    # Up to date: the entry was written from all of the day's summaries and none of them is new.
    # Comparing the count makes up for a run in which this call failed after new summaries.
    covers_the_day = entry is not None and entry.get("video_count") == len(day_videos)
    if covers_the_day and not any(video.id in new_ids for video in day_videos):
        log.info("Daily digest for %s is up to date", day)
        return
    if not budget.may_request():
        log.info("Daily digest skipped: our daily AI budget is used up")
        return

    model, headline, bullets, usage = ask_ladder(
        build_daily_prompt(day, day_videos), settings, budget, client_factory, skip_models
    )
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
    log.info(
        "Daily digest for %s written by %s from %d videos (input_tokens=%s)",
        day, model, len(day_videos), usage.input_tokens,
    )


def ask_ladder(daily_prompt: str, settings: Settings, budget: DailyBudget, client_factory, skip_models=()) -> tuple:
    """Ask the models in ladder order and return (model, headline, bullets, usage) of the first
    usable answer. A model whose day is used up is switched off for today, as in the summary step.
    A model in skip_models is skipped like a switched-off one.
    Raises the last failure when no model answered, so the caller logs why the block was skipped.
    """
    client_factory = client_factory or step.make_client
    last_error: Exception = RuntimeError("no model could be asked")
    for model in settings.gemini_models:
        if budget.is_off(model) or model in skip_models:
            continue
        if not budget.may_request():
            break
        budget.record_request()
        try:
            client = client_factory(settings.gemini_api_key, model)
            data, usage = client.summarize_text(daily_prompt, DAILY_SYSTEM_INSTRUCTION, DAILY_SCHEMA)
            headline, bullets = clean_daily(data)
        except gemini.GeminiError as error:
            if error.kind in (gemini.DAILY_QUOTA, gemini.MODEL_UNAVAILABLE):
                budget.switch_off(model, error.kind)
            elif error.kind == gemini.CONFIG:
                raise  # the key itself is wrong: no model will work
            log.info("Daily digest: %s failed (%s), trying the next model", model, error.kind)
            last_error = error
            continue
        except ValueError as error:
            log.info("Daily digest: the answer of %s failed our checks, trying the next model", model)
            last_error = error
            continue
        return model, headline, bullets, usage
    raise last_error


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
    """Check the answer: a headline of at most MAX_HEADLINE_CHARS and 3 to 5 non-empty bullets.
    Bullets longer than MAX_BULLET_CHARS are dropped. Raises ValueError otherwise."""
    if not isinstance(data.get("headline"), str):
        raise ValueError("the daily headline must be text")
    headline = " ".join(data["headline"].split())
    if len(headline) > MAX_HEADLINE_CHARS:
        raise ValueError(f"the daily headline has {len(headline)} characters, at most {MAX_HEADLINE_CHARS} allowed")
    raw_bullets = data.get("bullets") if isinstance(data.get("bullets"), list) else []
    bullets = [" ".join(item.split()) for item in raw_bullets if isinstance(item, str) and item.strip()]
    bullets = [bullet for bullet in bullets if len(bullet) <= MAX_BULLET_CHARS]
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
