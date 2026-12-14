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


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    env = os.environ if env is None else env
    return Settings(
        gemini_api_key=_read_secret(env, "GEMINI_API_KEY"),
        youtube_api_key=_read_secret(env, "YOUTUBE_API_KEY"),
        lookback_days=_read_int(env, "LOOKBACK_DAYS", 7, 1),
        backfill_per_channel=_read_int(env, "BACKFILL_PER_CHANNEL", 3, 0),
        max_videos_kept=_read_int(env, "MAX_VIDEOS_KEPT", 300, 1),
        http_timeout_seconds=_read_int(env, "HTTP_TIMEOUT_SECONDS", 20, 1),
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
