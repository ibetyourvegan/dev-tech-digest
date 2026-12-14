import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from digest import store
from digest.models import ChannelInfo, KeyPoint, Stats, Summary, Video, new_video, parse_count
from digest.timeutil import format_time

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
CH_A = "UCaaaaaaaaaaaaaaaaaaaaaa"
CH_B = "UCbbbbbbbbbbbbbbbbbbbbbb"


def make(video_id: str, days_ago: float, channel_id: str = CH_A, duration: int | None = None, source: str = "rss") -> Video:
    return new_video(
        video_id=video_id,
        title=f"Video {video_id}",
        channel_id=channel_id,
        channel_name="Some channel",
        published_at=format_time(NOW - timedelta(days=days_ago)),
        thumbnail_url=None,
        duration_seconds=duration,
        description="d",
        source=source,
        seen_at=format_time(NOW),
    )


def do_merge(stored, fetched, lookback=7, backfill=3):
    return store.merge(stored, fetched, now=NOW, lookback_days=lookback, backfill_per_channel=backfill)


def test_new_channel_gets_only_backfill_newest():
    fetched = [make(f"v{i}", days_ago=i) for i in range(6)]
    result = do_merge([], fetched)
    assert [v.id for v in result.added] == ["v0", "v1", "v2"]


def test_second_run_adds_nothing_new():
    """The videos the backfill cap left out must not sneak in on the next run."""
    fetched = [make(f"v{i}", days_ago=i) for i in range(6)]
    first = do_merge([], fetched)
    second = do_merge(first.videos, [make(f"v{i}", days_ago=i) for i in range(6)])
    assert second.added == []
    assert len(second.videos) == 3


def test_known_channel_gets_every_new_upload():
    stored = [make("old1", days_ago=2)]
    fetched = [make("new1", days_ago=0.5), make("new2", days_ago=1), make("new3", days_ago=1.5), make("new4", days_ago=1.8), make("old1", days_ago=2)]
    result = do_merge(stored, fetched)
    assert sorted(v.id for v in result.added) == ["new1", "new2", "new3", "new4"]


def test_dedupe_existing_and_within_batch():
    stored = [make("same", days_ago=1)]
    stored[0].summary_status = "ok"
    result = do_merge(stored, [make("same", days_ago=1), make("twice", days_ago=0.5), make("twice", days_ago=0.5)])
    assert [v.id for v in result.added] == ["twice"]
    assert result.videos[0].summary_status == "ok"  # stored copy untouched


def test_lookback_skips_old_videos():
    result = do_merge([], [make("fresh", days_ago=6.9), make("stale", days_ago=7.1)])
    assert [v.id for v in result.added] == ["fresh"]


def test_duration_enrichment_keeps_everything_else():
    stored = [make("vid", days_ago=1)]
    stored[0].summary_status = "ok"
    stored[0].title = "Stored title"
    fetched = [make("vid", days_ago=1, duration=600, source="api")]
    fetched[0].title = "API title"
    result = do_merge(stored, fetched)
    assert result.enriched == 1 and result.added == []
    video = result.videos[0]
    assert video.duration_seconds == 600
    assert (video.title, video.source, video.summary_status) == ("Stored title", "rss", "ok")


def test_enrichment_does_not_overwrite_known_duration():
    stored = [make("vid", days_ago=1, duration=100)]
    result = do_merge(stored, [make("vid", days_ago=1, duration=999)])
    assert result.videos[0].duration_seconds == 100 and result.enriched == 0


def test_api_thumbnail_upgrades_stored_feed_video_and_keeps_summary():
    stored = [make("vid", days_ago=1)]  # from the feed: hqdefault, no duration
    stored[0].thumbnail_url = "https://i3.ytimg.com/vi/vid/hqdefault.jpg"
    stored[0].summary_status = "ok"
    stored[0].summary = Summary(
        tldr="Kept.", key_points=[KeyPoint("Point", 5)], tools=["Claude"], topic="AI models",
        model="gemini-x", created_at="2026-12-14T10:00:00Z",
    )
    stored[0].first_seen_at = "2026-12-13T09:00:00Z"
    before = stored[0].to_dict()
    fetched = [make("vid", days_ago=1, duration=600, source="api")]
    fetched[0].thumbnail_url = "https://i.ytimg.com/vi/vid/maxresdefault.jpg"
    result = do_merge(stored, fetched)
    after = result.videos[0].to_dict()
    assert (result.enriched, result.thumbnails_upgraded, result.added) == (1, 1, [])
    assert after["thumbnail_url"] == "https://i.ytimg.com/vi/vid/maxresdefault.jpg"
    assert after["duration_seconds"] == 600
    changed = {key for key in before if before[key] != after[key]}
    assert changed == {"thumbnail_url", "duration_seconds"}


