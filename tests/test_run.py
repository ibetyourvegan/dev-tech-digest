import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from conftest import FakeResponse, FakeSession, fixture_bytes, fixture_json
from digest import run as run_module
from digest.config import Settings
from digest.summarize import gemini, step
from digest.summarize.gemini import GeminiError
from digest.youtube import fetch as fetch_module
from digest.youtube.api import API_BASE
from digest.youtube.rss import FEED_URL
from test_summarize_step import Fake, answer

GOOD = "UCsBjURrPoezykLs9EqgamOA"
BROKEN = "UCbbbbbbbbbbbbbbbbbbbbbb"
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def frozen_now(monkeypatch):
    """Keep "now" next to the fixture dates so the lookback window always keeps them."""
    monkeypatch.setattr(run_module, "utc_now", lambda: NOW)
    monkeypatch.setattr(fetch_module, "utc_now", lambda: NOW)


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
        "status_detail", "attempts", "last_attempt_at", "summary", "stats",
    }
    assert videos["videos"][0]["stats"] == {"views": 1504318, "likes": 15616, "comments": None, "as_of": "2026-12-14T12:00:00Z"}

    status = read(data_dir, "status.json")
    assert set(status) == {"schema_version", "last_run_at", "last_run_url", "schedule", "counts", "youtube", "llm", "channels", "notices"}
    assert status["counts"] == {"videos": 3, "ok": 0, "pending": 3, "failed": 0}
    assert status["youtube"]["state"] == "degraded" and status["youtube"]["source"] == "rss"
    assert status["llm"] == {
        "state": "no_api_key", "message": status["llm"]["message"], "model": None,
        "day": "2026-12-14", "requests_today": 0, "video_seconds_today": 0, "models_off": {},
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
        "day": "2026-12-14", "requests_today": 2, "video_seconds_today": 2400, "models_off": {},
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


def test_switched_off_models_are_written_carried_over_and_noticed(tmp_path, clean_env, monkeypatch):
    clean_env.setenv("GEMINI_API_KEY", "test-key")
    clean_env.setenv("GEMINI_MODELS", "model-a,model-b")
    clean_env.setenv("MAX_SUMMARIES_PER_RUN", "1")
    fake = Fake(by_model={"model-a": [GeminiError(gemini.DAILY_QUOTA, "per day")], "model-b": [answer()]})
    monkeypatch.setattr(step, "make_client", fake)

    run_main(tmp_path, [GOOD], feed_session())
    status = read(tmp_path / "data", "status.json")
    assert status["llm"]["state"] == "ok" and status["llm"]["models_off"] == {"model-a": "daily_quota"}
    assert {"level": "info", "text": (
        "model-a has used up its free quota for today, so the next model in line writes the summaries. "
        "The quota resets at midnight US Pacific time."
    )} in status["notices"]

    code, data_dir = run_main(tmp_path, [GOOD], feed_session(), ["--no-summarize"])
    assert code == 0 and read(data_dir, "status.json")["llm"]["models_off"] == {"model-a": "daily_quota"}


def notices_for(llm_status, ladder=("model-a", "model-b", "model-c")):
    report = SimpleNamespace(api_problem=None, results=[])
    return run_module._notices(report, {"state": "ok"}, llm_status, ladder)


def test_model_notices_for_one_and_several_models():
    one = notices_for({"state": "ok", "models_off": {"gemini-3.8-flash": "daily_quota", "gemini-4-argon": "model_unavailable"}})
    assert one == [
        {"level": "info", "text": "gemini-3.8-flash has used up its free quota for today, so the next model in line writes the summaries. The quota resets at midnight US Pacific time."},
        {"level": "warning", "text": "gemini-4-argon cannot be used with our API key, so it is skipped."},
    ]
    ladder = ("gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite")
    several = notices_for({"state": "ok", "models_off": {
        "gemini-3.8-flash": "daily_quota", "gemini-4-hydrogen": "daily_quota",
        "a": "model_unavailable", "b": "model_unavailable",
    }}, ladder)
    assert several == [
        {"level": "info", "text": "gemini-4-hydrogen and gemini-3.8-flash have used up their free quota for today, so the next model in line writes the summaries. The quota resets at midnight US Pacific time."},
        {"level": "warning", "text": "a and b cannot be used with our API key, so they are skipped."},
    ]
    three = notices_for(
        {"state": "ok", "models_off": {"model-c": "daily_quota", "model-a": "daily_quota", "model-b": "daily_quota"}},
        ("model-a", "model-b", "model-c", "model-d"),  # model-d is still on: it is the next model in line
    )
    assert three[0]["text"].startswith("model-a, model-b and model-c have used up their free quota")


def test_no_model_notice_when_every_model_is_out_or_none_is():
    out = notices_for({"state": "daily_quota", "message": "Every model is out.", "models_off": {"model-a": "daily_quota"}})
    assert out == [{"level": "warning", "text": "Every model is out."}]
    assert notices_for({"state": "ok", "models_off": {}}) == []
    assert notices_for({"state": "ok"}) == []


def test_no_next_model_notice_when_every_ladder_model_is_off():
    all_off = notices_for({"state": "ok", "models_off": {"model-a": "daily_quota", "model-b": "daily_quota", "model-c": "model_unavailable"}})
    assert not any("next model in line" in n["text"] for n in all_off)
    assert all_off == [{"level": "warning", "text": "model-c cannot be used with our API key, so it is skipped."}]
    one_left = notices_for({"state": "ok", "models_off": {"model-a": "daily_quota", "model-b": "daily_quota"}})
    assert len(one_left) == 1 and "next model in line" in one_left[0]["text"]


def write_previous_status(tmp_path, llm):
    data_dir = tmp_path / "data"
    data_dir.mkdir(exist_ok=True)
    (data_dir / "status.json").write_text(json.dumps({"llm": llm}), encoding="utf-8")


RATE_LIMITED_LLM = {
    "state": "rate_limited", "message": step.MESSAGES["rate_limited"], "model": "model-b",
    "day": "2026-12-14", "requests_today": 7, "video_seconds_today": 0, "models_off": {},
}


def test_push_run_keeps_the_last_verdict_of_the_same_quota_day(tmp_path, clean_env):
    clean_env.setenv("GEMINI_API_KEY", "test-key")
    write_previous_status(tmp_path, RATE_LIMITED_LLM)
    code, data_dir = run_main(tmp_path, [GOOD], feed_session(), ["--no-summarize"])
    llm = read(data_dir, "status.json")["llm"]
    assert code == 0
    assert (llm["state"], llm["message"], llm["model"], llm["requests_today"]) == (
        "rate_limited", step.MESSAGES["rate_limited"], "model-b", 7,
    )


def test_push_run_after_an_earlier_quota_day_is_ok(tmp_path, clean_env):
    clean_env.setenv("GEMINI_API_KEY", "test-key")
    write_previous_status(tmp_path, {**RATE_LIMITED_LLM, "day": "2026-12-13"})
    code, data_dir = run_main(tmp_path, [GOOD], feed_session(), ["--no-summarize"])
    llm = read(data_dir, "status.json")["llm"]
    assert (llm["state"], llm["message"], llm["model"], llm["requests_today"]) == ("ok", None, None, 0)


def test_push_run_with_a_key_after_a_run_without_one_is_ok(tmp_path, clean_env):
    clean_env.setenv("GEMINI_API_KEY", "test-key")
    write_previous_status(tmp_path, {**RATE_LIMITED_LLM, "state": "no_api_key", "message": step.MESSAGES["no_api_key"]})
    code, data_dir = run_main(tmp_path, [GOOD], feed_session(), ["--no-summarize"])
    llm = read(data_dir, "status.json")["llm"]
    assert (llm["state"], llm["message"], llm["model"]) == ("ok", None, None)


def test_daily_digest_is_skipped_when_the_step_ran_out_of_time(tmp_path, monkeypatch):
    budget = SimpleNamespace(status_fields=lambda: {})
    calls = []
    monkeypatch.setattr(run_module, "update_daily", lambda *args, **kwargs: calls.append(kwargs))
    for out_of_time in (True, False):
        report = step.LlmReport(budget=budget, skipped_models=["model-a"], out_of_time=out_of_time)
        monkeypatch.setattr(run_module, "summarize_pending", lambda *args: report)
        run_module.summarize_step([], Settings(gemini_api_key="k"), {}, tmp_path, False, NOW)
    assert calls == [{"skip_models": ["model-a"]}]  # only the run that had time left


EARLIER = {"views": 100, "likes": 10, "comments": 5, "as_of": "2026-12-14T09:00:00Z"}


def seed_store(tmp_path, stats_by_id: dict) -> None:
    """A store from an earlier run: videos the channel no longer lists among its newest uploads."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    records = []
    for number, (video_id, stats) in enumerate(stats_by_id.items()):
        record = {
            "id": video_id, "url": f"https://www.youtube.com/watch?v={video_id}", "title": f"Stored {video_id}",
            "channel_id": GOOD, "channel_name": "Fireship", "published_at": f"2026-12-1{number}T08:00:00Z",
            "thumbnail_url": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg", "duration_seconds": 600,
            "description": "", "source": "api", "first_seen_at": "2026-12-10T09:00:00Z",
            "summary_status": "pending", "summary_mode": None, "status_reason": "not_started",
            "status_detail": "Summary queued for a later run.", "attempts": 0,
            "last_attempt_at": None, "summary": None,
        }
        if stats is not None:
            record["stats"] = stats  # a record without the key is an old one, from before view counts
        records.append(record)
    (data_dir / "videos.json").write_text(json.dumps({"schema_version": 1, "videos": records}), encoding="utf-8")


def api_session(stats_answer) -> FakeSession:
    session = FakeSession()
    session.add(f"{API_BASE}/playlistItems", "playlistId", "UULF" + GOOD[2:], FakeResponse(200, fixture_json("api_playlist_items.json")))
    session.add(f"{API_BASE}/videos", "part", "snippet,contentDetails,statistics", FakeResponse(200, fixture_json("api_videos.json")))
    session.add(f"{API_BASE}/videos", "part", "statistics", stats_answer)
    return session


def stats_by_id(data_dir) -> dict:
    return {video["id"]: video["stats"] for video in read(data_dir, "videos.json")["videos"]}


def test_no_summarize_run_refreshes_every_stored_video(tmp_path, clean_env):
    clean_env.setenv("YOUTUBE_API_KEY", "test-key-not-real")
    seed_store(tmp_path, {"STOREDVID01": EARLIER, "STOREDVID02": None, "STOREDVID04": EARLIER})
    session = api_session(FakeResponse(200, fixture_json("api_video_stats.json")))
    code, data_dir = run_main(tmp_path, [GOOD], session, ["--no-summarize"])
    assert code == 0
    stats = stats_by_id(data_dir)
    assert stats["STOREDVID01"] == {"views": 1528760, "likes": 40211, "comments": 2310, "as_of": "2026-12-14T12:00:00Z"}
    assert stats["STOREDVID02"] == {"views": 9050, "likes": None, "comments": None, "as_of": "2026-12-14T12:00:00Z"}
    assert stats["STOREDVID04"] == EARLIER  # missing from the answer (deleted or private): kept as it was
    assert stats["AAAAAAAAAA1"]["views"] == 24621  # new video: numbers from the details call
    # One refresh call, for the stored videos only: the new ones cost no extra quota.
    refresh_calls = [params for _, params in session.calls if params.get("part") == "statistics"]
    assert [params["id"] for params in refresh_calls] == ["STOREDVID04,STOREDVID02,STOREDVID01"]
    assert read(data_dir, "status.json")["youtube"]["state"] == "ok"


@pytest.mark.parametrize(
    "answer", [FakeResponse(403, fixture_json("api_error_quota.json")), FakeResponse(500, b""), FakeResponse(200, b"<html>")]
)
def test_failed_refresh_keeps_old_numbers_and_does_not_degrade_the_run(tmp_path, clean_env, answer):
    clean_env.setenv("YOUTUBE_API_KEY", "test-key-not-real")
    seed_store(tmp_path, {"STOREDVID01": EARLIER, "STOREDVID02": None})
    code, data_dir = run_main(tmp_path, [GOOD], api_session(answer), ["--no-summarize"])
    assert code == 0
    stats = stats_by_id(data_dir)
    assert (stats["STOREDVID01"], stats["STOREDVID02"]) == (EARLIER, None)
    status = read(data_dir, "status.json")
    assert status["youtube"] == {"state": "ok", "source": "api", "message": None}
    assert not any("count" in notice["text"] for notice in status["notices"])


def test_videos_cut_by_max_kept_are_not_refreshed(tmp_path, clean_env):
    clean_env.setenv("YOUTUBE_API_KEY", "test-key-not-real")
    clean_env.setenv("MAX_VIDEOS_KEPT", "3")
    seed_store(tmp_path, {"STOREDVID01": EARLIER, "STOREDVID02": EARLIER, "STOREDVID04": EARLIER})
    session = api_session(FakeResponse(200, fixture_json("api_video_stats.json")))
    code, data_dir = run_main(tmp_path, [GOOD], session, ["--no-summarize"])
    assert code == 0
    refresh_calls = [params for _, params in session.calls if params.get("part") == "statistics"]
    assert [params["id"] for params in refresh_calls] == ["STOREDVID04"]  # the newest stored one; two new videos fill the rest


def test_feed_run_updates_numbers_of_stored_videos_still_in_the_feed(tmp_path, clean_env):
    run_main(tmp_path, [GOOD], feed_session(), ["--no-summarize"])
    path = tmp_path / "data" / "videos.json"
    document = read(tmp_path / "data", "videos.json")
    document["videos"][0]["stats"] = EARLIER
    path.write_text(json.dumps(document), encoding="utf-8")
    code, data_dir = run_main(tmp_path, [GOOD], feed_session(), ["--no-summarize"])
    assert code == 0
    first = read(data_dir, "videos.json")["videos"][0]["stats"]
    # Views and likes from the feed; the feed has no comment count, so the earlier one stays.
    assert first == {"views": 1504318, "likes": 15616, "comments": 5, "as_of": "2026-12-14T12:00:00Z"}


# Channel names and pictures: the optional "channels" field of videos.json.
CHANNELS_URL = f"{API_BASE}/channels"
STORED_PICTURE = {"name": "Fireship (stored)", "avatar_url": "https://yt3.ggpht.com/stored=s88-c-k-c0x00ffffff-no-rj"}
FRESH_PICTURE = {
    "name": "Fireship",
    "avatar_url": next(
        item["snippet"]["thumbnails"]["default"]["url"]
        for item in fixture_json("api_channels.json")["items"] if item["id"] == GOOD
    ),
}
REMOVED = "UCrrrrrrrrrrrrrrrrrrrrrr"  # in the store, no longer in channels.yaml
REMOVED_PICTURE = {"name": "Removed", "avatar_url": "https://yt3.ggpht.com/removed=s88-c-k-c0x00ffffff-no-rj"}


def seed_channels(tmp_path, channels: dict, removed_video: bool = False) -> None:
    """Add a "channels" field (and optionally an old video of REMOVED) to the seeded store."""
    path = tmp_path / "data" / "videos.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["channels"] = channels
    if removed_video:
        old = dict(document["videos"][0], id="REMOVEDVID1", channel_id=REMOVED, published_at="2026-12-02T08:00:00Z")
        document["videos"].append(old)
    path.write_text(json.dumps(document), encoding="utf-8")


def picture_calls(session) -> list[dict]:
    return [params for url, params in session.calls if url == CHANNELS_URL]


def test_run_without_key_makes_no_picture_call_and_keeps_the_stored_pictures(tmp_path, clean_env):
    seed_store(tmp_path, {"STOREDVID01": EARLIER})
    seed_channels(tmp_path, {GOOD: STORED_PICTURE})
    session = feed_session()
    code, data_dir = run_main(tmp_path, [GOOD], session)  # a full run, RSS only
    assert code == 0
    assert picture_calls(session) == []
    assert read(data_dir, "videos.json")["channels"] == {GOOD: STORED_PICTURE}
    assert run_module.PICTURES_NOT_REFRESHED not in [n["text"] for n in read(data_dir, "status.json")["notices"]]


def test_run_without_key_and_without_pictures_writes_no_channels_field(tmp_path, clean_env):
    code, data_dir = run_main(tmp_path, [GOOD], feed_session(), ["--no-summarize"])
    assert code == 0 and "channels" not in read(data_dir, "videos.json")


def test_push_run_with_key_refreshes_the_pictures_in_one_call(tmp_path, clean_env):
    clean_env.setenv("YOUTUBE_API_KEY", "test-key-not-real")
    seed_store(tmp_path, {"STOREDVID01": EARLIER})
    seed_channels(tmp_path, {GOOD: STORED_PICTURE})
    session = api_session(FakeResponse(200, fixture_json("api_video_stats.json")))
    session.add(CHANNELS_URL, None, None, FakeResponse(200, fixture_json("api_channels.json")))
    code, data_dir = run_main(tmp_path, [GOOD], session, ["--no-summarize"])
    assert code == 0
    assert read(data_dir, "videos.json")["channels"] == {GOOD: FRESH_PICTURE}
    assert [(params["part"], params["id"]) for params in picture_calls(session)] == [("snippet", GOOD)]
    status = read(data_dir, "status.json")
    assert status["youtube"]["state"] == "ok"
    assert run_module.PICTURES_NOT_REFRESHED not in [n["text"] for n in status["notices"]]


@pytest.mark.parametrize(
    "answer", [FakeResponse(403, fixture_json("api_error_quota.json")), FakeResponse(500, b""), FakeResponse(200, b"<html>")]
)
def test_failed_picture_call_keeps_the_stored_pictures_and_says_so(tmp_path, clean_env, answer):
    clean_env.setenv("YOUTUBE_API_KEY", "test-key-not-real")
    seed_store(tmp_path, {"STOREDVID01": EARLIER})
    seed_channels(tmp_path, {GOOD: STORED_PICTURE})
    session = api_session(FakeResponse(200, fixture_json("api_video_stats.json")))
    session.add(CHANNELS_URL, None, None, answer)
    code, data_dir = run_main(tmp_path, [GOOD], session, ["--no-summarize"])
    assert code == 0
    assert read(data_dir, "videos.json")["channels"] == {GOOD: STORED_PICTURE}
    assert stats_by_id(data_dir)["STOREDVID01"]["views"] == 1528760  # the rest of the run went on
    status = read(data_dir, "status.json")
    assert status["youtube"] == {"state": "ok", "source": "api", "message": None}  # no new status state
    assert {"level": "info", "text": run_module.PICTURES_NOT_REFRESHED} in status["notices"]


def test_channel_missing_from_the_answer_keeps_its_stored_picture(tmp_path, clean_env):
    clean_env.setenv("YOUTUBE_API_KEY", "test-key-not-real")
    seed_store(tmp_path, {"STOREDVID01": EARLIER})
    seed_channels(tmp_path, {GOOD: STORED_PICTURE})
    session = api_session(FakeResponse(200, fixture_json("api_video_stats.json")))
    session.add(CHANNELS_URL, None, None, FakeResponse(200, {"items": []}))
    code, data_dir = run_main(tmp_path, [GOOD], session, ["--no-summarize"])
    assert code == 0 and read(data_dir, "videos.json")["channels"] == {GOOD: STORED_PICTURE}


def test_no_picture_call_when_the_fetch_found_the_quota_used_up(tmp_path, clean_env):
    clean_env.setenv("YOUTUBE_API_KEY", "test-key-not-real")
    seed_store(tmp_path, {"STOREDVID01": EARLIER})
    seed_channels(tmp_path, {GOOD: STORED_PICTURE})
    session = FakeSession().add(f"{API_BASE}/playlistItems", None, None, FakeResponse(403, fixture_json("api_error_quota.json")))
    session.add(FEED_URL, "playlist_id", "UULF" + GOOD[2:], FakeResponse(200, fixture_bytes("feed_fireship.xml")))
    code, data_dir = run_main(tmp_path, [GOOD], session, ["--no-summarize"])
    assert code == 0
    assert picture_calls(session) == []
    assert read(data_dir, "videos.json")["channels"] == {GOOD: STORED_PICTURE}
    notices = [n["text"] for n in read(data_dir, "status.json")["notices"]]
    assert any("quota" in text for text in notices) and run_module.PICTURES_NOT_REFRESHED not in notices


def test_removed_channel_keeps_its_picture_while_one_of_its_videos_is_stored(tmp_path, clean_env):
    seed_store(tmp_path, {"STOREDVID01": EARLIER})
    unknown = "UCuuuuuuuuuuuuuuuuuuuuuu"  # removed earlier, its last video already gone
    seed_channels(tmp_path, {GOOD: STORED_PICTURE, REMOVED: REMOVED_PICTURE, unknown: REMOVED_PICTURE}, removed_video=True)
    code, data_dir = run_main(tmp_path, [GOOD], feed_session(), ["--no-summarize"])
    assert code == 0
    assert read(data_dir, "videos.json")["channels"] == {GOOD: STORED_PICTURE, REMOVED: REMOVED_PICTURE}

    # Its last video is now cut by MAX_VIDEOS_KEPT (it is the oldest), so its picture goes too.
    clean_env.setenv("MAX_VIDEOS_KEPT", "2")
    code, data_dir = run_main(tmp_path, [GOOD], feed_session(), ["--no-summarize"])
    document = read(data_dir, "videos.json")
    assert code == 0 and REMOVED not in {video["channel_id"] for video in document["videos"]}
    assert document["channels"] == {GOOD: STORED_PICTURE}
