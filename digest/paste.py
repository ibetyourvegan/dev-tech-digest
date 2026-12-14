"""Summarize one public video for the Worker, without opening the digest store.

python -m digest.paste --video-id Tn6-PIqc4UM --out result.json
"""

import argparse
import json
import logging
import re
import sys
from pathlib import Path

import requests

from digest import store
from digest.config import CHANNEL_ID_RE, PasteSettings, load_paste_settings
from digest.models import Channel, Video, default_thumbnail, new_video, video_url
from digest.summarize import gemini, step
from digest.summarize.budget import DailyBudget
from digest.timeutil import format_time, quota_day, utc_now
from digest.youtube import api, make_session

VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
OEMBED_URL = "https://www.youtube.com/oembed"
MAX_RESULT_BYTES = 32 * 1024
MESSAGES = {
    "not_found": "YouTube could not find a public video with this ID.",
    "live": "This video is live or has not started yet. Try again when it has ended.",
    "unavailable": "The AI could not open this video and its description is too short to summarize.",
    "busy": "The AI service is busy or took too long, so please try again later.",
    "quota": "The free AI quota is used up until midnight US Pacific time.",
    "not_configured": "Video summaries are not configured right now.",
    "error": "We could not summarize this video, so please try again later.",
}


def _failed(reason: str, seconds: int = 0) -> dict:
    return {
        "schema_version": 1, "state": "failed", "reason": reason, "message": MESSAGES[reason],
        "seconds_used": seconds, "finished_at": format_time(utc_now()),
    }


def _label(value) -> str:
    """Bound the two labels before they reach the prompt and the result document."""
    return value.strip()[:200] if isinstance(value, str) else ""


def _parse_video(data: dict, video_id: str, seen_at: str) -> Video | str:
    """Keep only the item we asked for. The hourly parser handles dates, stats and duration."""
    items = data.get("items")
    if not isinstance(items, list):
        raise ValueError("Invalid video list")
    item = next((v for v in items if isinstance(v, dict) and v.get("id") == video_id), None)
    if item is None:
        return "not_found"
    snippet = item["snippet"]
    if snippet.get("liveBroadcastContent") in ("live", "upcoming"):
        return "live"
    channel_id = _label(snippet.get("channelId"))
    channel = Channel(id=channel_id if CHANNEL_ID_RE.fullmatch(channel_id) else "", name="")
    videos, _ = api.parse_videos({"items": [item]}, channel, seen_at)
    if not videos:
        raise ValueError("Missing video details")
    video = videos[0]
    video.title = _label(video.title)
    video.channel_name = _label(video.channel_name)
    # A missing or zero duration must never disable the cut for a video of unknown length.
    if not video.duration_seconds or video.duration_seconds > 2**53 - 1:
        video.duration_seconds = None
    if not isinstance(video.thumbnail_url, str) or not re.fullmatch(
        rf"https://i\.ytimg\.com/vi/{video_id}/[a-z]+\.jpg", video.thumbnail_url
    ):
        video.thumbnail_url = default_thumbnail(video_id)
    return video


def _lookup(session, video_id: str, settings: PasteSettings) -> Video | str:
    seen_at = format_time(utc_now())
    timeout = settings.http_timeout_seconds
    if settings.youtube_api_key:
        params = {
            "part": "snippet,contentDetails,statistics,liveStreamingDetails",
            "id": video_id, "key": settings.youtube_api_key,
        }
        try:
            # One quota unit. Go straight to oEmbed on failure instead of retrying.
            reply = session.get(f"{api.API_BASE}/videos", params=params, timeout=timeout)
            if reply.status_code == 200:
                return _parse_video(reply.json(), video_id, seen_at)
        except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError, OverflowError):
            pass  # The network failed or the payload was damaged. Never log the URL or body.

    reply = session.get(OEMBED_URL, params={"url": video_url(video_id), "format": "json"}, timeout=timeout)
    if reply.status_code in (400, 404):
        return "not_found"
    if reply.status_code != 200:
        return "error"
    data = reply.json()
    title, author = _label(data.get("title")), _label(data.get("author_name"))
    if not title or not author:
        return "error"
    # oEmbed supplies no publication time or channel id. Do not invent either.
    return new_video(
        video_id=video_id, title=title, channel_id="", channel_name=author, published_at="",
        thumbnail_url=None, duration_seconds=None, description=None, source="oembed", seen_at=seen_at,
    )


