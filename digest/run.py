"""Entry point: python -m digest.run --data-dir PATH [--channels PATH] [--no-summarize]

One run, top to bottom: load settings and channels, load the store, fetch, merge,
summarize (and refresh daily.json), refresh view counts and channel pictures, save videos.json,
write status.json.

Exit code 0 means the run completed, even if some channels failed or the LLM was unavailable:
those are expected limits and are reported in status.json for the page to show.
Exit code 1 means our own fault: bad config, corrupt store, or an unexpected exception.
"""

import argparse
import logging
import os
import sys
from datetime import datetime
from pathlib import Path

from digest import store
from digest.config import ConfigError, Settings, load_channels, load_env_file, load_settings
from digest.models import Channel, ChannelInfo, Video
from digest.summarize.budget import DailyBudget
from digest.summarize.daily import update_daily
from digest.summarize.step import MESSAGES, summarize_pending
from digest.timeutil import format_time, utc_now
from digest.youtube import make_session
from digest.youtube.fetch import FetchReport, fetch_all, refresh_channel_info, refresh_stats

log = logging.getLogger("digest.run")

SCHEDULE = "hourly"
PICTURES_NOT_REFRESHED = "Channel pictures could not be refreshed in this run, so the ones shown are from an earlier run."


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m digest.run", description="Fetch, summarize and store new videos.")
    parser.add_argument("--data-dir", default="_data", help="folder for videos.json and status.json")
    parser.add_argument("--channels", default="channels.yaml", help="channel list (YAML)")
    parser.add_argument("--no-summarize", action="store_true", help="fetch and store only")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None, session=None) -> int:
    args = parse_args(argv)
    try:
        return run(Path(args.data_dir), Path(args.channels), args.no_summarize, session)
    except (ConfigError, store.StoreError) as error:
        log.error("%s", error)
        return 1
    except Exception:
        log.exception("Run failed with an unexpected error")
        return 1


def run(data_dir: Path, channels_path: Path, no_summarize: bool, session=None) -> int:
    settings = load_settings()
    channels = load_channels(channels_path)
    stored = store.load_videos(data_dir)
    stored_channels = store.load_channel_info(data_dir)  # names and pictures, kept when the API is not used
    previous_status = store.load_status(data_dir)  # carries today's LLM request count over
    log.info("Loaded %d channels and %d stored videos", len(channels), len(stored))

    session = session or make_session()  # shared by the fetch and the view count refresh
    report = fetch_all(channels, settings, session=session)
    now = utc_now()
    fetched = [video for result in report.results for video in result.videos]
    merged = store.merge(
        stored,
        fetched,
        now=now,
        lookback_days=settings.lookback_days,
        backfill_per_channel=settings.backfill_per_channel,
    )
    new_per_channel = _count_by_channel(merged.added)
    for result in report.results:
        if result.state == "ok":
            log.info(
                "%-24s ok    via %-3s  %2d listed, %d new",
                result.name, result.source, len(result.videos), new_per_channel.get(result.channel.id, 0),
            )
        else:
            log.warning("%-24s ERROR %s", result.name, result.message)

    # Summaries: updates the pending videos in place and returns the `llm` block for status.json.
    llm_status = summarize_step(merged.videos, settings, previous_status, data_dir, no_summarize, now)
    refresh_view_counts(merged.videos, fetched, settings, session, report.api_problem)
    channel_info, pictures_failed = refresh_channel_pictures(
        stored_channels, channels, merged.videos, settings, session, report.api_problem
    )

    saved = store.save_videos(
        data_dir, merged.videos, now=utc_now(), max_kept=settings.max_videos_kept, channels=channel_info
    )
    status = build_status(
        report, settings, saved, new_per_channel, llm_status, utc_now(), pictures_failed=pictures_failed
    )
    store.write_json_atomic(data_dir / store.STATUS_FILE, status)

    ok_channels = sum(1 for result in report.results if result.state == "ok")
    log.info(
        "Done: %d/%d channels ok, %d new videos, %d durations filled in, %d thumbnails upgraded, "
        "%d videos stored, youtube=%s",
        ok_channels, len(report.results), len(merged.added), merged.enriched, merged.thumbnails_upgraded,
        len(saved), status["youtube"]["state"],
    )
    return 0