def test_thumbnail_is_never_downgraded():
    stored = [make("vid", days_ago=1, source="api")]
    stored[0].thumbnail_url = "https://i.ytimg.com/vi/vid/maxresdefault.jpg"
    fetched = [make("vid", days_ago=1, source="api")]
    fetched[0].thumbnail_url = "https://i.ytimg.com/vi/vid/sddefault.jpg"
    result = do_merge(stored, fetched)
    assert result.thumbnails_upgraded == 0
    assert result.videos[0].thumbnail_url.endswith("maxresdefault.jpg")


def test_feed_rerun_does_not_count_as_upgrade():
    stored = [make("vid", days_ago=1)]
    assert do_merge(stored, [make("vid", days_ago=1)]).thumbnails_upgraded == 0


def test_save_is_sorted_cut_and_pretty(tmp_path):
    videos = [make("b", 2), make("a", 1), make("c", 3), make("d", 4)]
    kept = store.save_videos(tmp_path, videos, now=NOW, max_kept=3)
    assert [v.id for v in kept] == ["a", "b", "c"]
    text = (tmp_path / "videos.json").read_text(encoding="utf-8")
    assert text.endswith("}\n")
    assert text.startswith('{\n  "schema_version": 1,')
    data = json.loads(text)
    assert data["updated_at"] == "2026-12-14T12:00:00Z"
    assert [v["id"] for v in data["videos"]] == ["a", "b", "c"]
    assert [p.name for p in tmp_path.iterdir()] == ["videos.json"]  # no temp file left behind


def test_save_keeps_unicode_readable(tmp_path):
    video = make("u", 1)
    video.title = "Café 🚀"
    store.save_videos(tmp_path, [video], now=NOW, max_kept=10)
    assert "Café 🚀" in (tmp_path / "videos.json").read_text(encoding="utf-8")


def test_atomic_write_keeps_old_file_on_failure(tmp_path, monkeypatch):
    target = tmp_path / "videos.json"
    target.write_text('{"old": true}\n', encoding="utf-8")

    def broken_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", broken_replace)
    with pytest.raises(OSError):
        store.write_json_atomic(target, {"new": True})
    assert target.read_text(encoding="utf-8") == '{"old": true}\n'
    assert [p.name for p in tmp_path.iterdir()] == ["videos.json"]


def test_round_trip_with_summary(tmp_path):
    video = make("s", 1, duration=90)
    video.summary_status = "ok"
    video.summary = Summary(
        tldr="One line.", key_points=[KeyPoint("Point", 12), KeyPoint("Other")], tools=["Claude"],
        topic="AI models", model="gemini-x", created_at="2026-12-14T12:00:00Z",
    )
    store.save_videos(tmp_path, [video], now=NOW, max_kept=10)
    loaded = store.load_videos(tmp_path)
    assert loaded == [video]


def test_missing_folder_is_first_run(tmp_path):
    assert store.load_videos(tmp_path / "does-not-exist") == []


@pytest.mark.parametrize("content", ["{not json", "", '{"videos": [{"id": "x"}]}', "[]"])
def test_corrupt_file_is_refused(tmp_path, content):
    (tmp_path / "videos.json").write_text(content, encoding="utf-8")
    with pytest.raises(store.StoreError, match="Refusing to overwrite"):
        store.load_videos(tmp_path)


def test_pending_queue_order():
    never_new = make("never_new", 0.5)
    never_old = make("never_old", 3)
    tried_long_ago = make("tried_long_ago", 0.2)
    tried_long_ago.last_attempt_at = "2026-12-14T08:00:00Z"
    tried_recently = make("tried_recently", 0.1)
    tried_recently.last_attempt_at = "2026-12-14T11:00:00Z"
    done = make("done", 0.05)
    done.summary_status = "ok"
    failed = make("failed", 0.05)
    failed.summary_status = "failed"
    queue = store.pending_videos([tried_recently, never_old, done, tried_long_ago, never_new, failed])
    assert [v.id for v in queue] == ["never_new", "never_old", "tried_long_ago", "tried_recently"]


