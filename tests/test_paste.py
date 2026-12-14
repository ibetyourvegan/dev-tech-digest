"""Exercise the CLI through its result file. The two outside services are fakes."""

import json
import logging
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests
import yaml

from conftest import FakeResponse, FakeSession, fixture_json
from digest import paste
from digest.config import load_paste_settings
from digest.models import Video, video_url
from digest.summarize import gemini, prompt, step
from digest.timeutil import normalize_time
from digest.youtube.api import API_BASE
from test_config import RecordingEnv
from test_summarize_step import Fake, LONG_DESCRIPTION, answer, busy, error, gone

LONG = "AAAAAAAAAA1"
SHORT = "AAAAAAAAAA2"
VIDEOS = f"{API_BASE}/videos"
OEMBED = "https://www.youtube.com/oembed"
MODELS = ["gemini-3.5-flash-lite", "gemini-3.6-flash", "gemini-3.8-flash"]
REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def setup(clean_env, tmp_path):
    clean_env.chdir(tmp_path)
    clean_env.setenv("GEMINI_API_KEY", "test-key")
    clean_env.setenv("YOUTUBE_API_KEY", "fake-youtube")
    for name in ("PASTE_MODELS", "PASTE_TIMEOUT_SECONDS", "PASTE_MAX_VIDEO_MINUTES"):
        clean_env.delenv(name, raising=False)
    clean_env.setattr(step, "sleep", lambda seconds: None)


def youtube(body=None):
    if body is None:
        body = fixture_json("api_videos.json")
    return FakeSession().add(VIDEOS, None, None, FakeResponse(200, body))


def run(video_id, session, fake):
    out = Path("result.json")
    code = paste.main(["--video-id", video_id, "--out", str(out)], session=session, client_factory=fake)
    assert code == 0
    assert out.stat().st_size <= 32 * 1024
    result = json.loads(out.read_text(encoding="utf-8"))
    assert result["schema_version"] == 1
    assert normalize_time(result["finished_at"]) == result["finished_at"]
    assert type(result["seconds_used"]) is int
    if result["state"] == "done":
        assert set(result) == {"schema_version", "state", "video", "seconds_used", "finished_at"}
        video = result["video"]
        assert video["id"] == video_id
        assert video["summary_status"] == "ok" and video["summary"]["tldr"]
        assert Video.from_dict(video).to_dict() == video
    else:
        assert result["state"] == "failed"
        assert set(result) == {"schema_version", "state", "reason", "message", "seconds_used", "finished_at"}
        assert result["message"].strip()
    return result


@pytest.mark.parametrize("value", ["", "../x", '"; rm -rf /"', SHORT + "x", SHORT + "\n", "á" * 11, "a/bcdefghij"])
def test_bad_id_exits_two_before_any_work(value, capsys):
    session = youtube()
    with pytest.raises(SystemExit) as exc:
        paste.main(["--video-id", value, "--out", "result.json"], session=session, client_factory=Fake())
    assert exc.value.code == 2
    assert not session.calls and not Path("result.json").exists()
    if value:
        assert value not in capsys.readouterr().err


def test_id_beginning_with_dash_is_data():
    item = fixture_json("api_videos.json")["items"][1]
    item["id"] = "-a_B2345678"
    fake = Fake(answer())
    result = run(item["id"], youtube({"items": [item]}), fake)
    assert result["state"] == "done"
    assert fake.calls[0]["url"] == video_url(item["id"])


@pytest.mark.parametrize("filename", ["videos.json", "daily.json", "status.json"])
def test_cannot_overwrite_hourly_files(filename):
    session = youtube()
    with pytest.raises(SystemExit) as exc:
        paste.main(["--video-id", SHORT, "--out", filename], session=session, client_factory=Fake())
    assert exc.value.code == 2
    assert not session.calls and not Path(filename).exists()


