"""At Set Times: when it runs its Actions, by the clock and by the sun, and what a restart or a set clock does."""

from datetime import UTC, date, datetime, timedelta
from datetime import time as time_of_day
from zoneinfo import ZoneInfo

import pytest

from mycodo import zone
from mycodo.builtin.functions import at_time
from mycodo.module import ModuleError
from mycodo.module.testing import FakeContext, create
from mycodo.registry import InvalidOptions
from mycodo.registry.options import missing_required
from mycodo.sun import Place, sun

BERLIN = ZoneInfo("Europe/Berlin")
# A Tuesday
NOON = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)
EIGHT = {"at": "time", "time": "08:00"}
SIX = {"at": "time", "time": "18:00"}
GREENWICH = {"latitude": 51.48, "longitude": 0.0}
SUNSET = {"at": "sunset", "minutes": -30} | GREENWICH


def at_the_sun(at="sunset", latitude=51.48, longitude=0.0, **more):
    return {"at": at, "latitude": latitude, "longitude": longitude} | more


def next_of(context):
    return context.shown.partition(". The sun today")[0]


class Played:
    def __init__(self, monkeypatch):
        self.now, self.zone = NOON, ZoneInfo("UTC")
        # Goes on as time passes, and not when the clock is set: a test that sets now sets the clock
        self.seconds = 0.0
        played = self

        class Now(datetime):
            @classmethod
            def now(cls, tz=None):
                return played.now.astimezone(tz)

        monkeypatch.setattr(at_time, "datetime", Now)
        for module in (at_time, zone):
            monkeypatch.setattr(module, "system_zone", lambda: played.zone)
        monkeypatch.setattr(at_time, "monotonic", lambda: played.seconds)

    def passes(self, time):
        self.now += time
        self.seconds += time.total_seconds()


@pytest.fixture
def played(monkeypatch):
    return Played(monkeypatch)


def made(*times, context=None, **options):
    context = context or FakeContext()
    function = create(at_time.AtTime, {"times": list(times)} | options, context)
    at_time.AtTime.validate(function.options)
    function.setup()
    return function, context


def started_again(context):
    after = FakeContext()
    after.run_state = dict(context.run_state)
    return after


def run_until(function, context, played, end):
    """Run it whenever it asks to be. Returns the moments its Actions ran at."""
    ran = []
    while True:
        before = len(context.actions_run)
        function.run()
        ran += [played.now] * (len(context.actions_run) - before)
        ahead = timedelta(seconds=context.again)
        assert timedelta() < ahead <= timedelta(hours=1)
        if played.now + ahead > end:
            return ran
        played.passes(ahead)


def test_a_day_too_far_away_for_the_sun_is_said(played):
    function, _ = made(EIGHT)
    # Which day that is depends on the zone
    played.zone = ZoneInfo("America/New_York")
    with pytest.raises(ModuleError, match="that far away"):
        function.sun(date.max, 0, -180)


def test_what_it_shows_is_of_today_from_midnight_on(played):
    played.zone = BERLIN
    # Berlin's midnight is at 23:00 UTC
    played.now = NOON.replace(hour=22, minute=40)
    function, context = made(EIGHT, at_the_sun("sunrise", 69.65, 18.96))
    function.run()
    assert next_of(context) == "Next: tomorrow at 08:00" and context.again == 20 * 60
    played.passes(timedelta(minutes=20))
    function.run()
    assert next_of(context) == "Next: today at 08:00" and context.again == 3600


def test_it_runs_its_actions_at_each_time_every_day(played):
    function, context = made(EIGHT, SIX)
    ran = run_until(function, context, played, NOON + timedelta(days=2))
    assert ran == [
        NOON.replace(hour=18),
        *(NOON.replace(day=30, hour=hour) for hour in (8, 18)),
        NOON.replace(day=31, hour=8),
    ]
    assert context.shown == "Ran its Actions for 08:00. Next: today at 18:00"
    assert context.actions_run[0]["message"] == "18:00"


def test_a_time_before_it_was_activated_isnt_made_up_for(played):
    played.now = NOON.replace(hour=8, minute=1)
    function, context = made(EIGHT)
    function.run()
    assert not context.actions_run and context.shown == "Next: tomorrow at 08:00"


def test_on_the_chosen_days_only(played):
    function, context = made(EIGHT, days=["saturday", "sunday"])
    function.run()
    assert context.shown == "Next: Saturday, 2027-01-02 at 08:00"
    ran = run_until(function, context, played, NOON + timedelta(days=9))
    assert [one.strftime("%A") for one in ran] == ["Saturday", "Sunday"]