def _summarize(video: Video, settings: PasteSettings, client_factory) -> dict:
    now = utc_now()
    limit = settings.max_video_minutes * 60
    # The Worker reserved this much already. The ladder's counters live only for this one video.
    budget = DailyBudget(day=quota_day(now), max_requests=settings.max_llm_requests_per_day, max_video_seconds=limit)
    report = step.LlmReport(budget=budget)
    quiet = logging.Logger(__name__)
    quiet.disabled = True  # provider messages can repeat user input
    run = step.SummarizeRun(settings, report, client_factory, now, logger=quiet)
    # Count the requested clip once across retries, even if the last model failed.
    seconds = run.end_offset(video) or video.duration_seconds
    try:
        run.go([video])
    except Exception:
        return _failed("error", seconds if run.video_requested else 0)

    if not run.video_requested:
        seconds = 0
    if video.summary_status == "ok":
        return {
            "schema_version": 1, "state": "done", "video": video.to_dict(),
            "seconds_used": 0 if video.summary_mode == "description" else seconds,
            "finished_at": format_time(utc_now()),
        }
    if video.status_reason == "video_unavailable":
        return _failed("unavailable", seconds)
    if report.state == "daily_quota":
        return _failed("quota", seconds)
    if run.last_failure_busy or report.state == "rate_limited":
        return _failed("busy", seconds)
    return _failed("error", seconds)


def _run(video_id: str, session, client_factory) -> dict:
    settings = load_paste_settings()
    if not settings.gemini_api_key:
        return _failed("not_configured")
    if session is None:
        session = make_session()
        session.max_redirects = 0  # keep requests and credentials on their original hosts
    video = _lookup(session, video_id, settings)
    if isinstance(video, str):
        return _failed(video)

    def make_client(api_key, model):
        return gemini.GeminiClient(api_key, model, session=session, timeout=settings.model_timeout_seconds)

    return _summarize(video, settings, client_factory or make_client)


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally repeats unrecognized input in the log.
        super().error("Provide an 11-character YouTube video ID and a writable result file.")


def main(argv: list[str] | None = None, session=None, client_factory=None) -> int:
    parser = _Parser(prog="python -m digest.paste", allow_abbrev=False)
    parser.add_argument("--video-id", required=True)
    parser.add_argument("--out", type=Path, required=True)
    words = list(sys.argv[1:] if argv is None else argv)
    # A valid id may start with a dash. Bind it to the option before argparse sees it.
    if "--video-id" in words:
        at = words.index("--video-id")
        if at + 1 < len(words):
            words[at:at + 2] = ["--video-id=" + words[at + 1]]
    args = parser.parse_args(words)
    if not VIDEO_ID.fullmatch(args.video_id) or args.out.name in ("videos.json", "daily.json", "status.json"):
        parser.error("Invalid arguments")
    try:
        if args.out.is_dir():
            parser.error("Invalid output file")
        try:
            result = _run(args.video_id, session, client_factory)
        except Exception:
            # Never include an exception from an external service in the result or public log.
            result = _failed("error")
        # Measure the actual encoding used by write_json_atomic, including its final newline.
        text = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
        if len(text.encode("utf-8", errors="replace")) > MAX_RESULT_BYTES:
            result = _failed("error", result["seconds_used"])
        store.write_json_atomic(args.out, result)
    except OSError:
        parser.error("Invalid output file")
    return 0


if __name__ == "__main__":
    sys.exit(main())