def test_one_lookup_short_video_and_no_hourly_budget(monkeypatch):
    for name in ("MAX_SUMMARIES_PER_RUN", "MAX_LLM_REQUESTS_PER_DAY", "MAX_VIDEO_HOURS_PER_DAY"):
        monkeypatch.setenv(name, "0")
    monkeypatch.setenv("GEMINI_MODELS", "hourly-only")
    session = youtube()
    fake = Fake(answer(tools=[" AI ", "CLI", "cli"]))
    result = run(SHORT, session, fake)
    assert list(Path.cwd().iterdir()) == [Path.cwd() / "result.json"]
    assert session.calls == [(VIDEOS, {
        "id": SHORT, "key": "fake-youtube", "part": "snippet,contentDetails,statistics,liveStreamingDetails",
    })]
    video = result["video"]
    assert video["channel_id"] == "UCsBjURrPoezykLs9EqgamOA" and video["channel_name"] == "Fireship"
    assert video["stats"]["views"] == 444 and video["stats"]["likes"] is None
    assert result["seconds_used"] == video["duration_seconds"] == 45
    assert video["summary"]["tools"] == ["CLI"]
    assert video["summary"]["key_points"][1]["t"] is None  # beyond the end
    assert video["summary"]["coverage"] is None and video["summary_mode"] == "video"
    assert fake.calls == [{"model": MODELS[0], "mode": "video", "url": video_url(SHORT), "fps": 1.0, "end": None}]


def test_long_video_ladder_cut_and_coverage():
    fake = Fake(busy(), error(gemini.DAILY_QUOTA), answer())
    result = run(LONG, youtube(), fake)
    assert fake.models() == MODELS
    assert all(call["end"] == 2400 for call in fake.calls)
    assert result["seconds_used"] == 2400
    assert result["video"]["duration_seconds"] == 3723
    assert result["video"]["summary"]["model"] == MODELS[-1]
    assert result["video"]["summary"]["coverage"] == {"end_seconds": 2400}


def test_damaged_metadata_cannot_bypass_cut_or_supply_links():
    item = fixture_json("api_videos.json")["items"][0]
    item["contentDetails"]["duration"] = "PT0S"
    item["snippet"]["thumbnails"]["maxres"]["url"] = "https://example.com/image.jpg"
    item["snippet"]["channelId"] = "../wrong"
    fake = Fake(answer())
    result = run(LONG, youtube({"items": [item]}), fake)
    assert result["video"]["thumbnail_url"] == f"https://i.ytimg.com/vi/{LONG}/hqdefault.jpg"
    assert result["video"]["channel_id"] == ""
    assert result["video"]["duration_seconds"] is None
    assert result["seconds_used"] == fake.calls[0]["end"] == 2400


@pytest.mark.parametrize("custom", [False, True])
def test_real_client_settings_prompt_and_schema(monkeypatch, custom):
    if custom:
        monkeypatch.setenv("PASTE_MODELS", " first, second ")
        monkeypatch.setenv("PASTE_TIMEOUT_SECONDS", "31")
        monkeypatch.setenv("PASTE_MAX_VIDEO_MINUTES", "4")
    client = Mock()
    client.summarize_video.return_value = (answer(), gemini.Usage())
    factory = Mock(return_value=client)
    monkeypatch.setattr(gemini, "GeminiClient", factory)
    session = youtube()
    result = run(LONG, session, None)
    factory.assert_called_once_with(
        "test-key", "first" if custom else MODELS[0], session=session, timeout=31 if custom else 120,
    )
    video = result["video"]
    cutoff = 240 if custom else 2400
    assert result["seconds_used"] == cutoff
    client.summarize_video.assert_called_once_with(
        video_url(LONG), prompt.build_video_prompt(video["title"], "Fireship", video["description"]),
        prompt.VIDEO_SYSTEM_INSTRUCTION, prompt.SUMMARY_SCHEMA, fps=0.2, end_offset_seconds=cutoff,
    )


def test_all_paste_settings_are_documented_and_reach_the_workflow():
    env = RecordingEnv()
    load_paste_settings(env)
    workflow = yaml.safe_load((REPO / ".github/workflows/paste.yml").read_text(encoding="utf-8"))
    job, = workflow["jobs"].values()
    command = next(item for item in job["steps"] if "python -m digest.paste" in item.get("run", ""))
    passed = {**workflow.get("env", {}), **job.get("env", {}), **command.get("env", {})}
    lines = (REPO / ".env.example").read_text(encoding="utf-8").splitlines()
    assert env.asked <= set(passed)
    assert env.asked <= {line.split("=", 1)[0] for line in lines if "=" in line}