def test_before_and_after_the_sun(played):
    greenwich = Place(51.48, 0.0)
    function, context = made(SUNSET, at_the_sun("sunrise", minutes=45))
    ran = run_until(function, context, played, NOON + timedelta(days=1))
    assert ran == [
        sun(greenwich, NOON.date(), UTC).set - timedelta(minutes=30),
        sun(greenwich, NOON.date() + timedelta(days=1), UTC).rise + timedelta(minutes=45),
    ]
    assert [one["message"] for one in context.actions_run] == ["30 min before sunset", "45 min after sunrise"]
    assert context.shown.endswith("Next: today at 15:29 (30 min before sunset). The sun today: up 08:05, down 15:59")


def test_a_sunset_belongs_to_its_day_also_past_midnight(played):
    # In Reykjavik in June the sun sets after midnight. Sunday's, on Monday at 0:03
    played.now = datetime(2026, 6, 21, 12, tzinfo=UTC)
    function, context = made(at_the_sun("sunset", 64.15, -21.94), days=["sunday"])
    (ran,) = run_until(function, context, played, played.now + timedelta(days=3))
    assert (ran.date().isoformat(), ran.hour) == ("2026-06-22", 0)


def test_an_earlier_time_of_the_next_day_comes_first(played):
    # 12 hours before Wednesday's sunrise is Tuesday evening, before 23:59
    function, context = made(at_the_sun("sunrise", minutes=-720), {"at": "time", "time": "23:59"})
    function.run()
    assert next_of(context) == "Next: today at 20:05 (720 min before sunrise)"


def test_where_the_sun_doesnt_rise_for_weeks(played):
    tromso = at_the_sun("sunrise", 69.65, 18.96)
    function, context = made(tromso)
    function.run()
    assert "2027-01-" in context.shown and context.shown.endswith("The sun today: not up")
    # The other times go on
    function, context = made(tromso, SIX)
    function.run()
    assert next_of(context) == "Next: today at 18:00"
    # Where the sun is up all summer it doesn't set, and never at the pole
    played.now = datetime(2026, 6, 21, 12, tzinfo=UTC)
    function, context = made(at_the_sun("sunset", 90, 0, zenith="own", zenith_angle=10))
    function.run()
    assert context.shown == "No time to come. The sun today: up all day" and context.again == 3600


def test_the_suns_of_two_places_at_the_same_time(played):
    """Two light schedules, each by the sun of its own place."""
    tokyo = at_the_sun("sunset", 35.68, 139.77)
    here, there = made(at_the_sun()), made(tokyo)
    for (function, context), place in ((here, Place(51.48, 0.0)), (there, Place(35.68, 139.77))):
        played.now = NOON
        (ran,) = run_until(function, context, played, NOON + timedelta(hours=23))
        assert ran in [sun(place, NOON.date() + timedelta(days=days), UTC).set for days in (0, 1)]
    # At one moment each, on the clock here: 15:59 and, the next morning, 7:36
    assert here[1].run_state["after"][:16] == "2026-12-29T15:58"
    assert there[1].run_state["after"][:16] == "2026-12-30T07:36"
    # And both in one Function
    played.now = NOON
    function, context = made(at_the_sun(), tokyo)
    ran = run_until(function, context, played, NOON + timedelta(hours=23))
    assert [f"{one:%H:%M}" for one in ran] == ["15:58", "07:36"]
    assert context.shown.count("up ") == 2 and context.shown.count("; ") == 1


@pytest.mark.parametrize(
    ("day", "days", "as_on"),
    [("2026-12-29", 182, "2027-06-29"), ("2026-06-10", -10, "2026-05-31"), ("2026-03-28", 2, "2026-03-30")],
)
@pytest.mark.parametrize(
    "place", [(51.48, 0.0), (-33.87, 151.21), (40.71, -74.01), (64.15, -21.94), (0, 180), (0, -180)]
)
def test_the_sun_of_another_day_of_the_year(played, day, days, as_on, place):
    # A clock that changes between the two days changes nothing: the sun doesn't go by it
    played.zone = BERLIN
    played.now = datetime.fromisoformat(f"{day}T00:00:00+00:00")
    function, context = made(at_the_sun("sunset", *place, days=days))
    today, there = played.now.date(), datetime.fromisoformat(as_on).date()
    ((when, what),) = function._on(today)
    other = sun(Place(*place), there, BERLIN)
    # As long after noon as on that day, and at the same time of day in UTC
    assert abs(when - (other.set - timedelta(days=days))) <= timedelta(days=1)
    assert when.time() == other.set.time()
    assert timedelta() < when - sun(Place(*place), today, BERLIN).noon < timedelta(hours=13)
    assert what == f"sunset, as {abs(days)} days {'earlier' if days < 0 else 'later'}"
    # Each day has one, a day after the last
    many = [function._on(today + timedelta(days=n))[0][0] for n in range(4)]
    assert all(
        timedelta(hours=23, minutes=50) < b - a < timedelta(hours=24, minutes=10)
        for a, b in zip(many, many[1:], strict=False)
    )


