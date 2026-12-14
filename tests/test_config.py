from pathlib import Path

import pytest

from digest.config import DEFAULT_GEMINI_MODELS, ConfigError, Settings, load_channels, load_settings

GOOD_ID = "UCsBjURrPoezykLs9EqgamOA"
OTHER_ID = "UC0m81bQuthaQZmFbXEY9QSw"


def write(tmp_path, text):
    path = tmp_path / "channels.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_loads_channels(tmp_path):
    path = write(tmp_path, f"channels:\n  - id: {GOOD_ID}\n    name: Fireship\n  - id: {OTHER_ID}\n    name: AICodeKing\n")
    channels = load_channels(path)
    assert [(c.id, c.name) for c in channels] == [(GOOD_ID, "Fireship"), (OTHER_ID, "AICodeKing")]


def test_repo_channel_list_is_valid():
    channels = load_channels(Path(__file__).parent.parent / "channels.yaml")
    assert len(channels) >= 5


def test_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_channels(tmp_path / "nope.yaml")


@pytest.mark.parametrize("text", ["channels: []\n", "channels:\n", "", "something_else: 1\n"])
def test_empty_list(tmp_path, text):
    with pytest.raises(ConfigError, match="non-empty"):
        load_channels(write(tmp_path, text))


@pytest.mark.parametrize("bad_id", ["@Fireship", "UCshort", "XXsBjURrPoezykLs9EqgamOA", GOOD_ID + "x"])
def test_bad_id(tmp_path, bad_id):
    with pytest.raises(ConfigError, match="invalid id"):
        load_channels(write(tmp_path, f"channels:\n  - id: '{bad_id}'\n    name: X\n"))


def test_duplicate_id(tmp_path):
    text = f"channels:\n  - id: {GOOD_ID}\n    name: A\n  - id: {GOOD_ID}\n    name: B\n"
    with pytest.raises(ConfigError, match="twice"):
        load_channels(write(tmp_path, text))


def test_missing_name(tmp_path):
    with pytest.raises(ConfigError, match="no name"):
        load_channels(write(tmp_path, f"channels:\n  - id: {GOOD_ID}\n"))


def test_invalid_yaml(tmp_path):
    with pytest.raises(ConfigError, match="not valid YAML"):
        load_channels(write(tmp_path, "channels: [\n"))


def test_settings_defaults_and_empty_keys():
    settings = load_settings({"GEMINI_API_KEY": "", "YOUTUBE_API_KEY": "  "})
    assert settings.gemini_api_key is None and settings.youtube_api_key is None
    assert (settings.lookback_days, settings.backfill_per_channel, settings.max_videos_kept, settings.http_timeout_seconds) == (7, 3, 300, 20)


def test_default_model_ladder_and_request_ceiling():
    """Best model first, the light stand-in last; one video can cost one request per model."""
    assert DEFAULT_GEMINI_MODELS == ("gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite")
    settings = load_settings({})
    assert settings.gemini_models == DEFAULT_GEMINI_MODELS and Settings().gemini_models == DEFAULT_GEMINI_MODELS
    assert settings.max_llm_requests_per_day == 240 and Settings().max_llm_requests_per_day == 240


def test_settings_overrides_and_key_not_in_repr():
    settings = load_settings({"YOUTUBE_API_KEY": "secret-value", "LOOKBACK_DAYS": "3"})
    assert settings.youtube_api_key == "secret-value"
    assert settings.lookback_days == 3
    assert "secret-value" not in repr(settings)


@pytest.mark.parametrize("value", ["seven", "0", "-1"])
def test_settings_bad_number(value):
    with pytest.raises(ConfigError, match="LOOKBACK_DAYS"):
        load_settings({"LOOKBACK_DAYS": value})
