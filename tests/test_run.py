import json
from datetime import datetime, timezone

import pytest

from conftest import FakeResponse, FakeSession, fixture_bytes
from digest import run as run_module
from digest.summarize import gemini, step
from digest.summarize.gemini import GeminiError
from digest.youtube.rss import FEED_URL
from test_summarize_step import Fake, answer

GOOD = "UCsBjURrPoezykLs9EqgamOA"
BROKEN = "UCbbbbbbbbbbbbbbbbbbbbbb"
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def frozen_now(monkeypatch):
    """Keep "now" next to the fixture dates so the lookback window always keeps them."""
    monkeypatch.setattr(run_module, "utc_now", lambda: NOW)


def channels_file(tmp_path, ids):
    path = tmp_path / "channels.yaml"
    path.write_text("channels:\n" + "".join(f"  - id: {i}\n    name: Name {i[-4:]}\n" for i in ids), encoding="utf-8")
    return path


def feed_session(broken: bool = False) -> FakeSession:
    session = FakeSession().add(FEED_URL, "playlist_id", "UULF" + GOOD[2:], FakeResponse(200, fixture_bytes("feed_fireship.xml")))
    if broken:
        session.add(FEED_URL, None, None, FakeResponse(500, b""))
    return session


def run_main(tmp_path, ids, session, extra=()):
    data_dir = tmp_path / "data"
    code = run_module.main(["--data-dir", str(data_dir), "--channels", str(channels_file(tmp_path, ids)), *extra], session=session)
    return code, data_dir


def read(data_dir, name):
    return json.loads((data_dir / name).read_text(encoding="utf-8"))


def test_full_run_writes_both_files_with_contract_shape(tmp_path, clean_env):
    code, data_dir = run_main(tmp_path, [GOOD, BROKEN], feed_session(broken=True), ["--no-summarize"])
    assert code == 0

    videos = read(data_dir, "videos.json")
    assert videos["schema_version"] == 1
    assert len(videos["videos"]) == 3
    assert set(videos["videos"][0]) == {
        "id", "url", "title", "channel_id", "channel_name", "published_at", "thumbnail_url", "duration_seconds",
        "description", "source", "first_seen_at", "summary_status", "summary_mode", "status_reason",
        "status_detail", "attempts", "last_attempt_at", "summary",
    }

    status = read(data_dir, "status.json")
    assert set(status) == {"schema_version", "last_run_at", "last_run_url", "schedule", "counts", "youtube", "llm", "channels", "notices"}
    assert status["counts"] == {"videos": 3, "ok": 0, "pending": 3, "failed": 0}
    assert status["youtube"]["state"] == "degraded" and status["youtube"]["source"] == "rss"
    assert status["llm"] == {
        "state": "no_api_key", "message": status["llm"]["message"], "model": None,
        "day": "2026-12-14", "requests_today": 0, "video_seconds_today": 0,
    }
    assert status["last_run_url"] is None
    by_id = {c["id"]: c for c in status["channels"]}
    assert by_id[GOOD]["state"] == "ok" and by_id[GOOD]["new_videos"] == 3 and by_id[GOOD]["name"] == "Fireship"
    assert by_id[BROKEN]["state"] == "error" and by_id[BROKEN]["message"]
    assert set(by_id[GOOD]) == {"id", "name", "state", "source", "message", "last_checked_at", "new_videos"}
    texts = [n["text"] for n in status["notices"]]
    assert any(BROKEN[-4:] in t for t in texts) and any("Gemini" in t for t in texts)
    assert all(n["level"] in ("info", "warning", "error") for n in status["notices"])


def test_second_run_adds_nothing(tmp_path, clean_env):
    run_main(tmp_path, [GOOD], feed_session(), ["--no-summarize"])
    first = read(tmp_path / "data", "videos.json")
    code, data_dir = run_main(tmp_path, [GOOD], feed_session(), ["--no-summarize"])
    assert code == 0
    assert read(data_dir, "videos.json")["videos"] == first["videos"]
    status = read(data_dir, "status.json")
    assert status["channels"][0]["new_videos"] == 0 and status["youtube"]["state"] == "ok"
    assert status["notices"] == [n for n in status["notices"] if "Gemini" in n["text"]]