def test_lone_surrogate_is_written_and_read_back(tmp_path):
    cut_emoji = json.loads('"Cut in the middle \\ud83d"')  # what a JSON escape of half an emoji gives
    target = tmp_path / "videos.json"
    store.write_json_atomic(target, {"title": cut_emoji})
    assert json.loads(target.read_text(encoding="utf-8")) == {"title": "Cut in the middle ?"}


def test_same_id_from_two_channels_is_stored_once():
    first, second = make("shared", 1, channel_id=CH_A), make("shared", 1, channel_id=CH_B)
    result = do_merge([], [first, second, make("own", 2, channel_id=CH_B)])
    assert [v.id for v in result.added] == ["shared", "own"]
    assert result.added[0] is first  # the first one wins


OLD = Stats(views=100, likes=10, comments=5, as_of="2026-12-14T10:00:00Z")
NEWER = "2026-12-14T11:00:00Z"


def test_old_record_without_stats_loads_and_round_trips(tmp_path):
    record = make("old", 1).to_dict()
    del record["stats"]  # written before view counts existed
    (tmp_path / "videos.json").write_text(json.dumps({"schema_version": 1, "videos": [record]}), encoding="utf-8")
    loaded = store.load_videos(tmp_path)
    assert loaded[0].stats is None
    store.save_videos(tmp_path, loaded, now=NOW, max_kept=10)
    saved = json.loads((tmp_path / "videos.json").read_text(encoding="utf-8"))["videos"][0]
    assert saved == {**record, "stats": None}
    assert store.load_videos(tmp_path) == loaded


def test_round_trip_with_stats(tmp_path):
    video = make("s", 1)
    video.stats = Stats(views=24621, likes=None, comments=97, as_of="2026-12-14T11:59:00Z")
    store.save_videos(tmp_path, [video], now=NOW, max_kept=10)
    saved = json.loads((tmp_path / "videos.json").read_text(encoding="utf-8"))["videos"][0]
    assert saved["stats"] == {"views": 24621, "likes": None, "comments": 97, "as_of": "2026-12-14T11:59:00Z"}
    assert store.load_videos(tmp_path) == [video]


@pytest.mark.parametrize("stats", ["nope", [], {"views": "x", "as_of": NEWER}, {"views": 5}, {"views": -1, "as_of": NEWER}])
def test_damaged_stats_are_dropped_not_fatal(tmp_path, stats):
    record = {**make("d", 1).to_dict(), "stats": stats}
    (tmp_path / "videos.json").write_text(json.dumps({"videos": [record]}), encoding="utf-8")
    assert store.load_videos(tmp_path)[0].stats is None


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("24621", 24621), (" 812 ", 812), ("0", 0), (97, 97), ("999999999999", 999999999999),
        (None, None), ("", None), ("-5", None), (-5, None), ("12abc", None), ("1.5", None), (1.5, None),
        ("1e6", None), ("\u00b2", None), ("1" * 13, None), ("9" * 5000, None), (True, None), ({}, None),
    ],
)
def test_parse_count(raw, expected):
    assert parse_count(raw) == expected


def test_fetched_numbers_replace_stored_ones_and_nothing_else_changes():
    stored = [make("vid", days_ago=1, source="api")]
    stored[0].stats = OLD
    before = stored[0].to_dict()
    fetched = [make("vid", days_ago=1, source="api")]
    fetched[0].stats = Stats(views=150, likes=None, comments=6, as_of=NEWER)  # likes hidden since
    result = do_merge(stored, fetched)
    after = result.videos[0].to_dict()
    assert result.videos[0].stats == fetched[0].stats
    assert {key for key in before if before[key] != after[key]} == {"stats"}


def test_feed_numbers_keep_the_stored_comment_count():
    stored = [make("vid", days_ago=1, source="api")]
    stored[0].stats = OLD
    fetched = [make("vid", days_ago=1, source="rss")]
    fetched[0].stats = Stats(views=150, likes=12, comments=None, as_of=NEWER)
    result = do_merge(stored, fetched)
    assert result.videos[0].stats == Stats(views=150, likes=12, comments=5, as_of=NEWER)