@pytest.mark.parametrize(
    ("chosen", "at", "zenith", "called"),
    [
        ({}, "sunset", 90.833, "sunset"),
        ({"zenith": "civil"}, "sunset", 96, "civil dusk"),
        ({"zenith": "nautical"}, "sunrise", 102, "nautical dawn"),
        ({"zenith": "astronomical", "minutes": 5}, "sunset", 108, "5 min after astronomical dusk"),
        ({"zenith": "own", "zenith_angle": 84, "days": 1}, "sunrise", 84, "sunrise at a zenith of 84°, as 1 day later"),
    ],
)
def test_the_zenith_that_counts(played, chosen, at, zenith, called):
    function, context = made(at_the_sun(at, **chosen))
    ((when, what),) = function._on(NOON.date())
    found = sun(Place(51.48, 0.0), NOON.date() + timedelta(days=chosen.get("days", 0)), UTC, zenith)
    expected = (found.rise if at == "sunrise" else found.set) + timedelta(minutes=chosen.get("minutes", 0))
    assert what == called and when == expected - timedelta(days=chosen.get("days", 0))


@pytest.mark.parametrize(("off", "runs"), [(1, True), (299, True), (301, False), (3 * 86400 - 60, False)])
def test_one_that_came_while_mycodo_was_off(played, off, runs):
    function, context = made(SIX)
    function.run()
    # Off from noon on
    played.now = NOON.replace(hour=18) + timedelta(seconds=off)
    after, context = made(SIX, context=started_again(context))
    after.run()
    assert bool(context.actions_run) == runs
    assert ("Left out 18:00" in context.shown) != runs
    after.run()
    assert len(context.actions_run) == runs


def test_with_0_one_that_was_missed_is_left_out_and_one_on_time_isnt(played):
    function, context = made(SIX, missed=0)
    function.run()
    played.now = NOON.replace(hour=18, second=30)
    after, context = made(SIX, context=started_again(context), missed=0)
    after.run()
    assert not context.actions_run
    # A little late, as every run is
    played.now = NOON.replace(day=30, hour=18, microsecond=300_000)
    after.run()
    assert len(context.actions_run) == 1


def test_a_restart_right_after_it_ran_doesnt_run_it_again(played):
    function, context = made(SIX)
    function.run()
    played.now = NOON.replace(hour=18, second=1)
    function.run()
    assert len(context.actions_run) == 1
    after, context = made(SIX, context=started_again(context))
    after.run()
    assert not context.actions_run


def test_other_times_dont_count_before_they_were_saved(played):
    function, context = made({"at": "time", "time": "23:00"})
    function.run()
    # At 18:01 its time is set to 18:00
    played.now = NOON.replace(hour=18, minute=1)
    after, context = made(SIX, context=started_again(context))
    after.run()
    assert not context.actions_run and context.shown == "Next: tomorrow at 18:00"


def test_a_clock_thats_set_back_a_little_doesnt_run_it_twice(played):
    function, context = made(SIX)
    function.run()
    played.now = NOON.replace(hour=18)
    function.run()
    played.now -= timedelta(minutes=20)
    function.run()
    assert context.shown.endswith("Next: tomorrow at 18:00") or context.shown.endswith("Next: today at 18:00")
    played.now = NOON.replace(hour=18, second=1)
    function.run()
    assert len(context.actions_run) == 1


def test_a_clock_that_was_far_ahead_doesnt_hold_it_up(played):
    # Activated with a clock three weeks ahead, and then set right
    played.now = NOON + timedelta(days=21)
    function, context = made(SIX, wait_for_clock=False)
    function.run()
    played.now = NOON
    assert run_until(function, context, played, NOON + timedelta(hours=7)) == [NOON.replace(hour=18)]
    # Half an hour ahead: what comes in that half hour isn't left out
    played.now = NOON.replace(hour=18, minute=20)
    function, context = made(SIX)
    function.run()
    played.now = NOON.replace(hour=17, minute=50)
    function.run()
    played.now = NOON.replace(hour=18)
    function.run()
    assert len(context.actions_run) == 1


