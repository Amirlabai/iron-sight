"""History time filter: exact windows over every stored `time` shape (no real MongoDB)."""

import re
from datetime import datetime, timedelta, timezone

import pytest

from src.db import mongo_manager
from src.db.mongo_manager import MongoManager


def _matches(query, doc):
    """Evaluate the few MongoDB operators the history filter uses."""
    for field, cond in query.items():
        if field == "$or":
            if not any(_matches(branch, doc) for branch in cond):
                return False
            continue
        value = doc.get(field)
        for op, arg in cond.items():
            # Like MongoDB, a text comparison never matches a missing or non-text value.
            if not isinstance(value, str):
                return False
            ok = {
                "$gte": lambda: value >= arg,
                "$lt": lambda: value < arg,
                "$lte": lambda: value <= arg,
                "$in": lambda: value in arg,
                "$regex": lambda: re.search(arg, value) is not None,
            }[op]()
            if not ok:
                return False
    return True


class FakeCursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, key, direction):
        self.rows = sorted(self.rows, key=lambda r: r[key], reverse=direction < 0)
        return self

    def skip(self, value):
        self.rows = self.rows[value:]
        return self

    def limit(self, value):
        self.rows = self.rows[:value]
        return self

    async def to_list(self, length=None):
        return [dict(r) for r in self.rows[:length]]


class FakeCollection:
    def __init__(self, times):
        self.rows = [{"_id": i, "id": str(i), "time": t} for i, t in enumerate(times)]

    def find(self, query, _projection=None):
        return FakeCursor([r for r in self.rows if _matches(query, r)])


def _freeze(monkeypatch, now):
    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(mongo_manager, "datetime", FrozenDatetime)
    # The filter used to import datetime inside the function.
    monkeypatch.setattr("datetime.datetime", FrozenDatetime)


@pytest.fixture
def window(monkeypatch):
    """Return the stored times that get_history gives back, oldest first."""

    async def run(times, hours, now="2027-01-02T12:00:00+00:00"):
        _freeze(monkeypatch, datetime.fromisoformat(now))
        manager = MongoManager.__new__(MongoManager)
        manager.collections = {"missiles": FakeCollection(times)}
        rows = await manager.get_history("missiles", limit=1000, hours=hours)
        return [r["time"] for r in reversed(rows)]

    return run


@pytest.mark.asyncio
async def test_last_hour_in_winter_returns_one_hour(window):
    times = [
        "2027-01-02T09:15:00",
        "2027-01-02T10:15:00",
        "2027-01-02T10:59:59",
        "2027-01-02T11:00:00",
        "2027-01-02T11:45:00",
    ]
    assert await window(times, "1", now="2027-01-02T12:00:00+02:00") == times[3:]


@pytest.mark.asyncio
async def test_last_hour_in_summer_returns_one_hour(window):
    times = [
        "2027-07-02T08:15:00",
        "2027-07-02T09:15:00",
        "2027-07-02T10:59:59",
        "2027-07-02T11:00:00",
        "2027-07-02T11:45:00",
    ]
    assert await window(times, "1", now="2027-07-02T12:00:00+03:00") == times[3:]


@pytest.mark.asyncio
@pytest.mark.parametrize("fmt", [
    "{d}T{t}{z}",            # alertDate from the feed, or Python isoformat()
    "{d}T{t}.250000{z}",     # Python isoformat() with microseconds
    "{d} {t}{z}",            # alertDate kept with a space
])
@pytest.mark.parametrize("zone,hour_shift", [
    ("", 0), ("+02:00", 0), ("+0200", 0), ("+03:00", 1), ("+03", 1), ("+00:00", -2), ("Z", -2),
])
async def test_every_stored_shape_is_compared_as_an_instant(window, fmt, zone, hour_shift):
    def stored(hhmmss):
        wall = datetime.fromisoformat(f"2027-01-02T{hhmmss}") + timedelta(hours=hour_shift)
        return fmt.format(d=wall.date(), t=wall.time().isoformat(), z=zone)

    outside, edge, inside = stored("10:59:59"), stored("11:00:00"), stored("11:30:00")
    got = await window([outside, edge, inside], "1", now="2027-01-02T12:00:00+02:00")
    assert got == [edge, inside]


@pytest.mark.asyncio
async def test_window_across_local_midnight(window):
    times = [
        "2027-01-01T23:29:59", "2027-01-01T23:30:00", "2027-01-02T00:10:00",
        "2027-01-01 23:29:59", "2027-01-01 23:30:00", "2027-01-02 00:10:00",
        "2027-01-01T21:29:59+00:00", "2027-01-01T21:30:00+00:00",
        "2027-01-02T00:29:59+03:00", "2027-01-02T00:30:00+03:00",
    ]
    got = await window(times, "1", now="2027-01-02T00:30:00+02:00")
    assert got == [times[i] for i in (1, 2, 4, 5, 7, 9)]