def summarize_step(
    videos: list[Video],
    settings: Settings,
    previous_status: dict,
    data_dir: Path,
    no_summarize: bool,
    now: datetime,
) -> dict:
    """Summarize pending videos, refresh daily.json, and return the `llm` block for status.json.

    With --no-summarize pending videos are left exactly as they are, but today's request
    count is still carried over, so the next run does not think the day is unused.
    """
    if no_summarize:
        log.info("Summaries skipped (--no-summarize)")
        return skipped_llm_status(settings, previous_status, videos, now)
    report = summarize_pending(videos, settings, previous_status, now)
    if report.out_of_time:
        # The run's time for summaries is used: the daily digest waits for the next run.
        log.info("Daily digest skipped: the summarize step used its time budget")
    else:
        update_daily(
            data_dir, videos, settings, report.budget, report.summarized_ids, now,
            skip_models=report.skipped_models,
        )
    return report.status_block()  # after the daily call, so its request is counted too


def refresh_view_counts(
    videos: list[Video], fetched: list[Video], settings: Settings, session, api_problem: str | None
) -> None:
    """Update the numbers of every video the store keeps, on every run (--no-summarize too).

    It runs after the summaries so the numbers are as fresh as possible when the file is written.
    Videos the API listed in this run already got their numbers in the same call, for free, and
    videos about to be cut by MAX_VIDEOS_KEPT are not worth a quota unit.
    """
    read_in_fetch = {video.id for video in fetched if video.source == "api" and video.stats is not None}
    kept = store.sort_and_trim(videos, settings.max_videos_kept)
    to_read = [video.id for video in kept if video.id not in read_in_fetch]
    store.apply_stats(kept, refresh_stats(to_read, settings, session, api_problem))


def refresh_channel_pictures(
    stored: dict[str, ChannelInfo],
    channels: list[Channel],
    videos: list[Video],
    settings: Settings,
    session,
    api_problem: str | None,
) -> tuple[dict[str, ChannelInfo], bool]:
    """The channel names and pictures to write, and whether reading them failed in this run.

    Runs on every run (--no-summarize too), like the view counts. Without a key or after a failed
    call the stored entries stay. A channel removed from channels.yaml keeps its entry while one
    of its videos is still kept, so its cards keep their picture until they leave the page.
    """
    fresh, failed = refresh_channel_info(channels, settings, session, api_problem)
    kept = store.sort_and_trim(videos, settings.max_videos_kept)  # the videos save_videos will write
    keep_ids = {channel.id for channel in channels} | {video.channel_id for video in kept}
    return store.update_channel_info(stored, fresh, keep_ids), failed


def skipped_llm_status(settings: Settings, previous_status: dict, videos: list[Video], now: datetime) -> dict:
    """The `llm` block for a run that asked no model.

    Such a run learns nothing new about the AI service, so the last run's verdict (for example
    "rate_limited") stays while it is from the same quota day. Without a key it is "no_api_key".
    """
    budget = DailyBudget.for_today(previous_status, videos, settings, now)
    if settings.gemini_api_key is None:
        return {"state": "no_api_key", "message": MESSAGES["no_api_key"], "model": None, **budget.status_fields()}
    state, message, model = "ok", None, None
    llm = previous_status.get("llm") if isinstance(previous_status, dict) else None
    if isinstance(llm, dict) and llm.get("day") == budget.day:
        if isinstance(llm.get("state"), str) and llm["state"] != "no_api_key":
            state, message, model = llm["state"], llm.get("message"), llm.get("model")
    return {"state": state, "message": message, "model": model, **budget.status_fields()}


def build_status(
    report: FetchReport,
    settings: Settings,
    videos: list[Video],
    new_per_channel: dict[str, int],
    llm_status: dict,
    now: datetime,
    *,
    pictures_failed: bool = False,
) -> dict:
    """The status.json document the page uses to explain how fresh and complete the data is."""
    youtube = _youtube_status(report, settings)
    return {
        "schema_version": store.SCHEMA_VERSION,
        "last_run_at": format_time(now),
        "last_run_url": _run_url(),
        "schedule": SCHEDULE,
        "counts": {
            "videos": len(videos),
            "ok": sum(1 for video in videos if video.summary_status == "ok"),
            "pending": sum(1 for video in videos if video.summary_status == "pending"),
            "failed": sum(1 for video in videos if video.summary_status == "failed"),
        },
        "youtube": youtube,
        "llm": llm_status,
        "channels": [
            {
                "id": result.channel.id,
                "name": result.name,
                "state": result.state,
                "source": result.source,
                "message": result.message,
                "last_checked_at": result.last_checked_at,
                "new_videos": new_per_channel.get(result.channel.id, 0),
            }
            for result in report.results
        ],
        "notices": _notices(report, youtube, llm_status, settings.gemini_models, pictures_failed=pictures_failed),
    }


