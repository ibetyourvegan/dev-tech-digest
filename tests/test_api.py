import pytest

from conftest import FakeResponse, FakeSession, fixture_json
from digest.models import Channel, ChannelInfo, Stats
from digest.youtube.api import (
    API_BASE,
    ApiError,
    InvalidKey,
    QuotaExceeded,
    _best_thumbnail,
    fetch_channel,
    fetch_channel_info,
    fetch_stats,
    parse_channel_info,
    parse_videos,
)

FIRESHIP = Channel("UCsBjURrPoezykLs9EqgamOA", "Fireship")
SEEN = "2026-12-14T12:00:00Z"
KEY = "test-key-not-real"
PLAYLIST = f"{API_BASE}/playlistItems"
VIDEOS = f"{API_BASE}/videos"


def api_session(**overrides) -> FakeSession:
    session = FakeSession()
    session.add(PLAYLIST, "playlistId", "UULFsBjURrPoezykLs9EqgamOA", overrides.get("uulf", FakeResponse(200, fixture_json("api_playlist_items.json"))))
    session.add(PLAYLIST, "playlistId", "UUsBjURrPoezykLs9EqgamOA", overrides.get("uu", FakeResponse(200, fixture_json("api_playlist_items.json"))))
    session.add(VIDEOS, None, None, overrides.get("videos", FakeResponse(200, fixture_json("api_videos.json"))))
    return session


def test_parse_videos_durations_and_live_skipped():
    videos, name = parse_videos(fixture_json("api_videos.json"), FIRESHIP, SEEN)
    assert name == "Fireship"
    assert [v.id for v in videos] == ["AAAAAAAAAA1", "AAAAAAAAAA2"]  # live and upcoming are skipped
    first, second = videos
    assert first.duration_seconds == 3723
    assert second.duration_seconds == 45
    assert first.source == "api"
    assert first.published_at == "2026-12-13T15:00:00Z"
    assert first.description == "Line one. Line two with spaces."
    assert first.thumbnail_url == "https://i.ytimg.com/vi/AAAAAAAAAA1/maxresdefault.jpg"
    assert second.thumbnail_url == "https://i.ytimg.com/vi/AAAAAAAAAA2/sddefault.jpg"  # no maxres listed


def thumbs(*sizes):
    return {size: {"url": f"https://i.ytimg.com/vi/x/{size}.jpg"} for size in sizes}


@pytest.mark.parametrize(
    "listed, expected",
    [
        (("default", "medium", "high", "standard", "maxres"), "maxres"),
        (("default", "medium", "high", "standard"), "standard"),
        (("default", "medium", "high"), "high"),
        (("default", "medium"), "medium"),
        (("default",), "default"),
    ],
)
def test_thumbnail_prefers_largest_listed(listed, expected):
    assert _best_thumbnail(thumbs(*listed)) == f"https://i.ytimg.com/vi/x/{expected}.jpg"


def test_no_thumbnails_listed_falls_back_to_hqdefault():
    data = fixture_json("api_videos.json")
    data["items"][0]["snippet"]["thumbnails"] = {}
    videos, _ = parse_videos(data, FIRESHIP, SEEN)
    assert videos[0].thumbnail_url == "https://i.ytimg.com/vi/AAAAAAAAAA1/hqdefault.jpg"


def test_fetch_channel_makes_two_calls_with_expected_params():
    session = api_session()
    videos, _ = fetch_channel(session, FIRESHIP, KEY, 5, SEEN)
    assert len(videos) == 2
    (url1, params1), (url2, params2) = session.calls
    assert url1 == PLAYLIST and params1["part"] == "contentDetails" and params1["maxResults"] == 15
    assert url2 == VIDEOS and params2["part"] == "snippet,contentDetails,statistics"
    assert params2["id"] == "AAAAAAAAAA1,AAAAAAAAAA2,LIVELIVELI3,UPCOMINGUP4"


def test_playlist_not_found_falls_back_to_all_uploads():
    session = api_session(uulf=FakeResponse(404, fixture_json("api_error_playlist_not_found.json")))
    videos, _ = fetch_channel(session, FIRESHIP, KEY, 5, SEEN)
    assert len(videos) == 2
    assert [params.get("playlistId") for _, params in session.calls[:2]] == ["UULFsBjURrPoezykLs9EqgamOA", "UUsBjURrPoezykLs9EqgamOA"]