@pytest.mark.asyncio
async def test_unexpected_offset_near_the_window_is_kept(window):
    # Not written by any code path. Kept when it could be recent, never from days ago.
    got = await window(
        ["2026-12-30T10:00:00+05:30", "2027-01-02T15:00:00+05:30"],
        "1", now="2027-01-02T12:00:00+02:00",
    )
    assert got == ["2027-01-02T15:00:00+05:30"]


@pytest.mark.asyncio
async def test_rows_without_a_date_are_not_recent(window):
    times = ["21:15:00", "", None, "2027-01-02T11:30:00"]
    assert await window(times, "1", now="2027-01-02T12:00:00+02:00") == times[3:]


# Autumn 2027: on 31 October 02:00 (+03:00) becomes 01:00 (+02:00), at 23:00 UTC.

@pytest.mark.asyncio
async def test_autumn_start_in_first_pass_keeps_both_passes(window):
    # 01:30 (+03:00) .. 01:30 (+02:00). "01:10" can be the second pass, so it is kept.
    times = [
        "2027-10-31T00:59:59", "2027-10-31T01:10:00", "2027-10-31T01:40:00",
        "2027-10-31T01:10:00+03:00", "2027-10-31T01:40:00+03:00", "2027-10-31T01:10:00+02:00",
    ]
    got = await window(times, "1", now="2027-10-31T01:30:00+02:00")
    assert got == [times[i] for i in (1, 2, 4, 5)]


@pytest.mark.asyncio
async def test_autumn_start_in_second_pass(window):
    # 01:30 (+02:00) .. 02:30. "01:10" is too old on both passes.
    times = [
        "2027-10-31T01:10:00", "2027-10-31T01:40:00", "2027-10-31T02:10:00",
        "2027-10-31T01:40:00+03:00", "2027-10-31T01:40:00+02:00",
    ]
    got = await window(times, "1", now="2027-10-31T02:30:00+02:00")
    assert got == [times[i] for i in (1, 2, 4)]


@pytest.mark.asyncio
async def test_autumn_window_over_the_whole_change(window):
    # Three real hours back from 02:30 (+02:00) is 00:30 (+03:00).
    times = ["2027-10-31T00:29:59", "2027-10-31T00:30:00", "2027-10-31T01:10:00"]
    assert await window(times, "3", now="2027-10-31T02:30:00+02:00") == times[1:]


# Spring 2027: on 26 March 02:00 (+02:00) becomes 03:00 (+03:00), at 00:00 UTC.

@pytest.mark.asyncio
async def test_spring_window_over_the_change(window):
    # One real hour back from 03:30 (+03:00) is 01:30 (+02:00).
    times = [
        "2027-03-26T01:29:59", "2027-03-26T01:30:00", "2027-03-26T03:10:00",
        "2027-03-26T01:29:59+02:00", "2027-03-26T01:30:00+02:00", "2027-03-26T03:10:00+03:00",
    ]
    got = await window(times, "1", now="2027-03-26T03:30:00+03:00")
    assert got == [times[i] for i in (1, 2, 4, 5)]


@pytest.mark.asyncio
async def test_spring_skipped_hour_is_kept_when_it_could_be_inside(window):
    # Window starts at 03:15 (+03:00). "02:20" does not exist: read with the old
    # offset it is 03:20, inside. "02:10" is outside either way.
    times = [
        "2027-03-26T01:59:00", "2027-03-26T02:10:00", "2027-03-26T02:20:00",
        "2027-03-26T03:10:00", "2027-03-26T03:20:00",
    ]
    got = await window(times, "1", now="2027-03-26T04:15:00+03:00")
    assert got == [times[2], times[4]]


@pytest.mark.asyncio
async def test_exact_offsets_match_real_time_around_both_changes(window):
    """Brute force: every shape with an offset agrees with real time arithmetic."""
    jerusalem = mongo_manager.TIMEZONE
    for change in ("2027-03-26T00:00:00+00:00", "2027-10-30T23:00:00+00:00"):
        change = datetime.fromisoformat(change)
        instants = [change + timedelta(minutes=5 * i) for i in range(-48, 48)]
        for shift in range(-90, 200, 25):
            now = change + timedelta(minutes=shift)
            start = now - timedelta(hours=1)
            expected = [i for i in instants if i >= start]
            for tz in (jerusalem, timezone.utc):
                got = await window([i.astimezone(tz).isoformat() for i in instants], "1", now.isoformat())
                assert [datetime.fromisoformat(t) for t in got] == expected
            # Without an offset nothing inside is ever hidden, and extras stay within the repeated hour.
            naive = [i.astimezone(jerusalem).replace(tzinfo=None).isoformat() for i in instants]
            got = await window(naive, "1", now.isoformat())
            needed = {n for n, i in zip(naive, instants) if i >= start}
            assert set(got) == needed


