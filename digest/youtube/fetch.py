"""Fetch every channel, choosing the API or the feed, and never let one failure stop the run.

Rules (see the README, "How fetching works"):
- With a YouTube API key, each channel is tried on the API first.
- If the API says the quota is used up or the key is bad, every remaining channel in this run
  uses the feed, and the run is reported as degraded.
- Any other API error for one channel: try the feed for that channel only.
- A channel that fails on both paths is reported as an error; the other channels carry on.

View counts come along with the fetch on both paths. refresh_stats then updates the stored videos
the fetch did not cover, which only the API can do. refresh_channel_info reads the channels' names
and profile pictures, which also only the API has (the feed carries no channel picture).
"""

import logging
from dataclasses import dataclass, field

from digest.config import Settings
from digest.models import Channel, ChannelInfo, Stats, Video
from digest.timeutil import format_time, utc_now
from digest.youtube import FetchError, api, make_session, rss

log = logging.getLogger(__name__)


@dataclass
class ChannelResult:
    """What happened to one channel in this run."""

    channel: Channel
    state: str  # "ok" or "error"
    source: str | None  # "api", "rss", or None when nothing worked
    message: str | None
    last_checked_at: str
    videos: list[Video] = field(default_factory=list)
    channel_name: str | None = None  # the name YouTube reported, if any

    @property
    def name(self) -> str:
        return self.channel_name or self.channel.name


@dataclass
class FetchReport:
    results: list[ChannelResult]
    api_problem: str | None = None  # None, "quota" or "invalid_key"


def fetch_all(channels: list[Channel], settings: Settings, session=None) -> FetchReport:
    """Fetch all channels in config order. Network errors and bad payloads never raise from here."""
    session = session or make_session()
    use_api = settings.youtube_api_key is not None
    report = FetchReport(results=[])

    for channel in channels:
        checked_at = format_time(utc_now())
        api_note = None
        if use_api:
            try:
                videos, name = api.fetch_channel(
                    session, channel, settings.youtube_api_key, settings.http_timeout_seconds, checked_at
                )
                report.results.append(ChannelResult(channel, "ok", "api", None, checked_at, videos, name))
                continue
            except api.QuotaExceeded:
                report.api_problem, use_api = "quota", False
                log.warning("YouTube API quota is used up; the remaining channels use the feed")
            except api.InvalidKey:
                report.api_problem, use_api = "invalid_key", False
                log.warning("YouTube API key was rejected; the remaining channels use the feed")
            except FetchError as error:
                api_note = str(error)
                log.warning("API failed for %s (%s); trying the feed", channel.name, error)
            except Exception:  # a bug or a surprise payload must not stop the other channels
                api_note = "unexpected error"
                log.exception("API path crashed for %s; trying the feed", channel.name)

        report.results.append(_fetch_from_feed(session, channel, settings, checked_at, api_note))
    return report


def _fetch_from_feed(session, channel: Channel, settings: Settings, checked_at: str, api_note: str | None) -> ChannelResult:
    try:
        videos, name = rss.fetch_feed(session, channel, settings.http_timeout_seconds, checked_at)
        return ChannelResult(channel, "ok", "rss", None, checked_at, videos, name)
    except FetchError as error:
        reason = str(error)
    except Exception:
        log.exception("Feed path crashed for %s", channel.name)
        reason = "unexpected error"
    message = f"Could not be checked: {reason}."
    if api_note:
        message = f"Could not be checked: the API failed ({api_note}) and so did the feed ({reason})."
    return ChannelResult(channel, "error", None, message, checked_at)


def refresh_stats(video_ids: list[str], settings: Settings, session, api_problem: str | None) -> dict[str, Stats]:
    """Read the current numbers of these videos, 50 ids per API call (1 quota unit each).

    Without a key there is nothing to do: the feed numbers came with the fetch. A failure stops
    the refresh, logs one line and returns what was read so far, so the other videos keep their
    earlier numbers. It never degrades the run: slightly old counts are not worth a warning.
    """
    if settings.youtube_api_key is None or not video_ids:
        return {}
    if api_problem is not None:
        log.info("View counts not refreshed: the YouTube API is not usable in this run (%s)", api_problem)
        return {}
    as_of = format_time(utc_now())
    fresh: dict[str, Stats] = {}
    try:
        for start in range(0, len(video_ids), api.IDS_PER_CALL):
            batch = video_ids[start:start + api.IDS_PER_CALL]
            fresh.update(api.fetch_stats(session, batch, settings.youtube_api_key, settings.http_timeout_seconds, as_of))
    except FetchError as error:
        log.warning("View count refresh stopped (%s); the videos not reached keep their earlier numbers", error)
    except Exception:  # a bug or a surprise payload must not cost the run its new videos
        log.exception("View count refresh crashed; the videos not reached keep their earlier numbers")
    log.info("View counts read for %d of %d stored videos", len(fresh), len(video_ids))
    return fresh


def refresh_channel_info(
    channels: list[Channel], settings: Settings, session, api_problem: str | None
) -> tuple[dict[str, ChannelInfo], bool]:
    """Read the name and profile picture of every tracked channel, 50 per API call (1 quota unit each).

    Returns (what was read, whether a call failed). Without a key, or when the fetch already found
    the quota used up or the key rejected, no call is made: the stored pictures stay as they are.
    A failure stops here and keeps what was read so far; it never fails the run, and the caller
    keeps the stored entry of every channel it did not read.
    """
    if settings.youtube_api_key is None or not channels:
        return {}, False
    if api_problem is not None:
        log.info("Channel pictures not refreshed: the YouTube API is not usable in this run (%s)", api_problem)
        return {}, False
    fresh: dict[str, ChannelInfo] = {}
    try:
        for start in range(0, len(channels), api.IDS_PER_CALL):
            batch = channels[start:start + api.IDS_PER_CALL]
            fresh.update(api.fetch_channel_info(session, batch, settings.youtube_api_key, settings.http_timeout_seconds))
    except FetchError as error:
        log.warning("Channel picture refresh failed (%s); the stored pictures are kept", error)
        return fresh, True
    except Exception:  # a bug or a surprise payload must not cost the run its new videos
        log.exception("Channel picture refresh crashed; the stored pictures are kept")
        return fresh, True
    with_picture = sum(1 for info in fresh.values() if info.avatar_url)
    log.info("Channel pictures read for %d of %d channels", with_picture, len(channels))
    return fresh, False
