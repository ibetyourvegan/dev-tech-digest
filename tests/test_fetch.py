import requests

from conftest import FakeResponse, FakeSession, fixture_bytes, fixture_json
from digest.config import Settings
from digest.models import Channel
from digest.youtube.api import API_BASE
from digest.youtube.fetch import fetch_all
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
