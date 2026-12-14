import pytest
import requests

from conftest import FakeResponse, FakeSession, fixture_bytes
from digest.models import Channel
from digest.youtube import FetchError
from digest.youtube.rss import FEED_URL, fetch_feed, parse_feed

FIRESHIP = Channel("UCsBjURrPoezykLs9EqgamOA", "Fireship (config name)")
SEEN = "2026-12-14T12:00:00Z"


def test_parse_real_feed():
    videos, name = parse_feed(fixture_bytes("feed_fireship.xml"), FIRESHIP, SEEN)
    assert name == "Fireship"
    assert [v.id for v in videos] == ["JQ9DVTD6fGw", "UiZvk0CbId4", "ICptdNWO4S0"]
    first = videos[0]
    assert first.url == "https://www.youtube.com/watch?v=JQ9DVTD6fGw"
    assert first.title == "The company that guards your secrets just lost its own..."
    assert first.channel_id == FIRESHIP.id
    assert first.channel_name == "Fireship"
    assert first.published_at == "2026-12-11T18:08:20Z"
    assert first.thumbnail_url == "https://i3.ytimg.com/vi/JQ9DVTD6fGw/hqdefault.jpg"
    assert first.duration_seconds is None
    assert first.source == "rss"
    assert first.first_seen_at == SEEN
    assert "\n" not in first.description and "  " not in first.description
    assert first.description.startswith("Macroscope Murmur lets you run dozens of agents")
    assert first.summary_status == "pending" and first.status_reason == "not_started" and first.attempts == 0


def test_long_description_is_cut():
    entry = (
        '<feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015" '
        'xmlns:media="http://search.yahoo.com/mrss/"><entry><yt:videoId>ABCDEFGHIJK</yt:videoId>'
        "<title>T</title><published>2026-12-14T00:00:00+00:00</published>"
        f"<media:group><media:description>{'word ' * 2000}</media:description></media:group></entry></feed>"
    )
    videos, name = parse_feed(entry.encode(), FIRESHIP, SEEN)
    assert len(videos[0].description) == 3000
    assert videos[0].channel_name == "Fireship (config name)"  # no author in the feed: config name
    assert videos[0].thumbnail_url == "https://i.ytimg.com/vi/ABCDEFGHIJK/hqdefault.jpg"
    assert name is None


def test_entries_without_id_are_skipped():
    xml = (
        b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>no id</title>'
        b"<published>2026-12-14T00:00:00+00:00</published></entry></feed>"
    )
    assert parse_feed(xml, FIRESHIP, SEEN)[0] == []


@pytest.mark.parametrize("body", [b"<html>consent page</html>", b"not xml at all <"])
def test_bad_payload_raises_fetch_error(body):
    with pytest.raises(FetchError):
        parse_feed(body, FIRESHIP, SEEN)


def test_uses_long_form_playlist_first():
    session = FakeSession().add(FEED_URL, "playlist_id", "UULFsBjURrPoezykLs9EqgamOA", FakeResponse(200, fixture_bytes("feed_fireship.xml")))
    videos, _ = fetch_feed(session, FIRESHIP, 5, SEEN)
    assert len(videos) == 3
    assert len(session.calls) == 1


def test_falls_back_to_channel_feed_on_404():
    session = (
        FakeSession()
        .add(FEED_URL, "playlist_id", "UULFsBjURrPoezykLs9EqgamOA", FakeResponse(404, b"Not Found"))
        .add(FEED_URL, "channel_id", FIRESHIP.id, FakeResponse(200, fixture_bytes("feed_fireship.xml")))
    )
    videos, _ = fetch_feed(session, FIRESHIP, 5, SEEN)
    assert len(videos) == 3
    assert [list(params) for _, params in session.calls] == [["playlist_id"], ["channel_id"]]


def test_both_feeds_missing_raises():
    session = FakeSession().add(FEED_URL, None, None, FakeResponse(404, b""))
    with pytest.raises(FetchError, match="HTTP 404"):
        fetch_feed(session, FIRESHIP, 5, SEEN)


def test_retries_once_on_5xx_then_succeeds():
    answers = [FakeResponse(503, b""), FakeResponse(200, fixture_bytes("feed_fireship.xml"))]
    session = FakeSession().add(FEED_URL, None, None, answers)
    videos, _ = fetch_feed(session, FIRESHIP, 5, SEEN)
    assert len(videos) == 3 and len(session.calls) == 2


def test_two_timeouts_raise_fetch_error():
    session = FakeSession().add(FEED_URL, None, None, requests.Timeout("slow"))
    with pytest.raises(FetchError, match="in time"):
        fetch_feed(session, FIRESHIP, 5, SEEN)
    assert len(session.calls) == 2
