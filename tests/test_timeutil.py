from datetime import datetime, timezone

import pytest

from digest.timeutil import format_time, normalize_time, parse_duration, parse_time, quota_day


def test_format_and_parse_round_trip():
    moment = datetime(2026, 12, 14, 12, 17, 5, tzinfo=timezone.utc)
    assert format_time(moment) == "2026-12-14T12:17:05Z"
    assert parse_time("2026-12-14T12:17:05Z") == moment


def test_normalize_youtube_formats():
    assert normalize_time("2026-12-11T18:08:20+00:00") == "2026-12-11T18:08:20Z"
    assert normalize_time("2026-12-11T18:08:20.123456Z") == "2026-12-11T18:08:20Z"
    assert normalize_time("2026-12-11T21:08:20+03:00") == "2026-12-11T18:08:20Z"


def test_parse_time_rejects_garbage():
    with pytest.raises(ValueError):
        parse_time("yesterday")


@pytest.mark.parametrize(
    "text, seconds",
    [("PT1H2M3S", 3723), ("PT45S", 45), ("PT10M", 600), ("PT2H", 7200), ("P1DT1S", 86401), ("P0D", 0)],
)
def test_parse_duration(text, seconds):
    assert parse_duration(text) == seconds


@pytest.mark.parametrize("text", [None, "", "P", "PT", "1:02:03", "PT1.5S"])
def test_parse_duration_unknown_is_none(text):
    assert parse_duration(text) is None


def test_quota_day_is_pacific():
    # 07:00 UTC on Dec 14 is still Dec 13 in Los Angeles (UTC-8).
    assert quota_day(datetime(2026, 12, 14, 7, 0, tzinfo=timezone.utc)) == "2026-12-13"
    assert quota_day(datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)) == "2026-12-14"


def test_quota_day_in_summer_time():
    # In July Los Angeles is UTC-7, so the quota day turns at 07:00 UTC.
    assert quota_day(datetime(2026, 7, 15, 6, 59, tzinfo=timezone.utc)) == "2026-07-14"
    assert quota_day(datetime(2026, 7, 15, 7, 0, tzinfo=timezone.utc)) == "2026-07-15"