@pytest.mark.asyncio
async def test_date_range_is_whole_jerusalem_days(window):
    times = [
        "2026-12-31T23:59:59",
        "2027-01-01T00:00:00",
        "2027-01-01T01:30:00",
        "2027-01-02T23:59:59",
        "2027-01-02T23:59:59.500000",
        "2027-01-03T00:00:00",
        "2026-12-31T21:59:59+00:00",
        "2026-12-31T22:00:00+00:00",
        "2027-01-02T21:59:59+00:00",
        "2027-01-02T22:00:00+00:00",
        "2027-01-01T00:59:59+03:00",
        "2027-01-01T01:00:00+03:00",
        "2027-01-03T00:30:00+03:00",
    ]
    got = await window(times, "range:2027-01-01,2027-01-02")
    assert got == [times[i] for i in (1, 2, 3, 4, 7, 8, 11, 12)]


@pytest.mark.asyncio
async def test_open_ended_date_ranges(window):
    times = ["2026-12-31T23:59:59", "2027-01-01T00:00:00", "2027-01-02T00:00:00", None]
    assert await window(times, "range:2027-01-01,") == times[1:3]
    assert await window(times, "range:,2027-01-01") == times[:2]
    assert await window(times, "range:,") == times


@pytest.mark.asyncio
@pytest.mark.parametrize("change_day", ["2027-03-26", "2027-10-31"])
async def test_date_range_on_a_clock_change_day(window, change_day):
    day = datetime.fromisoformat(change_day)
    inside = [f"{change_day}T00:00:00", f"{change_day}T01:30:00", f"{change_day}T23:59:59"]
    before = (day - timedelta(seconds=1)).isoformat()
    after = (day + timedelta(days=1)).isoformat()
    assert await window([before, *inside, after], f"range:{change_day},{change_day}") == inside


@pytest.mark.asyncio
@pytest.mark.parametrize("hours", [None, "", "all", "abc", "range:2027-01-01"])
async def test_missing_or_malformed_filter_returns_everything(window, hours):
    times = ["2000-01-01T00:00:00", "2027-01-02T11:30:00"]
    assert await window(times, hours) == times


@pytest.mark.asyncio
@pytest.mark.parametrize("hours", [
    "range:x,y", "range:2027-01-01,x", "range:x,2027-01-03",
    "range:2027-01-01,20270-01-02",  # a date field with a mistyped year
])
async def test_range_with_an_unreadable_date_returns_nothing(window, hours):
    assert await window(["2000-01-01T00:00:00", "2027-01-02T11:30:00"], hours) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("separator", ["T", " "])
@pytest.mark.parametrize("zone,first,next_day", [
    ("", "2027-01-01 00:00", "2027-01-02 00:00"),
    ("+02:00", "2027-01-01 00:00", "2027-01-02 00:00"),
    ("+03:00", "2027-01-01 01:00", "2027-01-02 01:00"),
    ("Z", "2026-12-31 22:00", "2027-01-01 22:00"),
])
async def test_edges_hold_with_and_without_seconds(window, separator, zone, first, next_day):
    def spellings(minute):
        return [minute.replace(" ", separator) + tail + zone for tail in ("", ":00", ":00.250000")]

    def minute_before(minute):
        return (datetime.fromisoformat(minute) - timedelta(minutes=1)).isoformat(" ", timespec="minutes")

    inside = spellings(first) + spellings(minute_before(next_day))
    times = spellings(minute_before(first)) + inside + spellings(next_day)
    assert await window(times, "range:2027-01-01,2027-01-01") == inside


@pytest.mark.asyncio
async def test_extreme_dates_do_not_fail(window):
    # A date field sends years like 0002 while the year is being typed.
    times = ["2027-01-02T11:30:00"]
    assert await window(times, "range:0001-01-01,9999-12-31") == times
    assert await window(times, "range:,0002-01-01") == []
    assert await window(times, "range:9999-12-31,") == []


@pytest.mark.asyncio
async def test_pages_are_cut_after_the_exact_filter(window, monkeypatch):
    _freeze(monkeypatch, datetime.fromisoformat("2027-01-02T12:00:00+02:00"))
    manager = MongoManager.__new__(MongoManager)
    manager.collections = {"missiles": FakeCollection(
        ["2027-01-02T10:30:00"] * 5 + ["2027-01-02T11:10:00", "2027-01-02T11:20:00", "2027-01-02T11:30:00"]
    )}
    rows, has_more = await manager.get_history_page("missiles", limit=2, hours="1")
    assert ([r["id"] for r in rows], has_more) == (["7", "6"], True)
    rows, has_more = await manager.get_history_page("missiles", limit=2, hours="1", offset=2)
    assert ([r["id"] for r in rows], has_more) == (["5"], False)


def test_query_keeps_a_plain_range_an_index_can_use():
    now = datetime.fromisoformat("2027-01-02T12:00:00+02:00")
    manager = MongoManager.__new__(MongoManager)
    assert manager._history_time_query("1", now=now)["time"] == {"$gte": "2027-01-01 21:00"}
    both = manager._history_time_query("range:2027-01-01,2027-01-02")["time"]
    assert both == {"$gte": "2026-12-31 10:00", "$lt": "2027-01-03T12:00"}
    assert "$expr" not in str(both)
