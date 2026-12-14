import os
from pathlib import Path

import pytest
import yaml

from digest.config import DEFAULT_GEMINI_MODELS, ConfigError, Settings, load_channels, load_env_file, load_settings

REPO = Path(__file__).parent.parent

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


def test_load_env_file(tmp_path, monkeypatch):
    names = (
        "DT_PLAIN", "DT_SPACED", "DT_DOUBLE", "DT_SINGLE", "DT_EMPTY", "DT_QUOTED_EMPTY", "DT_SET", "DT_HASH",
        "DT_EXPORTED", "DT_COMMENTED", "DT_QUOTED_HASH", "DT_BLANK_IN_SHELL",
    )
    for name in names:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DT_SET", "from the shell")
    monkeypatch.setenv("DT_BLANK_IN_SHELL", "")
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# a comment\n"
        "\n"
        "DT_PLAIN=plain\n"
        "  DT_SPACED  =  spaced value  \n"
        'DT_DOUBLE="double quoted"\n'
        "DT_SINGLE='single quoted'\n"
        "DT_EMPTY=\n"
        'DT_QUOTED_EMPTY=""\n'
        "DT_SET=from the file\n"
        "DT_HASH=a#b\n"
        "export DT_EXPORTED=exported\n"
        "DT_COMMENTED=model-a,model-b # the two models\n"
        'DT_QUOTED_HASH="a # b" # a comment after the quotes\n'
        "DT_BLANK_IN_SHELL=from the file\n"
        "a line without an equals sign\n",
        encoding="utf-8",
    )
    load_env_file(env_file)
    assert os.environ["DT_PLAIN"] == "plain"
    assert os.environ["DT_SPACED"] == "spaced value"
    assert os.environ["DT_DOUBLE"] == "double quoted"
    assert os.environ["DT_SINGLE"] == "single quoted"
    assert "DT_EMPTY" not in os.environ and "DT_QUOTED_EMPTY" not in os.environ
    assert os.environ["DT_SET"] == "from the shell"  # a variable already set wins
    assert os.environ["DT_HASH"] == "a#b"
    assert os.environ["DT_EXPORTED"] == "exported"
    assert os.environ["DT_COMMENTED"] == "model-a,model-b"  # the comment is not part of the value
    assert os.environ["DT_QUOTED_HASH"] == "a # b"
    assert os.environ["DT_BLANK_IN_SHELL"] == "from the file"  # an empty variable counts as unset
    for name in names:
        monkeypatch.delenv(name, raising=False)  # load_env_file wrote to the real environment


def test_load_env_file_without_a_file_is_fine(tmp_path):
    load_env_file(tmp_path / "missing.env")


class RecordingEnv(dict):
    """An empty environment that remembers every name load_settings asks for."""

    def __init__(self):
        super().__init__()
        self.asked: set[str] = set()

    def get(self, name, default=None):
        self.asked.add(name)
        return super().get(name, default)


def test_workflow_passes_every_setting_to_the_run():
    """The workflow and load_settings must not drift apart: every setting reaches the run."""
    env = RecordingEnv()
    load_settings(env)
    workflow = yaml.safe_load((REPO / ".github" / "workflows" / "digest.yml").read_text(encoding="utf-8"))
    steps = workflow["jobs"]["digest"]["steps"]
    fetch = next(step for step in steps if step.get("name") == "Fetch and summarize")
    assert env.asked and env.asked <= set(fetch["env"])


def test_env_example_lists_every_setting():
    """.env.example and load_settings must not drift apart: every setting the code reads is documented."""
    env = RecordingEnv()
    load_settings(env)
    lines = (REPO / ".env.example").read_text(encoding="utf-8").splitlines()
    listed = {line.split("=", 1)[0].strip() for line in lines if "=" in line and not line.lstrip().startswith("#")}
    assert env.asked and env.asked <= listed, sorted(env.asked - listed)