def test_a_clock_thats_set_ahead_over_a_time_leaves_it_out(played):
    function, context = made(SIX)
    function.run()
    played.now = NOON.replace(hour=20)
    function.run()
    assert not context.actions_run and "Left out 18:00" in context.shown


def test_a_clock_thats_set_ahead_by_mistake_and_back_doesnt_cost_a_time(played):
    function, context = made(SIX)
    played.now = NOON.replace(hour=17, minute=50)
    function.run()
    played.now = NOON.replace(hour=19, minute=5)
    function.run()
    assert "Left out 18:00" in context.shown
    played.now = NOON.replace(hour=17, minute=55)
    function.run()
    assert context.shown.endswith("Next: today at 18:00")
    played.now = NOON.replace(hour=18)
    function.run()
    assert len(context.actions_run) == 1


def test_a_wrong_clock_at_the_start_doesnt_run_a_time_again(played):
    played.now = NOON.replace(hour=7)
    function, context = made(EIGHT, missed=43200, wait_for_clock=False)
    function.run()
    played.now = NOON.replace(hour=8)
    function.run()
    assert len(context.actions_run) == 1
    # Started at noon with a clock that says 3:00, and set right a minute later
    context = started_again(context)
    context.clock_right = False
    function, context = made(EIGHT, context=context, missed=43200, wait_for_clock=False)
    played.now = NOON.replace(hour=3)
    function.run()
    assert context.shown == "Next: today at 08:00"
    played.now, context.clock_right = NOON.replace(minute=1), True
    function.run()
    assert not context.actions_run and context.shown == "Next: tomorrow at 08:00"


@pytest.mark.parametrize("fed", [True, False], ids=["fed that morning", "just activated"])
def test_a_clock_thats_set_by_hand_before_its_said_to_be_right(played, fed):
    context = FakeContext()
    if fed:
        played.now = NOON.replace(hour=7)
        function, context = made(EIGHT, SIX, missed=43200, wait_for_clock=False)
        function.run()
        played.now = NOON.replace(hour=8)
        function.run()
        assert len(context.actions_run) == 1
        context = started_again(context)
    context.clock_right = False
    function, context = made(EIGHT, SIX, context=context, missed=43200, wait_for_clock=False)
    played.now = NOON.replace(hour=3)
    function.run()
    # The daemon sees the clock jump and runs it at once, before "The clock is right" is pressed
    played.now = NOON
    function.run()
    played.passes(timedelta(minutes=1))
    function.run()
    assert not context.actions_run
    context.clock_right = True
    function.run()
    assert not context.actions_run and context.shown == "Next: today at 18:00"
    assert run_until(function, context, played, NOON.replace(hour=20)) == [NOON.replace(hour=18)]


def test_with_a_clock_that_never_is_right_its_times_come_by_it(played):
    function, context = made(EIGHT, wait_for_clock=False)
    function.run()
    context = started_again(context)
    context.clock_right = False
    function, context = made(EIGHT, context=context, wait_for_clock=False)
    played.now = NOON.replace(day=20, hour=3)
    assert run_until(function, context, played, NOON.replace(day=21)) == [
        NOON.replace(day=20, hour=8),
        NOON.replace(day=21, hour=8),
    ]


def test_one_that_was_missed_still_runs_once_the_clock_is_right(played):
    function, context = made(SIX, wait_for_clock=False)
    function.run()
    # Off from noon to 18:02, and it starts with the time from before, or one far ahead
    for wrong in (NOON.replace(minute=1), NOON.replace(hour=9), NOON + timedelta(days=30)):
        after = started_again(context)
        after.clock_right = False
        function, after = made(SIX, context=after, wait_for_clock=False)
        played.now = wrong
        function.run()
        assert not after.actions_run
        played.now, after.clock_right = NOON.replace(hour=18, minute=2), True
        function.run()
        assert len(after.actions_run) == 1


def test_activated_with_a_clock_thats_behind_makes_up_for_nothing(played):
    context = FakeContext()
    context.clock_right = False
    function, context = made(EIGHT, SIX, context=context, missed=43200, wait_for_clock=False)
    played.now = NOON.replace(hour=3)
    function.run()
    played.now, context.clock_right = NOON, True
    function.run()
    assert not context.actions_run
    # Right just as a time comes: that one isn't lost, and doesn't come twice
    context.clock_right = False
    function, context = made(EIGHT, SIX, context=FakeContext(), wait_for_clock=False)
    context.clock_right = False
    function.run()
    played.now, context.clock_right = NOON.replace(hour=18, microsecond=200_000), True
    function.run()
    function.run()
    assert len(context.actions_run) == 1


