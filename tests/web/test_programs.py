"""What the widgets of a program show: its steps, what's to do, when it ends, and its drawing."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from mycodo import methods as calc
from mycodo.measurements import MemoryStore, Point, StoreError
from mycodo.methods import Measured
from mycodo.registry import Registry
from mycodo.services import DeviceService, MethodService, Places
from mycodo.web import graphs, programs

from .test_devices import GAUGE

BEGAN = datetime(2026, 3, 1, 8, tzinfo=UTC)
MASH = [
    {"name": "Heat", "length": 0, "value": 68, "counts": "near"},
    {"name": "Mash in", "length": 0, "value": 66, "ends": "user"},
    {
        "name": "Mash",
        "length": 3600,
        "value": 66,
        "counts": "near",
        "tasks": [{"text": "Stir", "after": 0, "of": "begin"}, {"text": "Check the pH", "after": 900, "of": "begin"}],
    },
    {
        "name": "Boil",
        "length": 1800,
        "value": 98,
        "tasks": [{"text": "Aroma hops", "after": 600, "of": "end"}, {"text": "Chiller", "of": "end", "waits": True}],
    },
]
PLAIN = [
    {"name": "Warm up", "length": 600, "value": 50, "does": "line"},
    {"name": "Hold", "length": 1200, "value": 60},
    {"name": "Cool", "length": 600, "value": 20},
]


@pytest.fixture
def registry(write_module):
    registry = Registry.with_builtin()
    registry.add_file(write_module(GAUGE, "gauge.py"))
    return registry


@pytest.fixture
def devices(database, registry):
    return DeviceService(database, registry)


@pytest.fixture
def methods(database, registry):
    return MethodService(database, registry)


class Run:
    """A run of a program, at some seconds after it began."""

    def __init__(self, database, registry, devices, methods, rows, options=None, **settings):
        self.registry, self.devices = registry, devices
        made = methods.add("program", "Brew", {"kind": "temperature", "unit": "celsius", **settings})
        self.info = methods.set_rows(made.id, rows)
        self.program, _ = methods.built(made.id)
        self.device = devices.add("function", "run_program", name="Brewing")
        self.kettle = devices.add("input", "gauge", name="Kettle").measurements[0]
        options = {"program": {"method": made.id}} | (options or {})
        if any(row.get("counts") == "near" for row in rows):
            options["measurement"] = {"measurement": self.kettle.id}
        self.device = devices.update(self.device.id, options=options, enabled=True)
        self.places = Places(database, registry, methods, now=lambda: self.now)
        self.record, self.now, self.store = calc.begin(BEGAN), BEGAN, MemoryStore()

    def tell(self, seconds, measured=None):
        """It was told what's measured this many seconds after it began."""
        at = BEGAN + timedelta(seconds=seconds)
        passed = (at - self.now).total_seconds()
        was = Measured(measured, at.timestamp()) if measured is not None else None
        if isinstance(measured, dict):
            was = {which: Measured(value, at.timestamp()) for which, value in measured.items()}
        self.record, self.now = calc.told(self.program, self.record, at, was, passed).record, at

    def does(self, command, *args):
        self.record = command(self.program, self.record, *args, self.now).record

    def at(self, seconds=None):
        if seconds is not None:
            self.now = BEGAN + timedelta(seconds=seconds)
        kept = {"method": self.info.id, "start": BEGAN.isoformat(), "record": self.record.plain()}
        return self.places.run_now(self.device.id, kept)

    def shown(self, seconds=None):
        return programs.shown(self.registry.units, self.at(seconds), self.info)

    def drawn(self, options=None, asked=None, width=1000, store=None, seconds=None, why=""):
        known = graphs.measured_by_id(self.devices.all())
        args = (self.registry.units, known, self.device, self.at(seconds), self.info, options or {}, asked, width, why)
        return asyncio.run(programs.drawn(store or self.store, *args))

    def wrote(self, channel, *values):
        measurement = next(one for one in self.device.measurements if one.channel == channel)
        points = [Point(measurement.id, BEGAN + timedelta(seconds=at), value) for at, value in values]
        asyncio.run(self.store.write(points))


@pytest.fixture
def run(database, registry, devices, methods):
    return lambda rows, **settings: Run(database, registry, devices, methods, rows, **settings)


