"""Plain data classes for channels, videos and summaries.

The field names match the JSON data contract that the page reads, so to_dict() output can be
written to videos.json as it is.
"""

import re
from dataclasses import dataclass, field

DESCRIPTION_LIMIT = 3000
QUEUED_DETAIL = "Summary queued for a later run."


@dataclass
class Channel:
    """One entry from channels.yaml."""

    id: str
    name: str


# Channel pictures are only stored when they come from YouTube's own image host. The page puts the
# URL straight into an <img>, so anything else (another host, a "javascript:" value, a typo in a
# future API answer) is dropped and the page shows its fallback instead.
AVATAR_HOST_PREFIX = "https://yt3.ggpht.com/"


def safe_avatar_url(url) -> str | None:
    """The URL if it is a picture on YouTube's image host, otherwise None."""
    if isinstance(url, str) and url.startswith(AVATAR_HOST_PREFIX) and not any(c.isspace() for c in url):
        return url
    return None


@dataclass
class ChannelInfo:
    """What the page shows about a channel next to its videos: its name and profile picture.

    Stored under "channels" in videos.json, keyed by channel id. A channel without a usable
    picture is written without "avatar_url", so the page knows to show its fallback.
    """

    name: str
    avatar_url: str | None = None

    def to_dict(self) -> dict:
        data = {"name": self.name}
        if self.avatar_url:
            data["avatar_url"] = self.avatar_url
        return data

    @classmethod
    def from_dict(cls, data) -> "ChannelInfo | None":
        """Read a stored entry back. A damaged entry is dropped rather than failing the store:
        the next run with an API key writes it again."""
        if not isinstance(data, dict) or not isinstance(data.get("name"), str) or not data["name"].strip():
            return None
        return cls(name=data["name"], avatar_url=safe_avatar_url(data.get("avatar_url")))


@dataclass
class KeyPoint:
    """One key point of a summary. `t` is seconds into the video, or None if unknown."""

    text: str
    t: int | None = None

    def to_dict(self) -> dict:
        return {"text": self.text, "t": self.t}

    @classmethod
    def from_dict(cls, data: dict) -> "KeyPoint":
        return cls(text=data["text"], t=data.get("t"))