def test_quota_error():
    session = api_session(uulf=FakeResponse(403, fixture_json("api_error_quota.json")))
    with pytest.raises(QuotaExceeded):
        fetch_channel(session, FIRESHIP, KEY, 5, SEEN)


def test_invalid_key_error_and_message_has_no_key():
    session = api_session(uulf=FakeResponse(400, fixture_json("api_error_key_invalid.json")))
    with pytest.raises(InvalidKey) as caught:
        fetch_channel(session, FIRESHIP, KEY, 5, SEEN)
    assert KEY not in str(caught.value)


def test_forbidden_counts_as_bad_key():
    body = {"error": {"code": 403, "errors": [{"reason": "forbidden"}]}}
    with pytest.raises(InvalidKey):
        fetch_channel(api_session(uulf=FakeResponse(403, body)), FIRESHIP, KEY, 5, SEEN)


def test_other_error_is_api_error_after_one_retry():
    session = api_session(uulf=FakeResponse(500, fixture_json("api_error_backend.json")))
    with pytest.raises(ApiError, match="HTTP 500"):
        fetch_channel(session, FIRESHIP, KEY, 5, SEEN)
    assert len(session.calls) == 2


def test_non_json_reply_is_api_error():
    with pytest.raises(ApiError):
        fetch_channel(api_session(videos=FakeResponse(200, b"<html>")), FIRESHIP, KEY, 5, SEEN)


def test_empty_playlist_needs_no_second_call():
    session = api_session(uulf=FakeResponse(200, {"items": []}))
    assert fetch_channel(session, FIRESHIP, KEY, 5, SEEN) == ([], None)
    assert len(session.calls) == 1


def test_new_videos_get_their_numbers_from_the_details_call():
    videos, _ = parse_videos(fixture_json("api_videos.json"), FIRESHIP, SEEN)
    assert videos[0].stats == Stats(views=24621, likes=812, comments=97, as_of=SEEN)


def test_hidden_likes_and_disabled_comments_are_none():
    videos, _ = parse_videos(fixture_json("api_videos.json"), FIRESHIP, SEEN)
    assert videos[1].stats == Stats(views=444, likes=None, comments=None, as_of=SEEN)


def test_video_without_statistics_has_no_stats_but_is_kept():
    data = fixture_json("api_videos.json")
    del data["items"][0]["statistics"]
    videos, _ = parse_videos(data, FIRESHIP, SEEN)
    assert videos[0].id == "AAAAAAAAAA1" and videos[0].stats is None


def stats_session(answer) -> FakeSession:
    return FakeSession().add(VIDEOS, "part", "statistics", answer)


def test_fetch_stats_reads_one_batch_and_skips_what_it_cannot_use():
    session = stats_session(FakeResponse(200, fixture_json("api_video_stats.json")))
    ids = ["STOREDVID01", "STOREDVID02", "STOREDVID03", "STOREDVID04"]
    found = fetch_stats(session, ids, KEY, 5, SEEN)
    assert found == {
        "STOREDVID01": Stats(views=1528760, likes=40211, comments=2310, as_of=SEEN),
        "STOREDVID02": Stats(views=9050, likes=None, comments=None, as_of=SEEN),  # likes hidden, comments off
    }  # STOREDVID03 has a negative view count, STOREDVID04 was deleted: both left out
    ((url, params),) = session.calls
    assert url == VIDEOS and params["part"] == "statistics" and params["id"] == ",".join(ids)


@pytest.mark.parametrize("body", [{"items": "not a list"}, b"<html>"])
def test_fetch_stats_bad_payload_is_api_error(body):
    with pytest.raises(ApiError):
        fetch_stats(stats_session(FakeResponse(200, body)), ["STOREDVID01"], KEY, 5, SEEN)


def test_fetch_stats_quota_error():
    with pytest.raises(QuotaExceeded):
        fetch_stats(stats_session(FakeResponse(403, fixture_json("api_error_quota.json"))), ["STOREDVID01"], KEY, 5, SEEN)


def test_fetch_stats_odd_items_do_not_crash():
    body = {"items": [None, {"id": 7, "statistics": {"viewCount": "1"}}, {"id": "X", "statistics": "nope"}, {"id": "Y"}]}
    assert fetch_stats(stats_session(FakeResponse(200, body)), ["X", "Y"], KEY, 5, SEEN) == {}


