from datetime import datetime, timezone

import pytest
import requests

from conftest import FakeResponse, FakeSession, fixture_bytes, fixture_json
from digest.config import Settings
from digest.models import Channel, Stats
from digest.youtube import fetch as fetch_module
from digest.youtube.api import API_BASE
from digest.youtube.fetch import fetch_all, refresh_stats
from digest.youtube.rss import FEED_URL

A = Channel("UCsBjURrPoezykLs9EqgamOA", "Channel A")
B = Channel("UCbbbbbbbbbbbbbbbbbbbbbb", "Channel B")
C = Channel("UCcccccccccccccccccccccc", "Channel C")
FEED = FakeResponse(200, fixture_bytes("feed_fireship.xml"))


def feed_for(session, channel, answer=FEED):
    return session.add(FEED_URL, "playlist_id", "UULF" + channel.id[2:], answer)


def api_for(session, channel, answer):
    return session.add(f"{API_BASE}/playlistItems", "playlistId", "UULF" + channel.id[2:], answer)


def with_videos_endpoint(session):
    return session.add(f"{API_BASE}/videos", None, None, FakeResponse(200, fixture_json("api_videos.json")))


def test_feed_mode_without_key():
    session = FakeSession()
    feed_for(session, A)
    feed_for(session, B)
    report = fetch_all([A, B], Settings(), session=session)
    assert [r.state for r in report.results] == ["ok", "ok"]
    assert {r.source for r in report.results} == {"rss"}
    assert report.api_problem is None
    assert all(API_BASE not in url for url, _ in session.calls)


def test_quota_switches_remaining_channels_to_feed():
    session = FakeSession()
    api_for(session, A, FakeResponse(200, fixture_json("api_playlist_items.json")))
    api_for(session, B, FakeResponse(403, fixture_json("api_error_quota.json")))
    with_videos_endpoint(session)
    feed_for(session, B)
    feed_for(session, C)
    report = fetch_all([A, B, C], Settings(youtube_api_key="k"), session=session)
    assert [(r.state, r.source) for r in report.results] == [("ok", "api"), ("ok", "rss"), ("ok", "rss")]
    assert report.api_problem == "quota"
    # Channel C never touched the API.
    assert not any(params.get("playlistId") == "UULF" + C.id[2:] for _, params in session.calls)


def test_invalid_key_switches_all_to_feed():
    session = FakeSession()
    api_for(session, A, FakeResponse(400, fixture_json("api_error_key_invalid.json")))
    feed_for(session, A)
    feed_for(session, B)
    report = fetch_all([A, B], Settings(youtube_api_key="k"), session=session)
    assert report.api_problem == "invalid_key"
    assert [r.source for r in report.results] == ["rss", "rss"]
    assert sum(1 for url, _ in session.calls if API_BASE in url) == 1


def test_other_api_error_uses_feed_for_that_channel_only():
    session = FakeSession()
    api_for(session, A, FakeResponse(500, fixture_json("api_error_backend.json")))
    api_for(session, B, FakeResponse(200, fixture_json("api_playlist_items.json")))
    with_videos_endpoint(session)
    feed_for(session, A)
    report = fetch_all([A, B], Settings(youtube_api_key="k"), session=session)
    assert [(r.state, r.source) for r in report.results] == [("ok", "rss"), ("ok", "api")]
    assert report.api_problem is None


def test_one_channel_failing_does_not_stop_others():
    session = FakeSession()
    feed_for(session, A)
    feed_for(session, B, requests.ConnectionError("boom"))
    feed_for(session, C, FakeResponse(200, b"<html>not a feed</html>"))
    report = fetch_all([A, B, C], Settings(), session=session)
    assert [r.state for r in report.results] == ["ok", "error", "error"]
    assert report.results[1].message.startswith("Could not be checked")
    assert report.results[1].videos == []
    assert len(report.results[0].videos) == 3