@dataclass
class Summary:
    """What the LLM wrote about one video."""

    tldr: str
    key_points: list[KeyPoint]
    tools: list[str]
    topic: str
    model: str
    created_at: str
    watch_if: str | None = None
    coverage: dict | None = None

    def to_dict(self) -> dict:
        return {
            "tldr": self.tldr,
            "key_points": [point.to_dict() for point in self.key_points],
            "tools": list(self.tools),
            "topic": self.topic,
            "watch_if": self.watch_if,
            "model": self.model,
            "created_at": self.created_at,
            "coverage": self.coverage,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Summary":
        return cls(
            tldr=data["tldr"],
            key_points=[KeyPoint.from_dict(point) for point in data.get("key_points", [])],
            tools=list(data.get("tools", [])),
            topic=data["topic"],
            model=data["model"],
            created_at=data["created_at"],
            watch_if=data.get("watch_if"),
            coverage=data.get("coverage"),
        )


# A count is plain ASCII digits. Twelve digits is far above any real YouTube count (the record is
# in the billions), so anything longer is a broken payload, not a number to show.
_COUNT_RE = re.compile(r"^[0-9]{1,12}$")


def parse_count(value) -> int | None:
    """A view, like or comment count as the source sent it (the API sends strings).

    Anything that is not a whole number of 0 or more becomes None, because a missing number is
    better than a wrong one.
    """
    if isinstance(value, int):
        value = str(value)  # a bool becomes "True" here and is refused below, as it should be
    if not isinstance(value, str) or not _COUNT_RE.match(value.strip()):
        return None
    return int(value.strip())


@dataclass
class Stats:
    """How a video is doing when we last looked. Uploaders can hide likes and turn comments off,
    so those two may be None; views are always there, otherwise there is no Stats at all."""

    views: int
    likes: int | None
    comments: int | None
    as_of: str

    def to_dict(self) -> dict:
        return {"views": self.views, "likes": self.likes, "comments": self.comments, "as_of": self.as_of}

    @classmethod
    def from_dict(cls, data) -> "Stats | None":
        """Read stored numbers back. Old records have none, and a damaged entry is dropped
        rather than failing the whole store over a number the next run refreshes anyway."""
        if not isinstance(data, dict) or not isinstance(data.get("as_of"), str):
            return None
        return make_stats(data.get("views"), data.get("likes"), data.get("comments"), data["as_of"])


def make_stats(views, likes, comments, as_of: str) -> Stats | None:
    """Build Stats from raw values. Without a usable view count there is nothing to sort by: None."""
    view_count = parse_count(views)
    if view_count is None:
        return None
    return Stats(views=view_count, likes=parse_count(likes), comments=parse_count(comments), as_of=as_of)


@dataclass
class Video:
    """One video in the store. New videos start as a pending summary (see new_video)."""

    id: str
    url: str
    title: str
    channel_id: str
    channel_name: str
    published_at: str
    thumbnail_url: str
    duration_seconds: int | None
    description: str
    source: str  # "api" or "rss"
    first_seen_at: str
    summary_status: str = "pending"  # "pending", "ok" or "failed"
    summary_mode: str | None = None  # "video", "description" or None
    status_reason: str | None = "not_started"
    status_detail: str | None = QUEUED_DETAIL
    attempts: int = 0
    last_attempt_at: str | None = None
    summary: Summary | None = field(default=None)
    stats: Stats | None = None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "url": self.url,
            "title": self.title,
            "channel_id": self.channel_id,
            "channel_name": self.channel_name,
            "published_at": self.published_at,
            "thumbnail_url": self.thumbnail_url,
            "duration_seconds": self.duration_seconds,
            "description": self.description,
            "source": self.source,
            "first_seen_at": self.first_seen_at,
            "summary_status": self.summary_status,
            "summary_mode": self.summary_mode,
            "status_reason": self.status_reason,
            "status_detail": self.status_detail,
            "attempts": self.attempts,
            "last_attempt_at": self.last_attempt_at,
            "summary": self.summary.to_dict() if self.summary else None,
            "stats": self.stats.to_dict() if self.stats else None,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Video":
        summary = data.get("summary")
        return cls(
            id=data["id"],
            url=data["url"],
            title=data["title"],
            channel_id=data["channel_id"],
            channel_name=data["channel_name"],
            published_at=data["published_at"],
            thumbnail_url=data["thumbnail_url"],
            duration_seconds=data.get("duration_seconds"),
            description=data.get("description", ""),
            source=data["source"],
            first_seen_at=data["first_seen_at"],
            summary_status=data.get("summary_status", "pending"),
            summary_mode=data.get("summary_mode"),
            status_reason=data.get("status_reason"),
            status_detail=data.get("status_detail"),
            attempts=data.get("attempts", 0),
            last_attempt_at=data.get("last_attempt_at"),
            summary=Summary.from_dict(summary) if summary else None,
            stats=Stats.from_dict(data.get("stats")),
        )


def video_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def default_thumbnail(video_id: str) -> str:
    """YouTube serves this image for every public video, so it is a safe fallback."""
    return f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"


# YouTube thumbnail file names from smallest to largest (default is 120x90, maxresdefault 1280x720).
_THUMBNAIL_FILES = ("default", "mqdefault", "hqdefault", "sddefault", "maxresdefault")


def thumbnail_rank(url: str | None) -> int:
    """How large a YouTube thumbnail URL is, as a number we can compare. Unknown URLs rank lowest."""
    if not url:
        return -1
    name = url.rsplit("/", 1)[-1].split(".", 1)[0]
    return _THUMBNAIL_FILES.index(name) if name in _THUMBNAIL_FILES else -1


def clean_description(text: str | None) -> str:
    """Collapse whitespace and cut to a size that keeps videos.json small."""
    collapsed = " ".join((text or "").split())
    return collapsed[:DESCRIPTION_LIMIT]


def new_video(
    *,
    video_id: str,
    title: str,
    channel_id: str,
    channel_name: str,
    published_at: str,
    thumbnail_url: str | None,
    duration_seconds: int | None,
    description: str | None,
    source: str,
    seen_at: str,
    stats: Stats | None = None,
) -> Video:
    """Build a freshly fetched video in the "summary queued" state."""
    return Video(
        id=video_id,
        url=video_url(video_id),
        title=title.strip(),
        channel_id=channel_id,
        channel_name=channel_name,
        published_at=published_at,
        thumbnail_url=thumbnail_url or default_thumbnail(video_id),
        duration_seconds=duration_seconds,
        description=clean_description(description),
        source=source,
        first_seen_at=seen_at,
        stats=stats,
    )
