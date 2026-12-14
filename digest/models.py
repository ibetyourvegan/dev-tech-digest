"""Plain data classes for channels, videos and summaries.

The field names match the JSON data contract that the page reads, so to_dict() output can be
written to videos.json as it is.
"""

from dataclasses import dataclass, field

DESCRIPTION_LIMIT = 3000
QUEUED_DETAIL = "Summary queued. It will be written on the next run."


@dataclass
class Channel:
    """One entry from channels.yaml."""

    id: str
    name: str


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
    )
