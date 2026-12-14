"""Public channel feed (no API key needed).

A feed lists the 15 newest entries. It carries no video length, so duration_seconds stays None.
We ask for the long-form uploads playlist (UULF...) first, which leaves out Shorts and live
streams. Some channels have no such playlist; then the plain channel feed is used.
"""

import xml.etree.ElementTree as ET

from digest.models import Channel, Video, new_video
from digest.timeutil import normalize_time
from digest.youtube import FetchError, http_get

FEED_URL = "https://www.youtube.com/feeds/videos.xml"

NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "media": "http://search.yahoo.com/mrss/",
}


def long_form_playlist_id(channel_id: str) -> str:
    """UCxxxx -> UULFxxxx, the playlist of long-form uploads."""
    return "UULF" + channel_id[2:]


def fetch_feed(session, channel: Channel, timeout: float, seen_at: str) -> tuple[list[Video], str | None]:
    """Return (videos, channel name from the feed). Raises FetchError when both feeds fail."""
    response = http_get(session, FEED_URL, {"playlist_id": long_form_playlist_id(channel.id)}, timeout)
    if response.status_code == 404:
        response = http_get(session, FEED_URL, {"channel_id": channel.id}, timeout)
    if response.status_code != 200:
        raise FetchError(f"the channel feed answered HTTP {response.status_code}")
    return parse_feed(response.content, channel, seen_at)


def parse_feed(xml_bytes: bytes, channel: Channel, seen_at: str) -> tuple[list[Video], str | None]:
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        raise FetchError("the channel feed was not valid XML") from None
    if root.tag != f"{{{NS['atom']}}}feed":
        raise FetchError("the channel feed had an unexpected format")

    feed_author = (root.findtext("atom:author/atom:name", default="", namespaces=NS) or "").strip()
    videos: list[Video] = []
    for entry in root.findall("atom:entry", NS):
        video = _parse_entry(entry, channel, feed_author, seen_at)
        if video is not None:
            videos.append(video)
    return videos, feed_author or None


def _parse_entry(entry: ET.Element, channel: Channel, feed_author: str, seen_at: str) -> Video | None:
    """Skip an entry that lacks an id, title or date instead of failing the whole channel."""
    video_id = (entry.findtext("yt:videoId", default="", namespaces=NS) or "").strip()
    title = entry.findtext("atom:title", default="", namespaces=NS) or ""
    published = entry.findtext("atom:published", default="", namespaces=NS) or ""
    if not video_id or not title.strip() or not published:
        return None
    try:
        published_at = normalize_time(published)
    except ValueError:
        return None

    author = (entry.findtext("atom:author/atom:name", default="", namespaces=NS) or "").strip()
    thumbnail = entry.find("media:group/media:thumbnail", NS)
    return new_video(
        video_id=video_id,
        title=title,
        channel_id=channel.id,
        channel_name=author or feed_author or channel.name,
        published_at=published_at,
        thumbnail_url=thumbnail.get("url") if thumbnail is not None else None,
        duration_seconds=None,
        description=entry.findtext("media:group/media:description", default="", namespaces=NS),
        source="rss",
        seen_at=seen_at,
    )