def test_fetch_without_numbers_keeps_the_stored_ones():
    stored = [make("vid", days_ago=1)]
    stored[0].stats = OLD
    assert do_merge(stored, [make("vid", days_ago=1)]).videos[0].stats == OLD


def test_apply_stats_leaves_missing_videos_alone():
    kept, gone = make("kept", 1), make("gone", 2)
    gone.stats = OLD
    fresh = Stats(views=7, likes=1, comments=0, as_of=NEWER)
    store.apply_stats([kept, gone], {"kept": fresh, "other": fresh})
    assert (kept.stats, gone.stats) == (fresh, OLD)


# Channel names and pictures, the optional "channels" field of videos.json.
AVATAR_A = "https://yt3.ggpht.com/aaaa=s88-c-k-c0x00ffffff-no-rj"
AVATAR_B = "https://yt3.ggpht.com/bbbb=s88-c-k-c0x00ffffff-no-rj"


def test_channel_info_round_trip(tmp_path):
    channels = {CH_A: ChannelInfo("Channel A", AVATAR_A), CH_B: ChannelInfo("Channel B")}
    store.save_videos(tmp_path, [make("v1", 1)], now=NOW, max_kept=10, channels=channels)
    document = json.loads((tmp_path / "videos.json").read_text(encoding="utf-8"))
    assert document["schema_version"] == 1
    assert document["channels"] == {
        CH_A: {"name": "Channel A", "avatar_url": AVATAR_A},
        CH_B: {"name": "Channel B"},  # no usable picture: written without avatar_url
    }
    assert store.load_channel_info(tmp_path) == channels
    assert [v.id for v in store.load_videos(tmp_path)] == ["v1"]


def test_old_data_without_channels_loads_and_saves_without_the_field(tmp_path):
    (tmp_path / "videos.json").write_text(
        json.dumps({"schema_version": 1, "videos": [make("v1", 1).to_dict()]}), encoding="utf-8"
    )
    assert [v.id for v in store.load_videos(tmp_path)] == ["v1"]
    assert store.load_channel_info(tmp_path) == {}
    store.save_videos(tmp_path, store.load_videos(tmp_path), now=NOW, max_kept=10, channels={})
    assert "channels" not in json.loads((tmp_path / "videos.json").read_text(encoding="utf-8"))
    assert store.load_channel_info(tmp_path / "missing") == {}  # first run


@pytest.mark.parametrize("field", [None, [], "x", 7])
def test_channels_field_of_the_wrong_type_is_ignored(tmp_path, field):
    document = {"schema_version": 1, "videos": [make("v1", 1).to_dict()], "channels": field}
    (tmp_path / "videos.json").write_text(json.dumps(document), encoding="utf-8")
    assert len(store.load_videos(tmp_path)) == 1
    assert store.load_channel_info(tmp_path) == {}


def test_damaged_channel_entries_are_dropped_not_fatal(tmp_path):
    document = {"schema_version": 1, "videos": [], "channels": {
        CH_A: {"name": "Channel A", "avatar_url": "https://example.com/x.jpg"},  # off host: picture dropped
        CH_B: {"avatar_url": AVATAR_B},  # no name: entry dropped
        "UCcccccccccccccccccccccc": "not an entry",
        "UCdddddddddddddddddddddd": {"name": "Channel D", "avatar_url": AVATAR_B},
    }}
    (tmp_path / "videos.json").write_text(json.dumps(document), encoding="utf-8")
    assert store.load_channel_info(tmp_path) == {
        CH_A: ChannelInfo("Channel A"),
        "UCdddddddddddddddddddddd": ChannelInfo("Channel D", AVATAR_B),
    }


def test_update_channel_info_replaces_keeps_and_prunes():
    stored = {CH_A: ChannelInfo("Old A", AVATAR_A), CH_B: ChannelInfo("B", AVATAR_B), "UCgone": ChannelInfo("Gone", AVATAR_A)}
    fresh = {CH_A: ChannelInfo("New A")}  # a fresh answer without a usable picture wins too
    updated = store.update_channel_info(stored, fresh, keep_ids={CH_A, CH_B})
    assert updated == {CH_A: ChannelInfo("New A"), CH_B: ChannelInfo("B", AVATAR_B)}  # B was not read: kept
    assert store.update_channel_info(stored, {}, keep_ids=set()) == {}