def _youtube_status(report: FetchReport, settings: Settings) -> dict:
    ok = [result for result in report.results if result.state == "ok"]
    failed = len(report.results) - len(ok)
    sources = {result.source for result in ok}
    if sources == {"api", "rss"}:
        source = "mixed"
    elif sources:
        source = sources.pop()
    else:
        source = "api" if settings.youtube_api_key else "rss"

    if not ok:
        return {"state": "error", "source": source, "message": "No channel could be checked in this run."}
    if report.api_problem == "quota":
        message = "The YouTube API quota is used up, so the public channel feeds are in use."
    elif report.api_problem == "invalid_key":
        message = "The YouTube API key was rejected, so the public channel feeds are in use."
    elif failed:
        message = f"{failed} of {len(report.results)} channels could not be checked in this run."
    else:
        return {"state": "ok", "source": source, "message": None}
    return {"state": "degraded", "source": source, "message": message}


def _notices(
    report: FetchReport, youtube: dict, llm_status: dict, ladder: tuple[str, ...] = (), *, pictures_failed: bool = False
) -> list[dict]:
    """Short, plain-English notes for the visitor, one per degraded condition."""
    notices = []
    if youtube["state"] == "error":
        notices.append({"level": "error", "text": "No channel could be checked in this run. The videos shown are from earlier runs."})
    if report.api_problem == "quota":
        notices.append({"level": "warning", "text": "The YouTube API quota ran out, so this run used the public channel feeds. Video lengths may be missing until it resets."})
    if report.api_problem == "invalid_key":
        notices.append({"level": "warning", "text": "The YouTube API key was rejected, so this run used the public channel feeds."})
    if youtube["state"] != "error":
        for result in report.results:
            if result.state == "error":
                notices.append({"level": "warning", "text": f"{result.name}: {result.message}"})
    if pictures_failed:
        # "info": the videos are complete, only the small channel pictures may be out of date.
        notices.append({"level": "info", "text": PICTURES_NOT_REFRESHED})
    if llm_status.get("state") not in (None, "ok") and llm_status.get("message"):
        notices.append({"level": "warning", "text": llm_status["message"]})
    models_off = llm_status.get("models_off") or {}
    if llm_status.get("state") != "daily_quota" and models_off:
        # Some models of the ladder are switched off for today; the others still write summaries.
        # Named in ladder order (best first); a model no longer in GEMINI_MODELS comes last.
        names = sorted(models_off, key=lambda model: ladder.index(model) if model in ladder else len(ladder))
        used_up = [model for model in names if models_off[model] == "daily_quota"]
        unusable = [model for model in names if models_off[model] == "model_unavailable"]
        # "The next model in line" is only true while a model of the ladder is still on.
        if used_up and any(model not in models_off for model in ladder):
            their = "its" if len(used_up) == 1 else "their"
            verb = "has" if len(used_up) == 1 else "have"
            notices.append({"level": "info", "text": (
                f"{_join(used_up)} {verb} used up {their} free quota for today, so the next model in line "
                "writes the summaries. The quota resets at midnight US Pacific time."
            )})
        if unusable:
            # For visitors, so no instruction for the operator here: that hint is in the run log.
            it_is = "it is" if len(unusable) == 1 else "they are"
            notices.append({"level": "warning", "text": (
                f"{_join(unusable)} cannot be used with our API key, so {it_is} skipped."
            )})
    return notices


def _join(names: list[str]) -> str:
    """'a', 'a and b', 'a, b and c'."""
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _run_url() -> str | None:
    """Link to the GitHub Actions run, when we are inside one."""
    server = os.environ.get("GITHUB_SERVER_URL")
    repository = os.environ.get("GITHUB_REPOSITORY")
    run_id = os.environ.get("GITHUB_RUN_ID")
    if server and repository and run_id:
        return f"{server}/{repository}/actions/runs/{run_id}"
    return None


def _count_by_channel(videos: list[Video]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for video in videos:
        counts[video.channel_id] = counts.get(video.channel_id, 0) + 1
    return counts


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    load_env_file()  # a local .env, if there is one; on GitHub the settings come from the workflow
    sys.exit(main())
