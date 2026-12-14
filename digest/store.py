"""videos.json is the pipeline's only memory: load it, merge new videos in, save it safely.

A video id that is already stored is never added again, so a video is never queued twice and
its summary is never lost to a later fetch. Its freshly fetched details are only used to fill in
a missing duration or a sharper thumbnail, and to bring its view counts up to date (see _enrich
and apply_stats). The one deliberate second summary comes from the summarize step: its rewrite
pass asks a better model to write an existing summary again (see rewrite_with_better_models in
summarize/step.py).
"""

import json
import logging
import os
import tempfile
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path

from digest.models import ChannelInfo, Stats, Video, thumbnail_rank
from digest.timeutil import format_time, parse_time

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
VIDEOS_FILE = "videos.json"
STATUS_FILE = "status.json"


class StoreError(Exception):
    """videos.json exists but cannot be read. The run stops so the last good file is kept."""


@dataclass
class MergeResult:
    videos: list[Video]
    added: list[Video] = field(default_factory=list)
    enriched: int = 0  # stored feed videos that got their duration from the API
    thumbnails_upgraded: int = 0  # stored videos that got a larger thumbnail from the API


def load_videos(data_dir: str | Path) -> list[Video]:
    """Load the stored videos. A missing folder or file is a normal first run."""
    path = Path(data_dir) / VIDEOS_FILE
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return [Video.from_dict(item) for item in data["videos"]]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise StoreError(
            f"{path} is corrupt ({type(error).__name__}: {error}). "
            "Refusing to overwrite it; fix or remove the file and run again."
        ) from None


def load_channel_info(data_dir: str | Path) -> dict[str, ChannelInfo]:
    """The channel names and pictures stored in videos.json, keyed by channel id.

    The "channels" field is optional (older files and runs without an API key have none), so a
    missing, unreadable or damaged field gives an empty or shorter map, never an error: the
    videos are what matters, and the next run with an API key writes the pictures again.
    Call it after load_videos, which already refuses a corrupt file.
    """
    path = Path(data_dir) / VIDEOS_FILE
    if not path.exists():
        return {}
    try:
        stored = json.loads(path.read_text(encoding="utf-8")).get("channels")
    except (OSError, ValueError, AttributeError):
        return {}
    if not isinstance(stored, dict):
        return {}
    found: dict[str, ChannelInfo] = {}
    for channel_id, entry in stored.items():
        info = ChannelInfo.from_dict(entry)
        if info is not None:
            found[channel_id] = info
    return found


def update_channel_info(
    stored: dict[str, ChannelInfo], fresh: dict[str, ChannelInfo], keep_ids: set[str]
) -> dict[str, ChannelInfo]:
    """Freshly read entries replace stored ones; a channel this run did not read keeps its entry.

    keep_ids are the channels the page can still show: the tracked ones and every channel with
    a video in the store. An entry outside them belongs to a removed channel whose last video
    is gone, so it is dropped.
    """
    combined = {**stored, **fresh}
    return {channel_id: combined[channel_id] for channel_id in sorted(combined) if channel_id in keep_ids}


def load_status(data_dir: str | Path) -> dict:
    """The status.json of the last run, which carries today's LLM budget over to this run.

    Unlike videos.json it is rewritten from scratch every run, so a missing or unreadable file
    is not an error: the run starts with an empty budget for the day.
    """
    path = Path(data_dir) / STATUS_FILE
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        log.warning("%s is unreadable (%s), starting today's LLM budget from zero", path, type(error).__name__)
        return {}
    return data if isinstance(data, dict) else {}


def merge(
    stored: list[Video],
    fetched: list[Video],
    *,
    now: datetime,
    lookback_days: int,
    backfill_per_channel: int,
) -> MergeResult:
    """Add freshly fetched videos to the stored ones.

    - An id that is already stored is skipped (its duration and thumbnail may be improved, see _enrich).
    - An id is added once, even if two channels list it in the same run: the first one wins.
    - Videos published more than lookback_days ago are skipped.
    - A channel with no stored videos yet gets only its backfill_per_channel newest videos,
      so adding a channel does not flood the page (or the LLM quota) with old uploads.
    - For a channel we already know, videos older than its oldest stored video are skipped.
      Without this, the videos the backfill cap left out would sneak in on the next run.
    """
    by_id = {video.id: video for video in stored}
    result = MergeResult(videos=list(stored))
    cutoff = now - timedelta(days=lookback_days)

    oldest_stored: dict[str, datetime] = {}
    for video in stored:
        published = parse_time(video.published_at)
        if video.channel_id not in oldest_stored or published < oldest_stored[video.channel_id]:
            oldest_stored[video.channel_id] = published

    candidates: dict[str, list[Video]] = {}
    seen: set[str] = set()  # ids already taken in this run, across all channels
    for video in fetched:
        existing = by_id.get(video.id)
        if existing is not None:
            _enrich(existing, video, result)
            continue
        published = parse_time(video.published_at)
        if published < cutoff:
            continue
        known_from = oldest_stored.get(video.channel_id)
        if known_from is not None and published < known_from:
            continue
        if video.id in seen:
            continue
        seen.add(video.id)
        candidates.setdefault(video.channel_id, []).append(video)

    for channel_id, channel_videos in candidates.items():
        channel_videos.sort(key=lambda video: video.published_at, reverse=True)
        if channel_id not in oldest_stored:
            channel_videos = channel_videos[:backfill_per_channel]
        result.added.extend(channel_videos)
        result.videos.extend(channel_videos)
    return result


