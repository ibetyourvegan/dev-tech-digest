"""Fetch every channel, choosing the API or the feed, and never let one failure stop the run.

Rules (see the README, "How fetching works"):
- With a YouTube API key, each channel is tried on the API first.
- If the API says the quota is used up or the key is bad, every remaining channel in this run
  uses the feed, and the run is reported as degraded.
- Any other API error for one channel: try the feed for that channel only.
- A channel that fails on both paths is reported as an error; the other channels carry on.
"""

import logging
from dataclasses import dataclass, field

from digest.config import Settings
from digest.models import Channel, Video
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