@pytest.mark.parametrize(
    "other",
    [
        {"latitude": 59.33, "longitude": 18.07},
        {"longitude": 0.5},
        {"days": 20},
        {"minutes": -30},
        {"zenith": "own", "zenith_angle": 80},
    ],
)
def test_another_place_or_moment_makes_up_for_nothing(played, other):
    function, context = made(at_the_sun(), SIX, missed=43200)
    function.run()
    # Saved in the evening, before that day's 18:00: the sunset was at 15:59 at the latest
    played.now = NOON.replace(hour=17)
    context = started_again(context)
    function, context = made(at_the_sun() | other, SIX, context=context, missed=43200)
    function.run()
    assert not context.actions_run and next_of(context) == "Next: today at 18:00"
    # The same ones again, and it's made up for
    played.now = NOON.replace(hour=19)
    context = started_again(context)
    function, context = made(at_the_sun() | other, SIX, context=context, missed=43200)
    function.run()
    assert len(context.actions_run) == 1


def test_numbers_that_were_emptied_are_0(played):
    function, context = made(SIX, at_the_sun(minutes=None, days=None), missed=None)
    ran = run_until(function, context, played, NOON.replace(hour=18))
    assert ran == [sun(Place(51.48, 0.0), NOON.date(), UTC).set, NOON.replace(hour=18)]
    assert context.actions_run[0]["message"] == "Sunset"
    with pytest.raises(ModuleError, match="twice"):
        made(at_the_sun(minutes=None), at_the_sun(minutes=0, days=0))


def test_where_the_clocks_change(played):
    played.zone = BERLIN
    half_past_two = {"at": "time", "time": "02:30"}
    # 2:30 doesn't exist on this day: it runs as the clocks jump from 2:00 to 3:00
    played.now = datetime(2026, 3, 28, 12, tzinfo=UTC)
    function, context = made(half_past_two)
    assert run_until(function, context, played, played.now + timedelta(days=1)) == [
        datetime(2026, 3, 29, 1, tzinfo=UTC)
    ]
    # And here it comes twice: once
    played.now = datetime(2026, 10, 24, 12, tzinfo=UTC)
    function, context = made(half_past_two)
    ran = run_until(function, context, played, played.now + timedelta(days=1))
    assert ran == [datetime(2026, 10, 25, 0, 30, tzinfo=UTC)]


def test_actions_that_still_run_are_said(played):
    function, context = made(SIX)
    function.run()
    context.actions_start = False
    played.now = NOON.replace(hour=18)
    function.run()
    assert context.shown.startswith("Its Actions still ran at 18:00: left out")


def test_its_options():
    with pytest.raises(ModuleError, match="day"):
        made(EIGHT, days=[])
    with pytest.raises(ModuleError, match="twice"):
        made(EIGHT, SIX, EIGHT)
    with pytest.raises(ModuleError, match="twice"):
        made(SUNSET, SUNSET)
    made(SUNSET, at_the_sun(minutes=30), at_the_sun("sunrise", minutes=30), at_the_sun(minutes=-30, zenith="civil"))
    made(SUNSET, SUNSET | {"longitude": 0.1}, SUNSET | {"days": 1})
    with pytest.raises(ModuleError, match="twice"):
        # Another name for the same moment
        made(at_the_sun(zenith="civil"), at_the_sun(zenith="own", zenith_angle=96))
    for wrong in (
        at_the_sun(minutes=721),
        at_the_sun(days=367),
        at_the_sun(latitude=90.1),
        at_the_sun(longitude=-181),
        at_the_sun(zenith="own", zenith_angle=181),
    ):
        with pytest.raises(InvalidOptions):
            made(wrong)
    # What isn't filled in yet can be saved, and is asked for when it's activated
    for unfinished, asked in (
        ({"at": "sunset", "zenith": "normal"}, ["times.0.latitude", "times.0.longitude"]),
        (at_the_sun(longitude=None, zenith="civil"), ["times.0.longitude"]),
        (at_the_sun(zenith=None), ["times.0.zenith"]),
        (at_the_sun(zenith="own", zenith_angle=None), ["times.0.zenith_angle"]),
        (EIGHT, []),
    ):
        context = FakeContext()
        function = create(at_time.AtTime, {"times": [unfinished, SIX]}, context)
        at_time.AtTime.validate(function.options)
        assert missing_required(at_time.MODULE["options"], {"times": [unfinished, SIX], "days": ["monday"]}) == asked
    function, _ = made(EIGHT)
    assert function.options.times[0].time == time_of_day(8) and len(function.options.days) == 7