def ms(seconds):
    return round((BEGAN + timedelta(seconds=seconds)).timestamp() * 1000)


def after(moment):
    return (moment - BEGAN).total_seconds()


def test_a_plain_program_says_what_it_does_and_when_it_ends(run):
    found = run(PLAIN).shown(900)
    assert (found.state, found.step, found.value, found.left, found.next) == (
        "running",
        "Hold",
        "60 °C",
        "15 min",
        "Cool",
    )
    assert after(found.ends) == 2400 and found.ends_in == "25 min" and not found.earliest and not found.has_tasks
    assert [(one.state, one.value, one.lasts, one.at_least) for one in found.steps] == [
        ("over", "50 to 60 °C", "10 min", False),
        ("now", "60 °C", "20 min", False),
        ("", "20 °C", "10 min", False),
    ]
    assert found.steps[1].part == 25 and found.steps[0].part is None
    over = run(PLAIN).shown(3000)
    assert over.state == "finished" and {one.state for one in over.steps} == {"over"} and over.ends is None


def test_a_step_that_waits_says_for_what_and_the_rest_is_at_the_earliest(run):
    brew = run(MASH)
    brew.tell(300, 40)
    found = brew.shown()
    assert (found.step, found.why, found.left, found.next) == ("Heat", "until it's at 68 °C", "", "Mash in")
    assert found.earliest and after(found.ends) == 300 + 3600 + 1800
    assert [one.lasts for one in found.steps] == ["until it's reached", 'until "Next step"', "1 h", "30 min"]
    assert [one.until for one in found.steps] == [True, True, False, False]
    assert [one.at_least for one in found.steps] == [False, False, True, True]
    # What's to do later, with about when. The first of the mash has no time: nobody knows when that begins
    assert [(one.text, one.left, one.step) for one in found.later] == [
        ("Stir", "", "Mash"),
        ("Check the pH", "15 min", "Mash"),
        ("Aroma hops", "1 h 20 min", "Boil"),
        ("Chiller", "1 h 30 min", "Boil"),
    ]
    brew.tell(360, 68)
    found = brew.shown()
    assert (found.step, found.why, found.waits_for_you) == ("Mash in", 'waits for "Next step"', True)
    assert found.steps[0].state == "over" and found.steps[0].lasts == ""


def test_what_is_to_do_is_due_then_done_or_missed(run):
    brew = run(MASH)
    brew.tell(1, 68)
    brew.does(calc.next_step)
    brew.tell(2, 66)
    brew.tell(62, 66)
    found = brew.shown()
    assert [one.text for one in found.due] == ["Stir"] and found.later[0].text == "Check the pH" and found.later[0].here
    assert found.later[0].left == "14 min"
    brew.does(calc.done, found.due[0].id)
    found = brew.shown()
    assert not found.due and [one.text for one in found.done] == ["Stir"]


def test_what_it_waits_for_isnt_said_in_place_of_something_else_to_do(run):
    tasks = [{"text": "Hops", "after": 0}, {"text": "Lid off", "after": 0, "of": "end", "waits": True}]
    brew = run([{"name": "Boil", "length": 600, "value": 98, "tasks": tasks}, {"name": "Cool", "value": 20}])
    found = brew.shown(700)
    assert found.why == 'waits until "Lid off" is done' and found.needed.task == "Hops" and not found.waits_on
    brew.does(calc.done, next(one.id for one in found.due if one.text == "Hops"))
    found = brew.shown(701)
    assert found.needed.task == "Lid off" and found.waits_on == '"Lid off"'


def needed(found):
    one = found.needed
    if one is None:
        return "not any more" if found.not_needed else None
    return one.task or ("next" if one.next_step else "attended"), one.step, one.left, one.earliest


