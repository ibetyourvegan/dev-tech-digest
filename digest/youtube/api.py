"""YouTube Data API v3 path (needs YOUTUBE_API_KEY).

Per channel it makes two calls, 1 quota unit each: playlistItems.list for the newest upload ids,
then videos.list for title, description, thumbnails and duration. Compared with the feed this
adds the video length, which the summarize step uses to stay inside its limits.
"""

import requests

from digest.models import Channel, Video, new_video
from digest.timeutil import normalize_time, parse_duration
from digest.youtube import FetchError, http_get
from digest.youtube.rss import long_form_playlist_id

API_BASE = "https://www.googleapis.com/youtube/v3"
MAX_RESULTS = 15

QUOTA_REASONS = {"quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded", "userRateLimitExceeded"}
KEY_REASONS = {"forbidden", "keyInvalid", "accessNotConfigured"}


class ApiError(FetchError):
    """Any other API failure for one channel. The caller tries the feed for that channel."""


class QuotaExceeded(FetchError):
    """The API quota is used up. The caller switches every remaining channel to the feed."""


class InvalidKey(FetchError):
    """The key was rejected. The caller switches every remaining channel to the feed."""


class PlaylistNotFound(Exception):
    """Internal signal: this playlist id does not exist, try the next one."""


def uploads_playlist_id(channel_id: str) -> str:
    """UCxxxx -> UUxxxx, the playlist of all uploads (used when UULF does not exist)."""
    return "UU" + channel_id[2:]


def fetch_channel(
    session, channel: Channel, api_key: str, timeout: float, seen_at: str
) -> tuple[list[Video], str | None]:
    """Return (videos, channel name from the API). Raises QuotaExceeded, InvalidKey or ApiError."""
    try:
        ids = _playlist_video_ids(session, long_form_playlist_id(channel.id), api_key, timeout)
    except PlaylistNotFound:
        try:
            ids = _playlist_video_ids(session, uploads_playlist_id(channel.id), api_key, timeout)
        except PlaylistNotFound:
            raise ApiError("the channel has no uploads playlist") from None
    if not ids:
        return [], None

    params = {"part": "snippet,contentDetails", "id": ",".join(ids[:50]), "key": api_key}
    data = _get_json(session, f"{API_BASE}/videos", params, timeout)
    return parse_videos(data, channel, seen_at)


def _playlist_video_ids(session, playlist_id: str, api_key: str, timeout: float) -> list[str]:
    params = {"part": "contentDetails", "playlistId": playlist_id, "maxResults": MAX_RESULTS, "key": api_key}
    data = _get_json(session, f"{API_BASE}/playlistItems", params, timeout)
    ids = []
    for item in data.get("items", []):
        video_id = (item.get("contentDetails") or {}).get("videoId")
        if video_id:
            ids.append(video_id)
    return ids


def _get_json(session, url: str, params: dict, timeout: float) -> dict:
    response = http_get(session, url, params, timeout)
    if response.status_code != 200:
        raise_for_api_error(response)
    try:
        data = response.json()
    except ValueError:
        raise ApiError("the YouTube API sent a reply that was not JSON") from None
    if not isinstance(data, dict):
        raise ApiError("the YouTube API sent an unexpected reply")
    return data


def raise_for_api_error(response: requests.Response) -> None:
    """Turn an API error reply into the matching exception, using the documented error reasons."""
    status = response.status_code
    try:
        error = response.json().get("error", {})
    except (ValueError, AttributeError):
        error = {}
    reasons = {item.get("reason") for item in error.get("errors", []) if isinstance(item, dict)}
    reasons |= {item.get("reason") for item in error.get("details", []) if isinstance(item, dict)}

    if status == 404 and "playlistNotFound" in reasons:
        raise PlaylistNotFound()
    if status == 403 and reasons & QUOTA_REASONS:
        raise QuotaExceeded("the YouTube API daily quota is used up")
    if (status == 400 and "API_KEY_INVALID" in reasons) or (status == 403 and reasons & KEY_REASONS):
        raise InvalidKey("the YouTube API key was rejected")
    raise ApiError(f"the YouTube API answered HTTP {status}")


def parse_videos(data: dict, channel: Channel, seen_at: str) -> tuple[list[Video], str | None]:
    """Build videos from a videos.list reply. Live and upcoming streams are skipped for now:
    they come back as normal videos once the stream has ended."""
    videos: list[Video] = []
    channel_name: str | None = None
    for item in data.get("items", []):
        snippet = item.get("snippet") or {}
        details = item.get("contentDetails") or {}
        if snippet.get("liveBroadcastContent") in ("live", "upcoming"):
            continue
        video_id = item.get("id")
        title = snippet.get("title") or ""
        if not video_id or not title.strip() or not snippet.get("publishedAt"):
            continue
        try:
            published_at = normalize_time(snippet["publishedAt"])
        except ValueError:
            continue
        name = (snippet.get("channelTitle") or "").strip()
        channel_name = channel_name or name or None
        videos.append(
            new_video(
                video_id=video_id,
                title=title,
                channel_id=channel.id,
                channel_name=name or channel.name,
                published_at=published_at,
                thumbnail_url=_best_thumbnail(snippet.get("thumbnails") or {}),
                duration_seconds=parse_duration(details.get("duration")),
                description=snippet.get("description"),
                source="api",
                seen_at=seen_at,
            )
        )
    return videos, channel_name


# Largest first. The API lists only the sizes that exist for a video ("maxres" is often missing),
# so the first one found is the sharpest image available, with no guessing.
THUMBNAIL_SIZES = ("maxres", "standard", "high", "medium", "default")


def _best_thumbnail(thumbnails: dict) -> str | None:
    """The largest thumbnail the API lists: the page shows it full width on phones."""
    for size in THUMBNAIL_SIZES:
        url = (thumbnails.get(size) or {}).get("url")
        if url:
            return url
    return None
