"""The sun's times, against published ones."""

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from mycodo.sun import HORIZON, Place, sun

# From the U.S. Naval Observatory (the first) and timeanddate.com: the times as they print them, on that place's clock
PUBLISHED = [
    ("Greenwich in June", 51.48, 0.0, date(2026, 6, 21), "UTC", "03:43", "12:02", "20:21"),
    ("Greenwich in December", 51.48, 0.0, date(2026, 12, 21), "Europe/London", "08:03", "11:58", "15:53"),
    ("Quito at the equinox", -0.22, -78.51, date(2026, 3, 20), "America/Guayaquil", "06:18", "12:21", "18:24"),
    ("Sydney in January", -33.87, 151.21, date(2026, 1, 15), "Australia/Sydney", "05:59", "13:04", "20:08"),
    ("New York in September", 40.71, -74.01, date(2026, 9, 10), "America/New_York", "06:31", "12:52", "19:13"),
    ("Wellington in February", -41.29, 174.78, date(2026, 2, 14), "Pacific/Auckland", "06:42", "13:35", "20:26"),
    # Its sunset is after midnight
    ("Fairbanks in June", 64.84, -147.72, date(2026, 6, 21), "America/Anchorage", "02:57", "13:52", "00:47"),
    ("Reykjavik in June", 64.15, -21.94, date(2026, 6, 21), "Atlantic/Reykjavik", "02:55", "13:29", "00:03"),
]


@pytest.mark.parametrize("where", PUBLISHED, ids=lambda one: one[0])
def test_as_published(where):
    _, latitude, longitude, day, zone, *times = where
    found = sun(Place(latitude, longitude), day, ZoneInfo(zone))
    for moment, printed in zip((found.rise, found.noon, found.set), times, strict=True):
        local = moment.astimezone(ZoneInfo(zone))
        hour, minute = map(int, printed.split(":"))
        off = timedelta(hours=local.hour - hour, minutes=local.minute - minute, seconds=local.second)
        assert abs(off) <= timedelta(seconds=120), f"{local:%H:%M:%S}, and published is {printed}"
    assert found.rise < found.noon < found.set
    assert found.noon.astimezone(ZoneInfo(zone)).date() == day


def test_where_it_doesnt_set_or_doesnt_rise():
    tromso, oslo = Place(69.65, 18.96), ZoneInfo("Europe/Oslo")
    june, december = sun(tromso, date(2026, 6, 21), oslo), sun(tromso, date(2026, 12, 21), oslo)
    assert (june.rise, june.set, june.up) == (None, None, True)
    assert (december.rise, december.set, december.up) == (None, None, False)
    assert sun(Place(-90, 0), date(2026, 12, 21), UTC).up and not sun(Place(90, 0), date(2026, 12, 21), UTC).up


@pytest.mark.parametrize("longitude", [-180, -179, -90, 0, 90, 174.78, 180])
@pytest.mark.parametrize("latitude", [-66, 0, 52])
def test_each_day_has_one_noon_whatever_the_zone(latitude, longitude):
    # Also with the clock set to UTC half around the world from Greenwich
    days = [sun(Place(latitude, longitude), date(2026, 1, 1) + timedelta(days=day), UTC) for day in range(366)]
    for one, after in zip(days, days[1:], strict=False):
        assert timedelta(hours=23, minutes=58) < after.noon - one.noon < timedelta(hours=24, minutes=2)
        assert one.rise is None or one.rise < one.noon < one.set


def test_the_day_is_the_one_of_the_zones_calendar():
    # The evening of the 20th in New York is the 21st in UTC
    found = sun(Place(40.71, -74.01), date(2026, 6, 20), ZoneInfo("America/New_York"))
    assert found.set.astimezone(UTC).date() == date(2026, 6, 21) and found.noon.date() == date(2026, 6, 20)


@pytest.mark.parametrize("place", [(90.1, 0), (-91, 0), (0, 180.5), (0, -181), (float("nan"), 0), (0, float("inf"))])
def test_no_place(place):
    with pytest.raises(ValueError):
        Place(*place)


def test_a_moment_is_in_utc():
    assert isinstance(sun(Place(0, 0), date(2026, 1, 1), UTC).noon, datetime)
    assert sun(Place(0, 0), date(2026, 1, 1), ZoneInfo("Asia/Tokyo")).noon.tzinfo is UTC


def test_dawn_and_dusk_as_published():
    # timeanddate.com, for Greenwich on 2026-12-21, on the clock there
    printed = {96: ("07:22", "16:33"), 102: ("06:39", "17:16"), 108: ("05:58", "17:57")}
    for zenith, times in printed.items():
        found = sun(Place(51.48, 0.0), date(2026, 12, 21), UTC, zenith)
        for moment, said in zip((found.rise, found.set), times, strict=True):
            exact = datetime.fromisoformat(f"2026-12-21T{said}:00+00:00")
            assert abs(moment - exact) <= timedelta(seconds=120), f"{moment:%H:%M:%S}, and published is {said}"


def test_dawn_and_dusk_are_further_out():
    greenwich, day = Place(51.48, 0.0), date(2026, 12, 21)
    each = [sun(greenwich, day, UTC, zenith) for zenith in (84, HORIZON, 96, 102, 108)]
    for higher, lower in zip(each, each[1:], strict=False):
        assert lower.rise < higher.rise < higher.noon == lower.noon < higher.set < lower.set
    # The sun is as low as that at each: nothing but the angle differs. In June it doesn't get dark there
    june = date(2026, 6, 21)
    assert sun(greenwich, june, UTC, 102).set is not None
    never = sun(greenwich, june, UTC, 108)
    assert (never.rise, never.set, never.up) == (None, None, True)
    # And it's never straight above
    assert not sun(greenwich, june, UTC, 20).up and sun(greenwich, june, UTC, 20).rise is None
    for wrong in (-1, 180.5, float("nan")):
        with pytest.raises(ValueError, match="zenith"):
            sun(greenwich, day, UTC, wrong)