def test_when_somebody_is_needed_next(run):
    lid = {"text": "Lid off", "after": 300}
    rows = [
        {"name": "Fill", "length": 600, "value": 20},
        {"name": "Boil", "length": 1200, "value": 98, "tasks": [lid]},
        {"name": "Drain", "length": 600, "value": None, "attended": True},
        {"name": "Clean", "length": 0, "value": None, "ends": "user"},
        {"name": "Rest", "length": 600, "value": None},
    ]
    brew = run(rows)
    assert needed(brew.shown(60)) == ("Lid off", "Boil", "14 min", False)
    assert needed(brew.shown(700)) == ("Lid off", "Boil", "4 min", False)
    assert needed(brew.shown(901)) == ("Lid off", "Boil", "", False)
    brew.does(calc.done, brew.shown().due[0].id)
    assert needed(brew.shown(1200)) == ("attended", "Drain", "10 min", False)
    assert needed(brew.shown(1801)) == ("attended", "Drain", "", False)
    assert needed(brew.shown(2401)) == ("next", "Clean", "", False)
    brew.does(calc.next_step)
    assert needed(brew.shown(2500)) == "not any more"
    # While it stands somebody is needed for that, which is said already
    brew.does(calc.freeze)
    assert needed(brew.shown(2600)) is None


def test_its_at_the_earliest_where_something_before_it_waits(run):
    hops = {"text": "Hops", "after": 300}
    heats = {"name": "Boil", "length": 1200, "value": 98, "counts": "near", "tasks": [hops]}
    brew = run([{"name": "Mash", "length": 600, "value": 66}, heats])
    # Its time is counted once the kettle boils
    assert needed(brew.shown(60)) == ("Hops", "Boil", "14 min", True)
    assert needed(run(PLAIN).shown(60)) == "not any more"
    assert (
        needed(run([{"name": "Feed", "length": 600, "value": None, "tasks": [hops]}], repeat="forever").shown(400))[0]
        == "Hops"
    )


def test_what_would_come_after_the_program_is_over_isnt_listed(run):
    """It's over 10 minutes into its second step, whose hops would come after 30, and 5 before its own end."""
    tasks = [
        {"text": "Stir", "after": 300},
        {"text": "Hops", "after": 1800},
        {"text": "Chiller", "after": 300, "of": "end"},
    ]
    rows = [{"name": "Heat", "length": 600, "value": 60}, {"name": "Boil", "length": 3600, "value": 98, "tasks": tasks}]
    brew = run(rows, repeat="for", lasts=1200)
    for seconds, name in ((60, "Boil"), (660, "Boil")):
        found = brew.shown(seconds)
        assert [(one.text, one.step) for one in found.later] == [("Stir", name)] and after(found.ends) == 1200
        assert [ms(900)] == [one["at"] for one in brew.drawn(seconds=seconds)["tasks"]]
    brew = run(rows, repeat="until", until=(BEGAN + timedelta(seconds=1200)).isoformat())
    for seconds in (60, 660):
        assert [one.text for one in brew.shown(seconds).later] == ["Stir"]
    # One that isn't cut short has them all
    assert [one.left for one in run(rows).shown(60).later] == ["14 min", "39 min", "1 h 4 min"]


@pytest.mark.parametrize("minutes", [5, 45, 600])
def test_with_more_time_the_next_step_and_the_end_are_still_known(run, minutes):
    rows = [
        {"name": "Mash", "length": 600, "value": 66},
        {"name": "Boil", "length": 600, "value": 98, "tasks": [{"text": "Hops", "after": 0}]},
    ]
    brew = run(rows)
    brew.at(60)
    brew.does(calc.more_time, minutes * 60)
    found = brew.shown()
    assert found.next == "Boil" and not found.last and [one.text for one in found.later] == ["Hops"]
    assert after(found.ends) == 1200 + minutes * 60
    assert [one["name"] for one in brew.drawn()["steps"]] == ["Mash", "Boil"]


def test_a_step_held_for_a_task_goes_on_from_now(run):
    rows = [{"name": "Boil", "length": 60, "value": 98, "tasks": [{"text": "Chiller", "of": "end", "waits": True}]}]
    brew = run([*rows, {"name": "Cool", "length": 600, "value": 20}])
    found = brew.shown(500)
    assert found.why == 'waits until "Chiller" is done' and [one.text for one in found.due] == ["Chiller"]
    # "Next step" would leave it undone
    assert not found.waits_for_you
    assert found.next == "Cool" and after(found.ends) == 1100 and found.earliest
    here, cool = programs.ahead(brew.at()).steps
    assert (after(here.begin), after(here.end), here.now, here.number) == (0, 500, True, 1)
    assert (after(cool.begin), after(cool.end), cool.now) == (500, 1100, False)