def _enrich(existing: Video, fetched: Video, result: MergeResult) -> None:
    """Fill in what the feed could not give us, and touch nothing else (summary, status, dates).

    The feed has no duration and only a 480x360 thumbnail; the API has the duration and,
    for most videos, a sharper thumbnail. A thumbnail is only ever replaced by a larger one.
    View counts are always taken when the fetch had them: they are newer than the stored ones.
    """
    if fetched.stats is not None:
        existing.stats = _newer_stats(existing.stats, fetched.stats, from_feed=fetched.source == "rss")
    if existing.duration_seconds is None and fetched.duration_seconds is not None:
        existing.duration_seconds = fetched.duration_seconds
        result.enriched += 1
    if thumbnail_rank(fetched.thumbnail_url) > thumbnail_rank(existing.thumbnail_url):
        existing.thumbnail_url = fetched.thumbnail_url
        result.thumbnails_upgraded += 1


def _newer_stats(old: Stats | None, new: Stats, *, from_feed: bool) -> Stats:
    """The feed never carries a comment count, so a feed update keeps the one the API gave earlier
    instead of blanking it until the API is back."""
    if from_feed and old is not None and new.comments is None:
        return replace(new, comments=old.comments)
    return new


def apply_stats(videos: list[Video], fresh: dict[str, Stats]) -> None:
    """Put freshly read numbers on the stored videos.

    A video missing from `fresh` (deleted, private, or its batch failed) keeps the numbers it had.
    """
    for video in videos:
        if video.id in fresh:
            video.stats = fresh[video.id]


def sort_and_trim(videos: list[Video], max_kept: int) -> list[Video]:
    """Newest published first, cut to the newest max_kept."""
    ordered = sorted(videos, key=lambda video: video.published_at, reverse=True)
    return ordered[:max_kept]


def save_videos(
    data_dir: str | Path,
    videos: list[Video],
    *,
    now: datetime,
    max_kept: int,
    channels: dict[str, ChannelInfo] | None = None,
) -> list[Video]:
    """Write videos.json atomically and return the list that was written.

    "channels" is an optional field: it is left out when there is nothing to write, and the page
    and the API server work without it.
    """
    kept = sort_and_trim(videos, max_kept)
    document = {
        "schema_version": SCHEMA_VERSION,
        "updated_at": format_time(now),
        "videos": [video.to_dict() for video in kept],
    }
    if channels:
        document["channels"] = {channel_id: info.to_dict() for channel_id, info in channels.items()}
    write_json_atomic(Path(data_dir) / VIDEOS_FILE, document)
    return kept


def write_json_atomic(path: Path, document: dict) -> None:
    """Write to a temp file in the same folder, then rename over the target.

    A crash halfway leaves the old file untouched, so the page never reads half a file.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        # errors="replace": a lone surrogate from a JSON "\ud83d" escape (a title or answer cut in the
        # middle of an emoji) cannot be written as UTF-8 and would otherwise lose the whole run.
        with os.fdopen(handle, "w", encoding="utf-8", errors="replace") as temp_file:
            json.dump(document, temp_file, indent=2, ensure_ascii=False)
            temp_file.write("\n")
        os.chmod(temp_name, 0o644)  # mkstemp makes the file private; the page must be able to read it
        os.replace(temp_name, path)
    except BaseException:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
        raise


def pending_videos(videos: list[Video]) -> list[Video]:
    """Videos that still need a summary, in the order the summarize step should try them.

    Least recently attempted first (never attempted comes first of all), so one stubborn video
    cannot block the queue; among equals, the newest video first.
    """
    pending = [video for video in videos if video.summary_status == "pending"]
    pending.sort(key=lambda video: video.published_at, reverse=True)
    pending.sort(key=lambda video: video.last_attempt_at or "")  # stable: keeps newest-first among ties
    return pending

