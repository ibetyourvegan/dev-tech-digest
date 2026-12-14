"""Settings from environment variables and the channel list from channels.yaml.

Everything an operator may want to change lives here, so no code change is needed to
add a channel or tune the limits.
"""

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

import yaml

from digest.models import Channel

CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")

# Best first. Each model has its own free daily quota, so this list is also our daily capacity.
# When a busy hour makes a lower model write a summary, a better model rewrites it later.
DEFAULT_GEMINI_MODELS = ("gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite")

# A visitor is waiting for one answer. Ask the fast model first.
DEFAULT_PASTE_MODELS = ("gemini-3.5-flash-lite", "gemini-3.6-flash", "gemini-3.8-flash")


class ConfigError(Exception):
    """Bad settings or a bad channels.yaml. The run stops, because this is our own fault."""


@dataclass
class Settings:
    # repr=False keeps the keys out of logs and tracebacks.
    gemini_api_key: str | None = field(default=None, repr=False)
    youtube_api_key: str | None = field(default=None, repr=False)
    lookback_days: int = 7
    backfill_per_channel: int = 3
    max_videos_kept: int = 300
    http_timeout_seconds: int = 20
    # Summaries (Gemini free tier). The API tells us when a model's day is used up, and the step
    # then moves on to the next model. So these limits are a safety net against our own
    # mistakes (a loop, a bug), not the main control.
    gemini_models: tuple[str, ...] = DEFAULT_GEMINI_MODELS
    max_summaries_per_run: int = 6
    max_llm_requests_per_day: int = 240  # one video can cost one request per model
    # Gemini's free tier takes 8 hours of YouTube video a day: 6 for the hourly run, 105 minutes
    # for pasted videos, 15 minutes of margin.
    max_video_hours_per_day: int = 6
    max_video_minutes: int = 60  # longer videos: only the first part is sent
    max_attempts: int = 6  # failed attempts before a video is marked failed
    # The step starts no new video after this. It keeps the job well inside its 45 minute limit,
    # but it is not a guarantee: a request already sent can still take up to its own timeout.
    max_summarize_minutes: int = 12


@dataclass
class PasteSettings(Settings):
    gemini_models: tuple[str, ...] = DEFAULT_PASTE_MODELS
    max_video_minutes: int = 40
    model_timeout_seconds: int = 120


def _read_int(env: Mapping[str, str], name: str, default: int, minimum: int) -> int:
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a whole number, got {raw!r}") from None
    if value < minimum:
        raise ConfigError(f"{name} must be at least {minimum}, got {value}")
    return value


def _read_secret(env: Mapping[str, str], name: str) -> str | None:
    """An empty variable counts as unset (GitHub passes missing secrets as empty strings)."""
    value = (env.get(name) or "").strip()
    return value or None


def _read_list(env: Mapping[str, str], name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    """A comma separated list, for example GEMINI_MODELS=model-a,model-b."""
    items = tuple(item.strip() for item in (env.get(name) or "").split(",") if item.strip())
    return items or default


def load_env_file(path: str | Path = ".env") -> None:
    """Put the KEY=VALUE lines of a local .env file into the environment, for local runs.

    Only `python -m digest.run` calls this, so tests and GitHub Actions are not affected.
    Blank lines, # comments and lines without "=" are ignored, and a leading "export " is
    dropped. A value in quotes is the text between the quotes; without quotes, a comment after
    the value (" # ...") is not part of it. An empty value is skipped. A variable that already
    has a value in the environment wins. A missing file is fine. Kept this small on purpose: no
    extra dependency.
    """
    path = Path(path)
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip().removeprefix("export ")
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        name, value = name.strip(), value.strip()
        closing_quote = value.find(value[0], 1) if value[:1] in ("'", '"') else -1
        if closing_quote > 0:
            value = value[1:closing_quote]
        else:
            value = value.split(" #", 1)[0].strip()
        if name and value and not os.environ.get(name):
            os.environ[name] = value


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    env = os.environ if env is None else env
    return Settings(
        gemini_api_key=_read_secret(env, "GEMINI_API_KEY"),
        youtube_api_key=_read_secret(env, "YOUTUBE_API_KEY"),
        lookback_days=_read_int(env, "LOOKBACK_DAYS", 7, 1),
        backfill_per_channel=_read_int(env, "BACKFILL_PER_CHANNEL", 3, 0),
        max_videos_kept=_read_int(env, "MAX_VIDEOS_KEPT", 300, 1),
        http_timeout_seconds=_read_int(env, "HTTP_TIMEOUT_SECONDS", 20, 1),
        gemini_models=_read_list(env, "GEMINI_MODELS", DEFAULT_GEMINI_MODELS),
        max_summaries_per_run=_read_int(env, "MAX_SUMMARIES_PER_RUN", 6, 0),
        max_llm_requests_per_day=_read_int(env, "MAX_LLM_REQUESTS_PER_DAY", 240, 0),
        max_video_hours_per_day=_read_int(env, "MAX_VIDEO_HOURS_PER_DAY", 6, 0),
        max_video_minutes=_read_int(env, "MAX_VIDEO_MINUTES", 60, 1),
        max_attempts=_read_int(env, "MAX_ATTEMPTS", 6, 1),
        max_summarize_minutes=_read_int(env, "MAX_SUMMARIZE_MINUTES", 12, 1),
    )


def load_paste_settings(env: Mapping[str, str] | None = None) -> PasteSettings:
    """Keep the two jobs independent, even when one has a broken setting."""
    env = os.environ if env is None else env
    return PasteSettings(
        gemini_api_key=_read_secret(env, "GEMINI_API_KEY"),
        youtube_api_key=_read_secret(env, "YOUTUBE_API_KEY"),
        http_timeout_seconds=_read_int(env, "HTTP_TIMEOUT_SECONDS", 20, 1),
        gemini_models=_read_list(env, "PASTE_MODELS", DEFAULT_PASTE_MODELS),
        max_video_minutes=_read_int(env, "PASTE_MAX_VIDEO_MINUTES", PasteSettings.max_video_minutes, 1),
        model_timeout_seconds=_read_int(env, "PASTE_TIMEOUT_SECONDS", PasteSettings.model_timeout_seconds, 1),
    )


def load_channels(path: str | Path) -> list[Channel]:
    """Read and check channels.yaml. Any problem raises ConfigError with a message that says where."""
    path = Path(path)
    if not path.is_file():
        raise ConfigError(f"channel list not found: {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        raise ConfigError(f"{path} is not valid YAML: {error}") from None

    entries = data.get("channels") if isinstance(data, dict) else None
    if not isinstance(entries, list) or not entries:
        raise ConfigError(f"{path} must have a non-empty 'channels:' list")

    channels: list[Channel] = []
    seen: set[str] = set()
    for number, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            raise ConfigError(f"{path}: channel #{number} must have 'id' and 'name'")
        channel_id = str(entry.get("id") or "").strip()
        name = str(entry.get("name") or "").strip()
        if not CHANNEL_ID_RE.match(channel_id):
            raise ConfigError(
                f"{path}: channel #{number} has an invalid id {channel_id!r} "
                "(expected 'UC' followed by 22 letters, digits, '-' or '_')"
            )
        if not name:
            raise ConfigError(f"{path}: channel #{number} ({channel_id}) has no name")
        if channel_id in seen:
            raise ConfigError(f"{path}: channel id {channel_id} is listed twice")
        seen.add(channel_id)
        channels.append(Channel(id=channel_id, name=name))
    return channels