def test_llm_ok_when_key_set_and_run_url(tmp_path, clean_env):
    clean_env.setenv("GEMINI_API_KEY", "x")
    clean_env.setenv("GITHUB_SERVER_URL", "https://github.com")
    clean_env.setenv("GITHUB_REPOSITORY", "owner/repo")
    clean_env.setenv("GITHUB_RUN_ID", "42")
    code, data_dir = run_main(tmp_path, [GOOD], feed_session(), ["--no-summarize"])
    status = read(data_dir, "status.json")
    assert code == 0
    assert status["llm"]["state"] == "ok" and status["llm"]["model"] is None
    assert status["last_run_url"] == "https://github.com/owner/repo/actions/runs/42"


def test_all_channels_failing_is_error_but_exit_zero(tmp_path, clean_env):
    session = FakeSession().add(FEED_URL, None, None, FakeResponse(500, b""))
    code, data_dir = run_main(tmp_path, [BROKEN], session, ["--no-summarize"])
    status = read(data_dir, "status.json")
    assert code == 0
    assert status["youtube"]["state"] == "error"
    assert status["notices"][0]["level"] == "error"


def test_corrupt_store_fails_and_is_not_overwritten(tmp_path, clean_env):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "videos.json").write_text("{broken", encoding="utf-8")
    code, _ = run_main(tmp_path, [GOOD], FakeSession(), ["--no-summarize"])
    assert code == 1
    assert (data_dir / "videos.json").read_text(encoding="utf-8") == "{broken"
    assert not (data_dir / "status.json").exists()


def test_bad_config_exits_one(tmp_path, clean_env):
    code, _ = run_main(tmp_path, ["not-a-channel-id"], FakeSession(), ["--no-summarize"])
    assert code == 1


def test_without_key_videos_wait_with_no_api_key(tmp_path, clean_env):
    code, data_dir = run_main(tmp_path, [GOOD], feed_session())  # no --no-summarize
    assert code == 0
    status = read(data_dir, "status.json")
    assert status["llm"]["state"] == "no_api_key" and status["llm"]["requests_today"] == 0
    assert status["counts"]["pending"] == 3
    for video in read(data_dir, "videos.json")["videos"]:
        assert video["summary_status"] == "pending" and video["status_reason"] == "no_api_key"


def test_summaries_written_and_budget_carried_to_the_next_run(tmp_path, clean_env, monkeypatch):
    clean_env.setenv("GEMINI_API_KEY", "test-key")
    clean_env.setenv("GEMINI_MODELS", "model-a")
    clean_env.setenv("MAX_SUMMARIES_PER_RUN", "2")
    fake = Fake(*[answer()] * 3)
    monkeypatch.setattr(step, "make_client", fake)

    code, data_dir = run_main(tmp_path, [GOOD], feed_session())
    assert code == 0
    status = read(data_dir, "status.json")
    assert status["counts"] == {"videos": 3, "ok": 2, "pending": 1, "failed": 0}
    assert status["llm"] == {
        "state": "ok", "message": None, "model": "model-a",
        "day": "2026-12-14", "requests_today": 2, "video_seconds_today": 2400,
    }
    stored = read(data_dir, "videos.json")["videos"]
    assert stored[0]["summary"]["model"] == "model-a" and stored[0]["summary"]["key_points"][0]["t"] == 10

    code, data_dir = run_main(tmp_path, [GOOD], feed_session())
    status = read(data_dir, "status.json")
    assert status["counts"]["ok"] == 3
    assert (status["llm"]["requests_today"], status["llm"]["video_seconds_today"]) == (3, 3600)

    code, data_dir = run_main(tmp_path, [GOOD], feed_session(), ["--no-summarize"])
    assert read(data_dir, "status.json")["llm"]["requests_today"] == 3  # not reset by a skipped step
    assert len(fake.calls) == 3


def test_llm_trouble_is_a_notice_not_a_failed_run(tmp_path, clean_env, monkeypatch):
    clean_env.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(step, "make_client", Fake(GeminiError(gemini.CONFIG, "bad key")))
    code, data_dir = run_main(tmp_path, [GOOD], feed_session())
    status = read(data_dir, "status.json")
    assert code == 0 and status["llm"]["state"] == "error"
    assert any("configuration" in notice["text"] for notice in status["notices"])