def test_unexpected_exception_is_contained(monkeypatch):
    from digest.youtube import rss

    def explode(*args, **kwargs):
        raise KeyError("surprise")

    monkeypatch.setattr(rss, "parse_feed", explode)
    session = FakeSession()
    feed_for(session, A)
    report = fetch_all([A], Settings(), session=session)
    assert report.results[0].state == "error"
    assert "unexpected" in report.results[0].message


def test_api_and_feed_both_failing_reports_both():
    session = FakeSession()
    api_for(session, A, FakeResponse(500, fixture_json("api_error_backend.json")))
    feed_for(session, A, FakeResponse(500, b""))
    report = fetch_all([A], Settings(youtube_api_key="k"), session=session)
    result = report.results[0]
    assert result.state == "error" and "API failed" in result.message and "feed" in result.message


NOW_TEXT = "2026-12-14T12:00:00Z"
STATS_FIXTURE = FakeResponse(200, fixture_json("api_video_stats.json"))


def stats_session(*answers):
    return FakeSession().add(f"{API_BASE}/videos", "part", "statistics", list(answers))


def refresh(ids, session, key="k", api_problem=None):
    return refresh_stats(ids, Settings(youtube_api_key=key), session, api_problem)


def test_refresh_without_key_makes_no_call():
    session = FakeSession()
    assert refresh(["STOREDVID01"], session, key=None) == {}
    assert session.calls == []


def test_refresh_reads_numbers_with_the_pipeline_clock(monkeypatch):
    monkeypatch.setattr(fetch_module, "utc_now", lambda: datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc))
    fresh = refresh(["STOREDVID01", "STOREDVID02", "STOREDVID03", "STOREDVID04"], stats_session(STATS_FIXTURE))
    assert fresh["STOREDVID01"] == Stats(views=1528760, likes=40211, comments=2310, as_of=NOW_TEXT)
    assert set(fresh) == {"STOREDVID01", "STOREDVID02"}  # a bad count and a deleted video get nothing


def test_refresh_asks_fifty_ids_per_call():
    ids = [f"VIDEO{n:06d}" for n in range(101)]
    session = stats_session(FakeResponse(200, {"items": []}))
    refresh(ids, session)
    assert [len(params["id"].split(",")) for _, params in session.calls] == [50, 50, 1]
    assert [params["id"].split(",") for _, params in session.calls] == [ids[:50], ids[50:100], ids[100:]]


def test_refresh_failure_keeps_what_was_read_and_logs_one_line(caplog):
    ids = [f"VIDEO{n:06d}" for n in range(60)]
    first = FakeResponse(200, {"items": [{"id": "VIDEO000001", "statistics": {"viewCount": "5"}}]})
    session = stats_session(first, FakeResponse(403, fixture_json("api_error_quota.json")))
    fresh = refresh(ids, session)
    assert list(fresh) == ["VIDEO000001"]
    assert len(session.calls) == 2
    assert [r.levelname for r in caplog.records if "refresh" in r.getMessage()] == ["WARNING"]


@pytest.mark.parametrize("answer", [requests.ConnectionError("down"), FakeResponse(200, b"<html>")])
def test_refresh_network_or_payload_failure_returns_nothing(answer):
    assert refresh(["STOREDVID01"], stats_session(answer)) == {}


def test_refresh_crash_is_contained(monkeypatch):
    def explode(*args, **kwargs):
        raise KeyError("surprise")

    monkeypatch.setattr(fetch_module.api, "parse_stats", explode)
    assert refresh(["STOREDVID01"], stats_session(STATS_FIXTURE)) == {}


@pytest.mark.parametrize("problem", ["quota", "invalid_key"])
def test_refresh_skipped_when_the_api_already_failed_in_this_run(problem):
    session = FakeSession()
    assert refresh(["STOREDVID01"], session, api_problem=problem) == {}
    assert session.calls == []


def test_api_fetch_brings_numbers_for_listed_videos():
    session = FakeSession()
    api_for(session, A, FakeResponse(200, fixture_json("api_playlist_items.json")))
    with_videos_endpoint(session)
    report = fetch_all([A], Settings(youtube_api_key="k"), session=session)
    assert [v.stats.views for v in report.results[0].videos] == [24621, 444]
