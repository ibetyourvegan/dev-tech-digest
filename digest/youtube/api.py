"""YouTube Data API v3 path (needs YOUTUBE_API_KEY).

Per channel it makes two calls, 1 quota unit each: playlistItems.list for the newest upload ids,
then videos.list for title, description, thumbnails, duration and view counts. Compared with the
feed this adds the video length, which the summarize step uses to stay inside its limits.

fetch_stats reads the view counts of up to 50 stored videos in one videos.list call, 1 unit.

fetch_channel_info reads the name and profile picture of up to 50 channels in one channels.list
call, 1 unit. With up to 50 channels in channels.yaml that is one call per run.
"""

import requests

from digest.models import Channel, ChannelInfo, Stats, Video, make_stats, new_video, safe_avatar_url
from digest.timeutil import normalize_time, parse_duration
from digest.youtube import FetchError, http_get
from digest.youtube.rss import long_form_playlist_id

API_BASE = "https://www.googleapis.com/youtube/v3"
MAX_RESULTS = 15
IDS_PER_CALL = 50  # the most ids videos.list and channels.list accept in one call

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

    # "statistics" in the same call costs no extra quota: videos.list is 1 unit whatever the parts.
    params = {"part": "snippet,contentDetails,statistics", "id": ",".join(ids[:IDS_PER_CALL]), "key": api_key}
    data = _get_json(session, f"{API_BASE}/videos", params, timeout)
    return parse_videos(data, channel, seen_at)


def fetch_stats(session, video_ids: list[str], api_key: str, timeout: float, as_of: str) -> dict[str, Stats]:
    """Current numbers for up to 50 ids in one call. Raises QuotaExceeded, InvalidKey or ApiError.

    A deleted or private video is simply missing from the answer, so it is missing from the result.
    """
    params = {"part": "statistics", "id": ",".join(video_ids[:IDS_PER_CALL]), "key": api_key}
    return parse_stats(_get_json(session, f"{API_BASE}/videos", params, timeout), as_of)


def parse_stats(data: dict, as_of: str) -> dict[str, Stats]:
    """Video id -> Stats from a videos.list reply. Items without a usable view count are left out."""
    items = data.get("items", [])
    if not isinstance(items, list):
        raise ApiError("the YouTube API sent an unexpected reply")
    found: dict[str, Stats] = {}
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            continue
        stats = stats_from_api(item.get("statistics"), as_of)
        if stats is not None:
            found[item["id"]] = stats
    return found


def stats_from_api(statistics, as_of: str) -> Stats | None:
    """The API leaves likeCount out when likes are hidden and commentCount out when comments are off."""
    if not isinstance(statistics, dict):
        return None
    return make_stats(statistics.get("viewCount"), statistics.get("likeCount"), statistics.get("commentCount"), as_of)


def fetch_channel_info(
    session, channels: list[Channel], api_key: str, timeout: float
) -> dict[str, ChannelInfo]:
    """Name and profile picture of up to 50 channels in one call. Raises QuotaExceeded, InvalidKey or ApiError."""
    batch = channels[:IDS_PER_CALL]
    params = {
        "part": "snippet",
        "id": ",".join(channel.id for channel in batch),
        "maxResults": IDS_PER_CALL,
        "key": api_key,
    }
    return parse_channel_info(_get_json(session, f"{API_BASE}/channels", params, timeout), batch)


def parse_channel_info(data: dict, channels: list[Channel]) -> dict[str, ChannelInfo]:
    """Channel id -> ChannelInfo from a channels.list reply, for the channels we asked about.

    A channel missing from the answer (deleted, or a wrong id) is missing from the result, so the
    caller keeps what it stored before. The picture is the "default" size (88 x 88, enough for a
    small round avatar) and is kept only on YouTube's image host (see safe_avatar_url).
    """
    items = data.get("items", [])
    if not isinstance(items, list):
        raise ApiError("the YouTube API sent an unexpected reply")
    asked = {channel.id: channel for channel in channels}
    found: dict[str, ChannelInfo] = {}
    for item in items:
        if not isinstance(item, dict) or item.get("id") not in asked:
            continue
        snippet = item.get("snippet") if isinstance(item.get("snippet"), dict) else {}
        title = snippet.get("title") if isinstance(snippet.get("title"), str) else ""
        thumbnails = snippet.get("thumbnails") if isinstance(snippet.get("thumbnails"), dict) else {}
        default = thumbnails.get("default") if isinstance(thumbnails.get("default"), dict) else {}
        found[item["id"]] = ChannelInfo(
            name=title.strip() or asked[item["id"]].name,  # channels.yaml has a name for every channel
            avatar_url=safe_avatar_url(default.get("url")),
        )
    return found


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
                stats=stats_from_api(item.get("statistics"), seen_at),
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