def test_a_frozen_program_goes_on_from_now(run):
    brew = run(PLAIN)
    brew.now = BEGAN + timedelta(seconds=900)
    brew.does(calc.freeze)
    found = brew.shown(5000)
    assert found.frozen and found.why == "frozen" and found.left == "15 min"
    assert found.earliest and after(found.ends) == 5000 + 1500


@pytest.mark.parametrize(
    ("settings", "seconds", "next_one", "last", "ends"),
    [
        ({"repeat": "forever"}, 2000, "Warm up", False, None),
        ({"repeat": "times", "times": 3}, 2000, "Warm up", False, 7200),
        ({"repeat": "times", "times": 3}, 7000, "", True, 7200),
        ({"repeat": "for", "lasts": 3000}, 900, "Cool", False, 3000),
    ],
)
def test_one_that_repeats_begins_again_after_its_last_step(run, settings, seconds, next_one, last, ends):
    found = run(PLAIN, **settings).shown(seconds)
    assert (found.next, found.last) == (next_one, last)
    assert (after(found.ends) if found.ends else None) == ends


def test_one_that_isnt_active_shows_its_steps(run, devices):
    brew = run(MASH)
    devices.update(brew.device.id, enabled=False)
    found = brew.shown()
    assert found.state == "inactive" and len(found.steps) == 4 and {one.state for one in found.steps} == {""}
    drawn = brew.drawn()
    assert drawn["now"] is None and drawn["begun"] is False and drawn["to"] - drawn["from"] == 5400_000
    assert [step["name"] for step in drawn["steps"]][-2:] == ["Mash", "Boil"] and not any(
        s["now"] for s in drawn["steps"]
    )
    # Nor has a device without a program one to show
    other = devices.add("function", "run_program", name="Empty")
    assert brew.places.run_now(other.id) is None and brew.places.run_now("gone") is None


def test_the_drawing_has_what_was_and_what_is_to_come(run):
    brew = run(PLAIN)
    brew.wrote(1, (0, 1), (600, 2))
    brew.wrote(3, *((at, 50 + at / 60) for at in range(0, 601, 60)), (900, 60))
    found = brew.drawn(seconds=900)
    assert (found["from"], found["to"], found["now"], found["note"]) == (ms(0), ms(2400), ms(900), "")
    assert [(step["name"], step["from"], step["to"], step["now"]) for step in found["steps"]] == [
        ("Warm up", ms(0), ms(600), False),
        ("Hold", ms(600), ms(1800), True),
        ("Cool", ms(1800), ms(2400), False),
    ]
    [plan] = found["lines"]
    assert plan["name"] == "Brew" and plan["dashed"] and plan["points"][0] == [ms(0), 50]
    assert (
        [ms(1800), 60] in plan["points"] and [ms(1800), 20] in plan["points"] and plan["points"][-1] == [ms(2400), 20]
    )
    # The line of the step's number was only for the steps, and has no axis
    assert len(found["axes"]) == 1 and plan["axis"] == 0


def test_the_drawing_shows_what_is_close_enough_where_that_counts(run):
    brew = run([{"name": "Mash", "length": 600, "value": 66, "counts": "near", "near": 0.5}, PLAIN[1]])
    brew.tell(1, 66)
    brew.tell(61, 66)
    plan, _ = brew.drawn()["lines"]
    lows = [point for point in plan["band"] if point[1] is not None]
    assert {(low, high) for _, low, high in lows} == {(65.5, 66.5)}
    # Up to its end, and nothing in the step that counts by the clock
    assert lows[-1][0] == ms(601) and plan["band"][-1][1] is None


@pytest.mark.parametrize(
    ("options", "begins", "ends"),
    [
        ({"shows": "step"}, 600, 1800),
        ({"shows": "around", "before": 5, "after": 10, "around_unit": "minutes"}, 600, 1500),
        ({"shows": "around", "before": 0, "after": 0}, 900, 960),
    ],
)
def test_the_drawing_shows_the_time_that_was_chosen(run, options, begins, ends):
    found = run(PLAIN).drawn(options, seconds=900)
    assert (found["from"], found["to"]) == (ms(begins), ms(ends))