@pytest.mark.parametrize("video_id,reason", [
    ("LIVELIVELI3", "live"), ("UPCOMINGUP4", "live"), ("UNKNOWN0000", "not_found"),
])
def test_missing_or_live_never_sent_to_model(video_id, reason):
    session = youtube()
    result = run(video_id, session, Fake())
    assert result["reason"] == reason and result["seconds_used"] == 0
    assert len(session.calls) == 1


def test_no_gemini_key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", " ")
    session = youtube()
    result = run(SHORT, session, Fake())
    assert result["reason"] == "not_configured" and result["seconds_used"] == 0
    assert not session.calls


def test_bad_configuration_is_a_failure_document(monkeypatch):
    monkeypatch.setenv("PASTE_MAX_VIDEO_MINUTES", "0")
    session = youtube()
    result = run(SHORT, session, Fake())
    assert result["reason"] == "error" and result["seconds_used"] == 0
    assert not session.calls


@pytest.mark.parametrize("failure", [None, FakeResponse(403), requests.Timeout(), FakeResponse(200, "not json")])
def test_oembed_on_missing_key_or_api_failure(monkeypatch, failure):
    session = FakeSession()
    if failure is None:
        monkeypatch.delenv("YOUTUBE_API_KEY")
    else:
        session.add(VIDEOS, "id", SHORT, failure)
    body = {"title": "Short one", "author_name": "Fireship", "html": "untrusted iframe"}
    session.add(OEMBED, "url", video_url(SHORT), FakeResponse(200, body))
    fake = Fake(answer())
    result = run(SHORT, session, fake)
    assert [url for url, _ in session.calls] == ([VIDEOS, OEMBED] if failure else [OEMBED])
    assert "key" not in session.calls[-1][1]
    video = result["video"]
    assert video["title"] == "Short one" and video["channel_name"] == "Fireship"
    assert video["duration_seconds"] is None and video["summary"]["coverage"] is None
    assert result["seconds_used"] == fake.calls[0]["end"] == 2400
    assert "untrusted iframe" not in str(result)


@pytest.mark.parametrize("status,reason", [(400, "not_found"), (404, "not_found"), (500, "error"), (200, "error")])
def test_oembed_bad_or_missing(monkeypatch, status, reason):
    monkeypatch.delenv("YOUTUBE_API_KEY")
    session = FakeSession().add(OEMBED, None, None, FakeResponse(status, "bad body"))
    result = run(SHORT, session, Fake())
    assert result["reason"] == reason and result["seconds_used"] == 0


def test_description_fallback_costs_no_seconds():
    data = fixture_json("api_videos.json")
    data["items"][0]["snippet"]["description"] = LONG_DESCRIPTION
    fake = Fake(gone(), answer())
    result = run(LONG, youtube(data), fake)
    assert [call["mode"] for call in fake.calls] == ["video", "text"]
    assert result["video"]["summary_mode"] == "description"
    assert result["seconds_used"] == 0


@pytest.mark.parametrize("reply,attempts,reason", [
    (gone(), 1, "unavailable"),
    (error(gemini.REJECTED), 3, "unavailable"),
    (busy(), 3, "busy"),
    (error(gemini.SERVER, timed_out=True), 3, "busy"),
    (error(gemini.RATE_LIMITED), 6, "busy"),
    (error(gemini.DAILY_QUOTA), 3, "quota"),
    (error(gemini.CONFIG), 1, "error"),
    (answer(tldr=""), 6, "error"),
])
def test_no_summary_after_a_video_request(reply, attempts, reason):
    fake = Fake(*([reply] * attempts))
    result = run(SHORT, youtube(), fake)
    assert len(fake.calls) == attempts
    assert result["reason"] == reason and result["seconds_used"] == 45


def test_provider_text_never_reaches_a_log_or_error_document(caplog, capsys):
    caplog.set_level(logging.DEBUG)
    data = fixture_json("api_videos.json")
    data["items"][1]["snippet"]["title"] = "private title"
    fake = Fake(answer(topic="private topic"), gemini.GeminiError(gemini.CONFIG, "private response"))
    result = run(SHORT, youtube(data), fake)
    assert result["reason"] == "error"
    output = capsys.readouterr()
    for marker in ("private", "test-key", "fake-youtube"):
        assert marker not in caplog.text + output.err + output.out + str(result)