# Channel names and pictures (channels.list). The fixture is a trimmed copy of a real answer.
CHANNELS = f"{API_BASE}/channels"
SAM = Channel("UC55ODQSvARtgSyc8ThfiepQ", "Sam W (from channels.yaml)")
ANTHROPIC = Channel("UCrDwWp7EBBv4NwvScIpBDOA", "Anthropic")
NOT_IN_ANSWER = Channel("UCcccccccccccccccccccccc", "Gone Channel")
SAM_AVATAR = (
    "https://yt3.ggpht.com/e_RPj4GPULtytcX-hBDLfczyrnig7FRdICa8BjtvaR1GRUs4BlaXBghqrUipqgjkyOdSpu1IJA"
    "=s88-c-k-c0x00ffffff-no-rj"
)


def test_parse_channel_info_on_a_real_answer():
    found = parse_channel_info(fixture_json("api_channels.json"), [FIRESHIP, SAM, ANTHROPIC])
    assert set(found) == {FIRESHIP.id, SAM.id, ANTHROPIC.id}  # the answer order differs from ours: matched by id
    assert found[SAM.id] == ChannelInfo(name="Sam Witteveen", avatar_url=SAM_AVATAR)  # YouTube's name wins
    for info in found.values():
        assert info.avatar_url.startswith("https://yt3.ggpht.com/") and "=s88-" in info.avatar_url  # the 88 x 88 size


def test_channel_missing_from_the_answer_is_missing_from_the_result():
    found = parse_channel_info(fixture_json("api_channels.json"), [SAM, NOT_IN_ANSWER])
    assert set(found) == {SAM.id}  # the caller keeps whatever it stored for the missing one
    # A channel in the answer that we did not ask about is ignored too.
    assert FIRESHIP.id not in found


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/avatar.jpg",
        "http://yt3.ggpht.com/plain-http.jpg",
        "https://yt3.ggpht.com.evil.example/x.jpg",
        "javascript:alert(1)",
        "https://yt3.ggpht.com/has space.jpg",
        "",
        None,
        42,
    ],
)
def test_picture_not_on_the_youtube_image_host_is_dropped(url):
    data = fixture_json("api_channels.json")
    sam = next(item for item in data["items"] if item["id"] == SAM.id)
    sam["snippet"]["thumbnails"]["default"]["url"] = url
    info = parse_channel_info(data, [SAM])[SAM.id]
    assert info == ChannelInfo(name="Sam Witteveen", avatar_url=None)
    assert info.to_dict() == {"name": "Sam Witteveen"}  # written without avatar_url


def test_channel_without_title_or_thumbnails_falls_back_to_the_config_name():
    body = {"items": [{"id": SAM.id, "snippet": {"title": "  "}}, {"id": ANTHROPIC.id}]}
    found = parse_channel_info(body, [SAM, ANTHROPIC])
    assert found == {SAM.id: ChannelInfo(SAM.name), ANTHROPIC.id: ChannelInfo("Anthropic")}


def test_parse_channel_info_odd_items_do_not_crash():
    body = {"items": [None, 7, {"id": 5}, {"id": SAM.id, "snippet": "nope"}, {"id": ANTHROPIC.id, "snippet": {"thumbnails": {"default": "x"}}}]}
    found = parse_channel_info(body, [SAM, ANTHROPIC])
    assert found == {SAM.id: ChannelInfo(SAM.name), ANTHROPIC.id: ChannelInfo("Anthropic")}
    assert parse_channel_info({}, [SAM]) == {}  # no "items": every channel missing
    with pytest.raises(ApiError):
        parse_channel_info({"items": "not a list"}, [SAM])


def test_fetch_channel_info_is_one_call_for_all_channels():
    session = FakeSession().add(CHANNELS, None, None, FakeResponse(200, fixture_json("api_channels.json")))
    found = fetch_channel_info(session, [FIRESHIP, SAM, ANTHROPIC], KEY, 5)
    assert len(found) == 3
    ((url, params),) = session.calls
    assert url == CHANNELS and params["part"] == "snippet" and params["maxResults"] == 50
    assert params["id"] == f"{FIRESHIP.id},{SAM.id},{ANTHROPIC.id}"


def test_fetch_channel_info_errors():
    quota = FakeSession().add(CHANNELS, None, None, FakeResponse(403, fixture_json("api_error_quota.json")))
    with pytest.raises(QuotaExceeded):
        fetch_channel_info(quota, [SAM], KEY, 5)
    for answer in (FakeResponse(500, b""), FakeResponse(200, b"<html>")):
        with pytest.raises(ApiError):
            fetch_channel_info(FakeSession().add(CHANNELS, None, None, answer), [SAM], KEY, 5)