def test_a_part_can_be_looked_at_also_after_the_end_of_a_round(run):
    brew = run(PLAIN, repeat="forever")
    asked = (BEGAN + timedelta(seconds=2400), BEGAN + timedelta(seconds=4800))
    found = brew.drawn(asked=asked, seconds=900)
    assert [step["number"] for step in found["steps"]] == [1, 2, 3]
    assert not any(step["now"] for step in found["steps"]) and found["lines"][0]["points"][-1][0] == ms(4800)
    with pytest.raises(graphs.NotATime):
        brew.drawn(asked=(asked[1], asked[0]))


def test_a_later_round_begins_where_the_first_step_was_entered_again(run):
    brew = run(PLAIN, repeat="forever")
    brew.record = calc.place(brew.program, brew.record, BEGAN + timedelta(seconds=3300)).record
    # It took longer than the lengths of its steps say: held for a while, for example
    brew.wrote(1, (0, 1), (600, 2), (1800, 3), (2400, 1), (3000, 2))
    found = brew.drawn(seconds=3300)
    # Within how closely it was looked at
    assert abs(found["from"] - ms(2400)) <= 120_000 and found["to"] == ms(4800)


def test_without_past_values_it_draws_what_is_to_come_and_says_why(run):
    brew = run(PLAIN)
    found = brew.drawn(seconds=900, why="InfluxDB isn't set up")
    assert found["note"] == "InfluxDB isn't set up" and found["lines"][0]["points"][-1] == [ms(2400), 20]

    class Down(MemoryStore):
        async def range(self, *args, **more):
            raise StoreError("no answer")

        aggregate = before = range

    found = brew.drawn(store=Down())
    assert found["note"] == "InfluxDB didn't give the past values." and len(found["lines"][0]["points"]) > 2


def test_what_is_measured_is_drawn_and_the_program_is_in_its_unit(run, devices):
    brew = run(PLAIN)
    asyncio.run(brew.store.write([Point(brew.kettle.id, BEGAN + timedelta(seconds=60), 50)]))
    over = {"measurement": {"measurement": brew.kettle.id}}
    found = brew.drawn(over, seconds=900)
    plan, measured = found["lines"]
    assert (plan["id"], measured["id"], plan["color"], measured["color"]) == ("plan", "measured", "orange", "blue")
    assert measured["points"] == [[ms(60), 50]] and len(found["axes"]) == 1
    devices.update_measurement(brew.kettle.id, display_unit="fahrenheit")
    found = brew.drawn(over | {"plan_color": "own", "plan_own_color": "#102030"}, seconds=900)
    plan, measured = found["lines"]
    assert plan["points"][-1] == [ms(2400), 68] and measured["points"] == [[ms(60), 122]]
    assert plan["symbol"] == "°F" and plan["color"] == "#102030" and len(found["axes"]) == 1


def test_other_measurements_of_the_same_kind_are_drawn_too(run, devices):
    mash = devices.add("input", "gauge", name="Mash").measurements[0]
    switch = devices.add("input", "gpio_switch", name="Level").measurements[0]
    brew = run(PLAIN, others=[HOT | {"name": "Mash"}, HOT | {"name": "Tank"}, FULL])
    by = [("mash", mash.id), ("tank", brew.kettle.id), ("kettle_full", switch.id)]
    rows = [{"value": value, "measurement": {"measurement": which}} for value, which in by]
    brew.device = devices.update(brew.device.id, options=brew.device.options | {"others": rows})
    points = [
        Point(mash.id, BEGAN + timedelta(seconds=60), 66),
        Point(brew.kettle.id, BEGAN + timedelta(seconds=60), 50),
    ]
    asyncio.run(brew.store.write(points))
    over = {"measurement": {"measurement": brew.kettle.id}}
    found = brew.drawn(over, seconds=900)
    # The one that's drawn anyway isn't drawn twice, and a switch has no place on the axis
    assert [(one["id"], one["name"]) for one in found["lines"][1:]] == [
        ("measured", "Kettle: Temperature"), ("other-0", "Mash: Temperature"),
    ]  # fmt: skip
    assert found["lines"][2]["points"] == [[ms(60), 66]] and len(found["axes"]) == 1
    assert len({one["color"] for one in found["lines"]}) == 3
    assert [one["id"] for one in brew.drawn(over | {"others": False}, seconds=900)["lines"]] == ["plan", "measured"]


def test_a_long_program_with_everything_holding_it_up_is_looked_at_in_time(run):
    """Many short steps, many rounds: only what's near is walked through."""
    rows = [{"name": f"Step {n}", "length": 1, "value": n, "counts": "near"} for n in range(60)]
    brew = run(rows, repeat="times", times=100000)
    found = brew.shown(10)
    assert found.why and found.of == 60
    assert len(brew.drawn()["steps"]) <= 60


def test_days_are_said_as_days(run):
    rows = [
        {"name": "Rest", "length": 3, "counted": "days", "value": 12},
        {"name": "Cold", "length": 7, "counted": "days", "value": 2},
    ]
    found = run(rows).shown(86400 * 1.5)
    assert (found.day, found.days, found.next, found.ends_far) == (2, 3, "Cold", True)
    assert after(found.ends) == 10 * 86400


HOT, FULL = {"name": "Hot water", "kind": "temperature", "unit": "celsius"}, {"name": "Kettle full", "on_off": True}


def test_whats_off_while_it_stands_is_said_to_be_off(run):
    row = {"name": "Fill", "length": 600, "value": 60, "others": {"hot_water": 75, "kettle_full": True}}
    brew = run([row | {"attended": True, "longest": 1200, "ends": "user"}], others=[HOT, FULL])
    assert brew.shown(60).others == "Hot water 75 °C, Kettle full on"
    # What's held at a measurement goes on
    brew.does(calc.freeze)
    found = brew.shown(120)
    assert found.others == found.steps[0].others == "Hot water 75 °C, Kettle full off"
    brew.does(calc.resume)
    assert brew.shown(180).others == "Hot water 75 °C, Kettle full on"
    # It lasted the longest it can
    found = brew.shown(1400)
    assert found.cut and found.others == "Hot water off, Kettle full off"


def test_a_step_says_its_other_values_and_what_else_ends_it(run, devices):
    rows = [
        {"name": "Fill", "length": 0, "value": None, "others": {"kettle_full": True}, "counts": "near"},
        {"name": "Heat", "length": 0, "value": 60, "others": {"hot_water": 75}, "counts": "near", "longest": 1800},
        {"name": "Boil", "length": 0, "value": 99, "counts": "near", "side": "above"},
        {
            "name": "Drain",
            "length": 600,
            "value": None,
            "longest": 1800,
            "tasks": [{"text": "All of it is out", "ends": True}],
        },
        {"name": "Rinse", "length": 0, "value": 20, "tasks": [{"text": "Rinse the kettle", "waits": True}]},
    ]
    rows[0]["by"], rows[1]["by"], rows[1]["side"] = "kettle_full", "hot_water", "above"
    others = [
        {"value": "hot_water", "measurement": {"measurement": devices.add("input", "gauge").measurements[0].id}},
        {"value": "kettle_full", "measurement": {"measurement": devices.add("input", "gauge").measurements[0].id}},
    ]
    brew = run(rows, others=[HOT, FULL], options={"others": others})
    brew.tell(60, {"kettle_full": False})
    found = brew.shown()
    assert (found.step, found.value, found.others) == ("Fill", "", "")
    assert found.why == 'until "Kettle full" is on' and found.at_most == ""
    assert [(one.value, one.others, one.lasts) for one in found.steps] == [
        ("", "", 'until "Kettle full" is on'),
        ("60 °C", "Hot water 75 °C", 'until "Hot water" is at 75 °C or more'),
        ("99 °C", "", "until it's reached"),
        ("all off", "", "10 min"),
        ("20 °C", "", 'until "Rinse the kettle" is done'),
    ]
    # It can be sooner once somebody is done, and later by all that's waited for
    assert found.about and not found.earliest
    brew.tell(61, {"kettle_full": True})
    brew.tell(361, {"hot_water": 40})
    found = brew.shown()
    assert (found.step, found.why, found.at_most) == ("Heat", 'until "Hot water" is at 75 °C or more', "25 min")
    # Only what has to be near its value has a band
    assert not [each for line in brew.drawn()["lines"] for each in line.get("band") or [] if each[1] is not None]
    brew.tell(362, {"hot_water": 80})
    brew.tell(363, 100)
    found = brew.shown(423)
    [task] = found.due
    assert found.step == "Drain" and task.ends and not task.waits and found.left == "9 min" and found.at_most == ""


PUMP = {"name": "Pump", "on_off": True}


def test_a_value_that_a_user_set_is_said_to_be(run, devices):
    full = {"value": "kettle_full", "measurement": {"measurement": devices.add("input", "gauge").measurements[0].id}}
    rows = [
        {"name": "Mash", "length": 600, "value": 66, "others": {"hot_water": 75, "pump": True}},
        {
            "name": "Fill",
            "length": 0,
            "value": 66,
            "counts": "near",
            "by": "kettle_full",
            "others": {"kettle_full": True},
        },
        {"name": "Rise", "length": 600, "value": 66, "does": "line"},
        {"name": "Boil", "length": 600, "value": 98},
    ]
    brew = run(rows, others=[HOT, PUMP, FULL], options={"others": [full]})
    found = brew.shown(60)
    # A switch that a step waits for isn't among them
    assert [(one.id, one.name, one.at, one.number, one.on) for one in found.settable] == [
        ("", "Temperature", "66 °C", "66", False),
        ("hot_water", "Hot water", "75 °C", "75", False),
        ("pump", "Pump", "on", "", True),
    ]
    assert found.by_hand == ""

    def sets(id, value, **more):
        brew.record = calc.set_value(brew.program, brew.record, id, value, brew.now, **more).record

    sets("", 70.0)
    sets("pump", None, seconds=240)
    found = brew.shown(61)
    assert (found.value, found.others) == ("70 °C (by hand)", "Hot water 75 °C, Pump off (by hand, 4 min more)")
    assert found.steps[0].value == "70 °C" and found.by_hand == "Temperature 70 °C, Pump off for 4 min more"
    # It's drawn too, and only in this step
    points = [point[1] for point in brew.drawn(options={"shows": "whole"})["lines"][0]["points"]]
    assert 70 in points and points[-1] == 98
    assert brew.shown(302).others == "Hot water 75 °C, Pump on"
    # What changes in a line can't be
    brew.does(calc.next_step)
    brew.does(calc.next_step)
    found = brew.shown()
    assert found.step == "Rise" and [one.id for one in found.settable] == ["hot_water", "pump"]
    assert found.not_settable == "The value of this step changes in a line, so it can't be set to another one."


def test_it_says_what_it_goes_on_with(run):
    rows = [
        {"name": "Boil", "length": 3600, "value": 98, "others": {"pump": True}, "attended": True},
        {"name": "Wait", "length": 0, "value": None, "tasks": [{"text": "Sit down", "waits": True}]},
        {"name": "Cool", "length": 600, "value": 20},
    ]
    brew = run(rows, others=[PUMP])
    brew.shown(1200)
    brew.does(calc.freeze)
    found = brew.shown(1300)
    # The pump is off where somebody should be there, and comes on again
    assert found.comes_on and found.goes_on == "It goes on with Boil: 98 °C, Pump on. 40 min left."
    brew.does(calc.stop)
    found = brew.shown(5000)
    assert found.cut and found.comes_on and not found.settable
    assert found.goes_on == "It goes on with Boil: 98 °C, Pump on. 40 min left."
    # What comes after it is what it was
    assert found.next == "Wait" and [one.text for one in found.later] == ["Sit down"]
    brew.does(calc.resume)
    brew.does(calc.next_step)
    brew.does(calc.next_step)
    brew.does(calc.freeze)
    # All of it goes on while this one is frozen, so there's nothing to ask
    found = brew.shown()
    assert found.frozen and not found.comes_on


def test_what_ticks_off_something_to_do_is_said(run, devices):
    tasks = [{"text": "Full", "by": "kettle_full", "to": True}, {"text": "Hot", "by": "", "to": 78}, {"text": "Stir"}]
    full = {"measurement": devices.add("input", "gauge").measurements[0].id}
    of = {"measurement": devices.add("input", "gauge").measurements[0].id}
    options = {"others": [{"value": "kettle_full", "measurement": full}], "measurement": of}
    brew = run([{"name": "Fill", "length": 600, "value": 60, "tasks": tasks}], others=[FULL], options=options)
    once = {one.text: one.once for one in brew.shown(1).due}
    assert once == {"Full": '"Kettle full" is on', "Hot": "it is at 78 °C or more", "Stir": ""}
