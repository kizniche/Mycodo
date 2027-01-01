"""Programs with steps that wait for the measurement: what can run one, and what's kept of it after a power cut."""

from datetime import UTC, datetime, timedelta

import pytest

from mycodo import methods as calc
from mycodo.db import Device
from mycodo.module import uptime
from mycodo.registry import InvalidOptions, Registry
from mycodo.registry.options import Chosen
from mycodo.services import DeviceService, Incomplete, InUse, MethodService, ServiceError, waiting
from mycodo.services.methods import InvalidMethod
from mycodo.services.places import Ran, after_off

PROBE = """
from mycodo.module import Input

MODULE = {
    "kind": "input", "id": "kettle", "name": "Kettle", "period": 60,
    "measurements": [
        {"channel": 0, "kind": "temperature", "unit": "fahrenheit"},
        {"channel": 1, "kind": "humidity", "unit": "percent"},
    ],
}


class Kettle(Input):
    def measure(self):
        return {}
"""


@pytest.fixture
def registry(write_module):
    found = Registry.with_builtin()
    found.add_file(write_module(PROBE, "kettle.py"), "builtin")
    return found


@pytest.fixture
def devices(database, registry):
    return DeviceService(database, registry)


@pytest.fixture
def methods(database, registry):
    return MethodService(database, registry)


STEPS = [{"name": "Mash", "length": 3600, "value": 66, "counts": "near"}, {"name": "Boil", "length": 3600, "value": 98}]


@pytest.fixture
def mash(methods):
    return methods.set_rows(methods.add("program", "Mash", {"kind": "temperature"}).id, STEPS)


@pytest.fixture
def kettle(devices):
    found = devices.add("input", "kettle")
    return [{"measurement": one.id} for one in found.measurements]


def plain(methods, name="Plain"):
    made = methods.add("program", name, {"kind": "temperature"})
    return methods.set_rows(made.id, [{key: value for key, value in STEPS[0].items() if key != "counts"}])


ALONE = """
from mycodo.module import Function

MODULE = {
    "kind": "function", "id": "alone", "name": "Alone",
    "options": [{"id": "plan", "type": "method", "kinds": ["program"], "label": "Program"}],
}


class Alone(Function):
    def run(self):
        pass
"""


@pytest.fixture
def alone(registry, write_module):
    """A module that follows a program with no run, and can't be told of a measurement or of \"Resume\"."""
    registry.add_file(write_module(ALONE, "alone.py"), "builtin")
    return "alone"


OUTPUTS = """
from mycodo.module import Output

MODULE = {
    "kind": "output",
    "id": "outputs",
    "name": "Outputs",
    "channels": [
        {"channel": 0, "name": "Relay", "type": "on_off"},
        {"channel": 1, "name": "Dimmer", "type": "pwm"},
    ],
}


class Outputs(Output):
    def set(self, channel, state=None, amount=None, duration=None):
        pass
"""


def heats(kettle, run, **options):
    """Options of a Bang-Bang Control that holds what the program of a run says."""
    given = {"measurement": kettle[0], "setpoint_source": "program", "setpoint_run": {"device": run.id}}
    return given | {"below": 0.5} | options


def wrong(devices, module, options):
    with pytest.raises(InvalidOptions) as refused:
        devices.add("function", module, options=options)
    return refused.value.errors


def test_only_a_run_that_measures_runs_one(devices, methods, mash, kettle, alone):
    assert wrong(devices, alone, {"plan": {"method": mash.id}}) == {"plan": waiting.NOBODY_MEASURES}
    assert wrong(devices, "run_program", {"program": {"method": mash.id}}) == {"measurement": waiting.CHOOSE_IT}
    said = wrong(devices, "run_program", {"program": {"method": mash.id}, "measurement": kettle[1]})
    assert said == {"measurement": "This is of the kind Humidity, and the program's values are of the kind Temperature"}
    run = devices.add("function", "run_program", options={"program": {"method": mash.id}, "measurement": kettle[0]})
    heater = devices.add("function", "bang_bang", options=heats(kettle, run))
    # Which program it is comes from the run, and it can't be another
    assert heater.options["setpoint_program"] == {"method": mash.id}
    given = heats(kettle, run, setpoint_program={"method": plain(methods, "Another").id})
    assert devices.update(heater.id, options=given).options["setpoint_program"] == {"method": mash.id}
    # One that doesn't wait needs none of it
    devices.add("function", "run_program", options={"program": {"method": plain(methods).id}})


def test_a_program_that_gets_such_a_step_is_refused_while_its_used_so(devices, methods, kettle):
    made = plain(methods)
    run = devices.add("function", "run_program", name="Tent", options={"program": {"method": made.id}})
    with pytest.raises(InvalidMethod, match="Tent: The program has steps that wait for a measurement"):
        methods.set_rows(made.id, STEPS)
    devices.delete(run.id)
    methods.set_rows(made.id, STEPS)


def test_a_controller_has_to_hold_it_closer_than_the_step_allows(devices, methods, mash, kettle):
    run = devices.add("function", "run_program", options={"program": {"method": mash.id}, "measurement": kettle[0]})
    # As far as is close enough is too far: it can stay there for ever
    [(field, said)] = wrong(devices, "bang_bang", heats(kettle, run, below=1.0)).items()
    assert field == "below" and "is 1 °C, and step 1 of the program only counts within 1 °C" in said
    # In the unit the measurement is shown in
    measured = kettle[0]["measurement"]
    devices.update_measurement(measured, display_unit="fahrenheit")
    [said] = wrong(devices, "bang_bang", heats(kettle, run, below=1.0)).values()
    assert "is 1.8 °F, and step 1 of the program only counts within 1.8 °F" in said
    heater = devices.add("function", "bang_bang", name="Heater", options=heats(kettle, run, below=0.9))
    with pytest.raises(InvalidMethod, match='Heater: "Hysteresis below" is'):
        methods.change(mash.id, settings={"near": 0.5})
    with pytest.raises(InvalidMethod, match="Heater: "):
        methods.set_rows(mash.id, [STEPS[0] | {"near": 0.2}, STEPS[1]])
    assert methods.get(mash.id).rows[0].options["near"] is None
    # What goes by a run gets another program with it, so it has to hold that close enough too
    other = methods.copy(mash.id, "Other")
    methods.change(other.id, settings={"near": 0.5})
    with pytest.raises(InvalidOptions, match="Heater goes by this run, and can't go by that program. \"Hysteresis"):
        devices.update(run.id, options={"program": {"method": other.id}, "measurement": kettle[0]})
    assert devices.get(run.id).options["program"] == {"method": mash.id}
    devices.update(heater.id, options=heats(kettle, run, below=0.4))
    beside = {"in_step": [{"program": {"method": mash.id}}]}
    options = {"program": {"method": other.id}, "measurement": kettle[0]}
    devices.update(run.id, options=options)
    assert devices.get(heater.id).options["setpoint_program"] == {"method": other.id}
    devices.update(run.id, options=options | beside)
    # It holds one that's in step with the run's own: how close that comes is no matter of the run's steps
    given = heats(kettle, run, below=3.0, setpoint_program={"method": mash.id})
    assert devices.update(heater.id, options=given).options["setpoint_program"] == {"method": mash.id}
    # That one stays as long as something goes by it
    with pytest.raises(InvalidOptions, match="Heater goes by one of the programs that were in step"):
        devices.update(run.id, options=options)
    devices.delete(heater.id)
    devices.update(run.id, options=options)


def test_a_pids_band(devices, mash, kettle):
    run = devices.add("function", "run_program", options={"program": {"method": mash.id}, "measurement": kettle[0]})
    options = {key: value for key, value in heats(kettle, run).items() if key != "below"}
    assert set(wrong(devices, "pid", options | {"band": 2.0})) == {"band"}
    devices.add("function", "pid", options=options | {"band": 0.5})


def test_what_a_program_is_set_to(methods, mash):
    found, _ = methods.built(mash.id)
    # A degree for a temperature, unless another is set. Any other kind has none at first.
    assert (found.near, found.away) == (1.0, calc.Away.WAIT)
    methods.change(mash.id, settings={"near": 2.5, "away": "over"})
    found, _ = methods.built(mash.id)
    assert (found.near, found.away) == (2.5, calc.Away.OVER)
    wet = methods.add("program", "Wet", {"kind": "humidity"})
    with pytest.raises(
        InvalidMethod, match="Step 1 waits for the measurement: say how far from its value is close enough"
    ):
        methods.set_rows(wet.id, STEPS)
    methods.set_rows(wet.id, [STEPS[0] | {"near": 5, "within": 600}])
    [step] = methods.built(wet.id)[0].steps
    assert (step.counts, step.near, step.within) == (calc.Counts.NEAR, 5.0, 600.0)


# After Mycodo was off

NOW = datetime(2026, 12, 31, 12, tzinfo=UTC)
MASH = calc.Program(
    id="mash",
    kind="temperature",
    near=1.0,
    steps=(
        calc.Step("a", "Mash", 3600.0, value=66.0, counts=calc.Counts.NEAR),
        calc.Step("b", "Boil", 3600.0, value=98.0),
    ),
)
CHOSEN = Chosen("mash", goes_on_within=3600.0)


@pytest.fixture
def boot(monkeypatch):
    """The computer's time since it was started, set by the test: seconds, and which start it was."""

    class Up:
        def __init__(self, id, seconds):
            self.id, self.seconds = id, seconds

        def plain(self):
            return [self.id, self.seconds]

    now = {"id": "one", "seconds": 1000.0}
    monkeypatch.setattr(uptime, "now", lambda: Up(**now))
    monkeypatch.setattr(uptime, "since", lambda up: now["seconds"] - up[1] if up and up[0] == now["id"] else None)
    return now


def kept(**more):
    """It was in its second step for 10 minutes."""
    entered = NOW - timedelta(minutes=10)
    record = calc.Record(began=NOW - timedelta(hours=2), step="b", number=1, entered=entered, counting_since=entered)
    return {"method": "mash", "record": record.plain(), "ran": Ran.now("before", NOW, True).plain()} | more


def stands(found, at):
    return calc.place(MASH, calc.Record.from_plain(found["record"]), at)


def test_a_short_time_off_and_a_long_one(boot):
    was = kept()
    boot["seconds"] += 3599
    at = NOW + timedelta(hours=1)
    found = after_off(MASH, CHOSEN, was, at, "now", True)
    # Not cut: the hour it was off counts, as for a step by the clock
    assert not stands(found, at).cut and found["ran"]["run"] == "now"
    # Asked again there's nothing to see
    assert after_off(MASH, CHOSEN, found, at, "now", True) is None
    boot["seconds"] += 2
    # The time the computer is on says how long it was, whatever the clock says
    for right in (True, False):
        place = stands(after_off(MASH, CHOSEN, was, at, "now", right), at)
        assert (place.cut, place.off, place.step_time) == (True, 3601.0, 600.0)
    # With 0 it always waits, also when it was off for no time that can be measured
    always = Chosen("mash", goes_on_within=0.0)
    assert stands(after_off(MASH, always, was, NOW, "now", True), NOW).cut
    boot["seconds"] -= 3601
    assert stands(after_off(MASH, always, was, NOW, "now", True), NOW).cut


def test_the_computer_was_off_too(boot):
    was = kept()
    boot |= {"id": "two", "seconds": 30.0}
    soon, late = NOW + timedelta(minutes=20), NOW + timedelta(hours=5)
    assert not stands(after_off(MASH, CHOSEN, was, soon, "now", True), soon).cut
    assert stands(after_off(MASH, CHOSEN, was, late, "now", True), late).off == 5 * 3600
    # A clock that isn't right yet: it stands until it is
    asks = after_off(MASH, CHOSEN, was, NOW - timedelta(days=9), "now", False)
    place = stands(asks, NOW - timedelta(days=9))
    assert (place.cut, place.off) == (True, None)
    assert after_off(MASH, CHOSEN, asks, NOW - timedelta(days=9), "now", False) is None
    assert not stands(after_off(MASH, CHOSEN, asks, soon, "now", True), soon).cut
    assert stands(after_off(MASH, CHOSEN, asks, late, "now", True), late).off == 5 * 3600


def test_when_it_ran_last_isnt_known(boot):
    boot["id"] = "two"
    # By a clock that wasn't right then: no time tells, so somebody has to
    was = kept(ran=Ran("before", ["one", 5.0], NOW, False).plain())
    found = after_off(MASH, CHOSEN, was, NOW, "now", True)
    assert stands(found, NOW).cut and stands(found, NOW).off is None
    assert after_off(MASH, CHOSEN, found, NOW, "now", True) is None
    # Off once more while it stood: it stands on, since the first time
    again = after_off(MASH, CHOSEN, found, NOW + timedelta(hours=9), "later", True)
    assert again["record"] == found["record"] and again["ran"]["run"] == "later"


def test_what_isnt_looked_at(boot):
    boot["id"] = "two"
    at = NOW + timedelta(days=1)
    assert after_off(MASH, CHOSEN, kept(ran=None), at, "now", True) is None
    by_the_clock = calc.as_if_there(MASH)
    assert after_off(by_the_clock, CHOSEN, kept(), at, "now", True) is None
    assert after_off(None, CHOSEN, kept(), at, "now", True) is None


# Other values of a program, and steps where somebody should be there

BREW = {
    "kind": "temperature",
    "others": [{"name": "Hot water", "kind": "temperature"}, {"name": "Kettle full", "on_off": True}],
}
FILLS = {"name": "Fill", "value": None, "counts": "near", "by": "kettle_full", "others": {"kettle_full": True}}
HEATS = {"name": "Heat", "value": 66, "counts": "near", "by": "hot_water", "others": {"hot_water": 78}}


def brew(methods, *steps, name="Brew"):
    made = methods.add("program", name, BREW)
    return methods.set_rows(made.id, list(steps) or [FILLS, HEATS])


def test_each_value_that_steps_wait_for_is_measured(devices, methods, kettle):
    made = brew(methods)
    ran = {"program": {"method": made.id}}
    # Its own isn't waited for, so no measurement is needed for that
    said = wrong(devices, "run_program", ran)
    assert said == {"others": 'The program has steps that wait for "Hot water": add the measurement for that'}
    hot, full = ({"value": id, "measurement": kettle[0]} for id in ("hot_water", "kettle_full"))
    said = wrong(devices, "run_program", ran | {"others": [hot]})
    assert said == {"others": 'The program has steps that wait for "Kettle full": add the measurement for that'}
    said = wrong(devices, "run_program", ran | {"others": [full, hot | {"measurement": kettle[1]}]})
    assert said["others"].startswith("Hot water: This is of the kind Humidity")
    said = wrong(devices, "run_program", ran | {"others": [full, hot, hot]})
    assert said == {"others": "One of the program's values is there twice"}
    said = wrong(devices, "run_program", ran | {"others": [full, hot, hot | {"value": "gone"}]})
    assert said == {"others.2.value": waiting.NO_SUCH_VALUE}
    run = devices.add("function", "run_program", options=ran | {"others": [full, hot]})
    # What goes by the run holds the hot water
    options = heats(kettle, run, setpoint_value="hot_water")
    devices.add("function", "bang_bang", options=options)
    # As close as it's waited for
    [said] = wrong(devices, "bang_bang", options | {"below": 1.0}).values()
    assert "step 2 of the program only counts within 1 °C" in said
    # At or above can be reached from any distance, and the program's own isn't what's waited for
    devices.add("function", "bang_bang", options=heats(kettle, run, below=3.0))


def program_of(methods, *steps, name="Boil"):
    others = [{"name": "Hot water", "kind": "temperature"}, {"name": "Power", "kind": "duty_cycle"}, {"name": "Plain"}]
    made = methods.add("program", name, {"kind": "temperature", "others": others})
    return methods.set_rows(made.id, list(steps))


def test_a_step_that_waits_for_its_value_or_more_isnt_held_short_of_it(devices, methods, kettle):
    heat = {"name": "Heat", "value": 72, "length": 0, "counts": "near"}
    above, below = heat | {"side": "above"}, heat | {"side": "below"}
    made = program_of(methods, above)
    run = devices.add("function", "run_program", options={"program": {"method": made.id}, "measurement": kettle[0]})
    pid = {key: value for key, value in heats(kettle, run).items() if key != "below"}
    [(field, said)] = wrong(devices, "pid", pid | {"band": 0.1}).items()
    assert field == "band" and "until it's at its value or more" in said and "Set it to 0" in said
    heater = devices.add("function", "pid", name="Heater", options=pid)
    # One that heats until it's above its setpoint gets there. One output that does both stops between the two.
    past = devices.add("function", "bang_bang", options=heats(kettle, run, below=3.0, above=3.0))
    one = heats(kettle, run, below=3.0, above=3.0) | {"direction": "one"}
    assert set(wrong(devices, "bang_bang", one)) == {"below"}
    short = devices.add("function", "bang_bang", options=one | {"below": 0.0})
    devices.delete(short.id)
    methods.set_rows(made.id, [below])
    assert devices.get(past.id).options["above"] == 3.0
    assert set(wrong(devices, "bang_bang", one)) == {"above"}
    # And the program that gets such a step, with the band there already
    devices.delete(past.id)
    methods.set_rows(made.id, [heat | {"near": 3}])
    devices.update(heater.id, options=pid | {"band": 2.0})
    with pytest.raises(InvalidMethod, match='Heater: "Band" is 2 °C, and step 1 of the program waits until'):
        methods.set_rows(made.id, [above])


def test_where_the_program_gives_the_power_no_distance_is_too_much(devices, methods, kettle):
    boil = {"name": "Boil", "value": 98, "length": 3600, "counts": "near", "others": {"power": 75}}
    made = program_of(methods, boil)
    run = devices.add("function", "run_program", options={"program": {"method": made.id}, "measurement": kettle[0]})
    options = {key: value for key, value in heats(kettle, run).items() if key != "below"} | {"band": 5.0}
    assert set(wrong(devices, "pid", options)) == {"band"}
    devices.add("function", "pid", options=options | {"power_value": "power"})


@pytest.mark.parametrize("value", ["power", "plain"])
def test_a_power_that_the_output_cant_give_is_refused(devices, methods, kettle, registry, write_module, value):
    registry.add_file(write_module(OUTPUTS, "outputs.py"), "builtin")
    assert not registry.problems
    outputs = devices.add("output", "outputs", name="Outputs").channels
    relay, dimmer = ({"channel": one.id} for one in outputs)
    made = program_of(methods, {"name": "Boil", "value": 98, "length": 3600, "others": {value: 75}})
    run = devices.add("function", "run_program", options={"program": {"method": made.id}})
    base = heats(kettle, run) | {"power_value": value}
    for percent, said in ((150, "the most is 100 %"), (-20, "there's none here")):
        # Also before an output is chosen
        methods.set_rows(made.id, [{"name": "Boil", "value": 98, "length": 3600, "others": {value: percent}}])
        assert said in wrong(devices, "bang_bang", base)["power_value"]
    methods.set_rows(made.id, [{"name": "Boil", "value": 98, "length": 3600, "others": {value: 75}}])
    said = wrong(devices, "bang_bang", base | {"raise_output": relay})
    assert "Step 1 of the program gives 75 %, and this output is only switched on or off" in said["power_value"]
    devices.add("function", "bang_bang", name="Dimmed", options=base | {"raise_output": dimmer})
    pid = {key: one for key, one in base.items() if key != "below"} | {"raise_output": relay}
    # A PID switches a relay for a part of the time
    heater = devices.add("function", "pid", name="Heater", options=pid)

    def gives(percent):
        return methods.set_rows(made.id, [{"name": "Boil", "value": 98, "length": 3600, "others": {value: percent}}])

    with pytest.raises(InvalidMethod, match="Step 1 of the program gives 150 %, and the most is 100 %"):
        gives(150)
    with pytest.raises(InvalidMethod, match="gives -20 %, and below 0 is for an output that lowers"):
        gives(-20)
    devices.update(heater.id, options=pid | {"direction": "both", "lower_output": dimmer})
    devices.delete(next(one.id for one in devices.all() if one.name == "Dimmed"))
    gives(-20)
    gives(100)
    devices.add("function", "bang_bang", options=base | {"raise_output": relay})


def test_a_value_that_somebody_can_say_is_there_neednt_be_measured(devices, methods):
    full = FILLS | {"tasks": [{"text": "The kettle is full", "ends": True}]}
    made = brew(methods, full)
    devices.add("function", "run_program", options={"program": {"method": made.id}})
    other = brew(methods, FILLS | {"longest": 600, "then": "next"}, name="Other")
    devices.add("function", "run_program", options={"program": {"method": other.id}})
    third = brew(methods, FILLS | {"longest": 600}, name="Third")
    assert "others" in wrong(devices, "run_program", {"program": {"method": third.id}})


@pytest.mark.parametrize("more", [{"attended": True}, {"longest": 7200}])
def test_a_program_that_can_stop_is_a_runs(devices, methods, kettle, more, alone):
    made = methods.add("program", "Boil", {"kind": "temperature"})
    methods.set_rows(made.id, [{"name": "Boil", "length": 3600, "value": 98} | more])
    assert wrong(devices, alone, {"plan": {"method": made.id}}) == {"plan": waiting.NOBODY_GOES_ON}
    run = devices.add("function", "run_program", options={"program": {"method": made.id}})
    devices.add("function", "bang_bang", options=heats(kettle, run))


def test_what_a_device_goes_by_stays(devices, methods, kettle):
    made = brew(methods)
    hot = {"value": "hot_water", "measurement": kettle[0]}
    full = {"value": "kettle_full", "measurement": kettle[1]}
    options = {"program": {"method": made.id}, "others": [hot, full]}
    run = devices.add("function", "run_program", name="Brew day", options=options)
    others = methods.get(made.id).settings["others"]
    with pytest.raises(ServiceError, match='"Hot water" can\'t be taken away while .*: Brew day'):
        methods.change(made.id, settings={"others": others[1:]})
    changed = [others[0] | {"on_off": True, "kind": ""}, others[1]]
    with pytest.raises(ServiceError, match='What "Hot water" is can\'t be changed while'):
        methods.change(made.id, settings={"others": changed})
    # Its name can be another, and what goes by it still finds it
    methods.change(made.id, settings={"others": [others[0] | {"name": "Sparge water"}, others[1]]})
    assert methods.get(made.id).settings["others"][0]["id"] == "hot_water"
    # Another program with values of the same names fits at once
    other = brew(methods, name="Another")
    devices.update(run.id, options=options | {"program": {"method": other.id}})
    methods.change(made.id, settings={"others": []}, rows=[{"name": "Mash", "value": 66, "length": 60}])


def test_a_value_that_needs_a_unit_has_one(devices, methods, kettle):
    made = brew(methods, {"name": "Mash", "value": 66, "length": 60, "others": {"hot_water": 78}})
    given = heats(kettle, devices.add("function", "run_program", options={"program": {"method": made.id}}))
    said = wrong(devices, "bang_bang", given | {"setpoint_value": "kettle_full"})
    assert "gives on and off" in said["setpoint_program"]
    said = wrong(devices, "bang_bang", given | {"power_value": "hot_water"})
    assert list(said) == ["power_value"]
    devices.add("function", "bang_bang", options=given | {"power_value": "kettle_full"})
    assert wrong(devices, "bang_bang", given | {"setpoint_value": "gone"}) == {"setpoint_value": waiting.NO_SUCH_VALUE}


# After Mycodo was off, in a step where somebody should be there


def attended(*which, near=False):
    """Heat, boil and chill, an hour each, by the clock or by the measurement."""
    counts = calc.Counts.NEAR if near else calc.Counts.ALWAYS
    names = ("a", "Heat"), ("b", "Boil"), ("c", "Chill")
    steps = (calc.Step(id, name, 3600.0, value=66.0, counts=counts, attended=id in which) for id, name in names)
    return calc.Program(id="mash", name="Boil", kind="temperature", near=1.0, steps=tuple(steps))


def stands_in(program, was, at, right=True):
    found = after_off(program, CHOSEN, was, at, "now", right)
    return calc.place(program, calc.Record.from_plain(found["record"]), at)


def test_it_stands_after_any_time_off_where_somebody_should_be_there(boot):
    was = kept()
    boot["seconds"] += 5
    at = NOW + timedelta(seconds=5)
    for near in (False, True):
        place = stands_in(attended("b", near=near), was, at)
        assert (place.cut, place.off, place.step_time) == (True, 5.0, 0.0 if near else 600.0)
        # Only in the step that says so
        assert not stands_in(attended("a", near=near), was, at).cut
        assert not stands_in(attended("c", near=near), was, at).cut


def test_it_stands_at_its_beginning_when_that_came_meanwhile(boot):
    was, midnight = kept(), NOW + timedelta(hours=8)
    was["record"] = calc.begin(midnight, now=False).plain()
    boot |= {"id": "two", "seconds": 30.0}
    for near in (False, True):
        program = attended("a", near=near)
        # By a clock that isn't right yet it can't be said
        early = NOW - timedelta(days=9)
        assert after_off(program, CHOSEN, was, early, "now", False) is None
        # Nor when it last ran by such a clock, or the computer wasn't off
        for ran in (Ran("before", ["one", 1000.0], NOW, False), Ran("before", ["two", 0.0], NOW, True)):
            assert after_off(program, CHOSEN, was | {"ran": ran.plain()}, early, "now", False) is None
        place = stands_in(program, was, midnight + timedelta(minutes=10))
        assert (place.cut, place.record.step, place.step_time) == (True, "a", 0.0)
        assert place.off == timedelta(hours=8, minutes=10).total_seconds()
        # Not before its date, and then it's looked at once
        looked = after_off(program, CHOSEN, was, midnight - timedelta(minutes=10), "now", True)
        assert looked["record"] == was["record"] and looked["ran"]["run"] == "now"
    # One without such a step begins, however long Mycodo was off
    assert not stands_in(attended(near=True), was, midnight + timedelta(minutes=10)).cut


ITS = """
from mycodo.module import Function, tracking

MODULE = {
    "kind": "function", "id": "its_NUMBER", "name": "Its NUMBER", "period": 60, "clock": "setpoint_wait_for_clock",
    "options": [
        {"id": "measurement", "type": "measurement", "label": "Measurement", "required": True},
        *tracking.options("setpoint", of="measurement"),
    ],
}


class Its(Function):
    @classmethod
    def validate(cls, options):
        pass

    def run(self):
        pass
"""


def test_all_that_goes_by_a_run_goes_along_with_another_program(database, registry, write_module, methods, kettle):
    """Also when users' modules look at each one's options themselves, in a process of their own."""
    looked = []

    class Checks:
        def validate(self, module, options):
            looked.append(module.name)

    first, second = plain(methods, "First"), plain(methods, "Second")
    devices = DeviceService(database, registry, checks=Checks())
    run = devices.add("function", "run_program", options={"program": {"method": first.id}})
    readers = []
    for number in "123":
        registry.add_file(write_module(ITS.replace("NUMBER", number), f"its_{number}.py"), "builtin")
        # As one that isn't Mycodo's own
        object.__setattr__(registry.find("function", f"its_{number}"), "cls", None)
        options = {"measurement": kettle[0], "setpoint_source": "program", "setpoint_run": {"device": run.id}}
        readers.append(devices.add("function", f"its_{number}", options=options))
    for change, to in ((devices.update, second), (devices.change_options, first)):
        looked.clear()
        if change == devices.update:
            change(run.id, options={"program": {"method": to.id}})
        else:
            change(run.id, {"program": {"method": to.id}})
        assert [devices.get(one.id).options["setpoint_program"] for one in readers] == [{"method": to.id}] * 3
        assert sorted(looked) == ["Its 1", "Its 2", "Its 3"]


def test_what_goes_by_a_run_keeps_its_program_while_the_run_has_it(devices, methods, kettle):
    first, second, third = (plain(methods, name) for name in ("First", "Second", "Third"))

    def has(own, *beside):
        listed = [{"program": {"method": one.id}} for one in beside]
        devices.update(run.id, options={"program": {"method": own.id}, "in_step": listed})
        return [devices.get(one.id).options["setpoint_program"]["method"] for one in readers]

    run = devices.add("function", "run_program", options={"program": {"method": first.id}})
    devices.update(run.id, options=run.options | {"in_step": [{"program": {"method": second.id}}]})
    readers = [
        devices.add("function", "bang_bang", options=heats(kettle, run, setpoint_program={"method": one.id}))
        for one in (first, second)
    ]
    # The two are exchanged, and then the one it runs is another
    assert has(second, first) == [first.id, second.id]
    assert has(third, first) == [first.id, third.id]
    # Deleted only when nothing has it any more
    with pytest.raises(InUse):
        methods.delete(first.id)


def test_a_run_has_each_program_once(devices, methods):
    first, second = plain(methods, "First"), plain(methods, "Second")

    def given(own, *beside):
        return {"program": {"method": own.id}, "in_step": [{"program": {"method": one.id}} for one in beside]}

    run = devices.add("function", "run_program", options=given(first, second))
    said = wrong(devices, "run_program", given(first, second, first))
    assert list(said) == ["program"] and said["program"].startswith('"First" is in step with this already')
    assert wrong(devices, "run_program", given(first, second, second)) == {
        "in_step": "One of these programs is there twice"
    }
    # Another program is begun by this alone
    with pytest.raises(InvalidOptions, match='"Second" is in step with this already'):
        devices.change_options(run.id, {"program": {"method": second.id}})


def test_a_run_whose_program_is_taken_away_gets_another(devices, methods, kettle):
    first, second = plain(methods, "First"), plain(methods, "Second")
    run = devices.add("function", "run_program", options={"program": {"method": first.id}})
    heater = devices.add("function", "bang_bang", name="Heater", options=heats(kettle, run))

    def has():
        return devices.get(heater.id).options["setpoint_program"]

    devices.update(run.id, options={"program": None})
    assert has() is None
    devices.update(run.id, options={"program": {"method": second.id}})
    assert has() == {"method": second.id}


def test_one_that_lost_its_program_isnt_given_another_by_the_way(
    database, devices, methods, kettle, registry, write_module
):
    registry.add_file(write_module(OUTPUTS, "outputs.py"), "builtin")
    relay = {"channel": devices.add("output", "outputs").channels[0].id}
    first, second = plain(methods, "First"), plain(methods, "Second")
    options = {"program": {"method": first.id}, "in_step": [{"program": {"method": second.id}}]}
    run = devices.add("function", "run_program", options=options)
    given = heats(kettle, run, above=0.5, raise_output=relay, setpoint_program={"method": second.id})
    heater = devices.add("function", "bang_bang", name="Heater", options=given)
    with pytest.raises(InUse):
        methods.delete(second.id)
    with database.write() as session:
        row = session.get(Device, heater.id)
        row.options = row.options | {"setpoint_program": None}
    devices.update(run.id, options={"program": {"method": first.id}, "in_step": [], "keep_runs": 5})
    assert devices.get(heater.id).options["setpoint_program"] is None
    # It can't run without one
    with pytest.raises(Incomplete) as missing:
        devices.update(heater.id, enabled=True)
    assert list(missing.value.missing) == ["setpoint_program"]
    # Saved on its own page it gets what the run has
    devices.update(heater.id, options=devices.get(heater.id).options, enabled=True)
    with pytest.raises(InvalidOptions, match="Heater is active and goes by this run, so this needs a program"):
        devices.update(run.id, options={"program": None})


def test_the_value_of_the_same_name_is_gone_by_in_another_program(devices, methods, kettle):
    def made(name, *values):
        others = [{"name": value, "kind": "temperature"} for value in values]
        found = methods.add("program", name, {"kind": "temperature", "others": others})
        return methods.set_rows(found.id, [{"name": "Mash", "length": 3600, "value": 66}])

    # One that was renamed still has the ID of its first name
    first, second = made("First", "Hot water"), made("Second", "HLT")
    others = [dict(one) | {"name": "Hot water"} for one in second.settings["others"]]
    second = methods.change(second.id, settings={"others": others})
    assert second.settings["others"][0]["id"] == "hlt"
    run = devices.add("function", "run_program", options={"program": {"method": first.id}})
    options = heats(kettle, run, setpoint_value="hot_water")
    control = devices.add("function", "bang_bang", options=options)
    for to, value in ((second, "hlt"), (first, "hot_water")):
        devices.update(run.id, options={"program": {"method": to.id}})
        has = devices.get(control.id).options
        assert (has["setpoint_program"], has["setpoint_value"]) == ({"method": to.id}, value)


def test_whats_measured_for_a_value_that_another_program_lacks_stays(devices, methods, kettle):
    made = brew(methods)
    clean = methods.set_rows(methods.add("program", "Clean", {"kind": "temperature"}).id, [STEPS[1]])
    listed = [{"value": id, "measurement": kettle[0]} for id in ("hot_water", "kettle_full")]
    run = devices.add("function", "run_program", options={"program": {"method": made.id}, "others": listed})

    def now():
        return [one["value"] for one in devices.get(run.id).options["others"]]

    devices.change_options(run.id, {"program": {"method": clean.id}})
    assert now() == ["hot_water", "kettle_full"]
    # It can be saved as it is, with one that nothing has it's refused
    options = devices.get(run.id).options
    devices.update(run.id, options=options)
    added = options | {"others": [*options["others"], listed[0] | {"value": "gone"}]}
    with pytest.raises(InvalidOptions) as error:
        devices.update(run.id, options=added)
    assert error.value.errors == {"others.2.value": waiting.NO_SUCH_VALUE}
    # And the one that needs them can be picked again
    devices.change_options(run.id, {"program": {"method": made.id}})
    assert now() == ["hot_water", "kettle_full"]
    # One with the same name and another ID is measured by the same
    first = [one | {"name": f"First {one['name']}"} for one in BREW["others"]]
    other = methods.add("program", "Renamed", BREW | {"others": first})
    renamed = [dict(one) | {"name": one["name"].removeprefix("First ")} for one in other.settings["others"]]
    other = methods.change(other.id, settings={"others": renamed})
    methods.set_rows(other.id, [HEATS | {"by": "first_hot_water", "others": {"first_hot_water": 78}}])
    devices.change_options(run.id, {"program": {"method": other.id}})
    assert now() == ["first_hot_water", "first_kettle_full"]


def test_whats_measured_goes_by_the_name_and_what_was_chosen_by_what_it_is(devices, methods, kettle):
    made = brew(methods)
    named = {"hot_water": "Sparge", "hlt": "Hot water", "kettle_full": "Kettle full"}
    first = [{"name": "HLT", "kind": "temperature"}, *BREW["others"]]
    other = methods.add("program", "Renamed", BREW | {"others": first})
    renamed = [dict(one) | {"name": named[one["id"]]} for one in other.settings["others"]]
    other = methods.change(other.id, settings={"others": renamed})
    other = methods.set_rows(other.id, [HEATS])
    listed = [{"value": id, "measurement": kettle[0]} for id in ("kettle_full", "hot_water")]
    run = devices.add("function", "run_program", options={"program": {"method": made.id}, "others": listed})
    # The sensor of the hot water isn't that of the sparge, which has the ID the hot water had: that one has none
    with pytest.raises(InvalidOptions, match="steps that wait for") as error:
        devices.change_options(run.id, {"program": {"method": other.id}})
    assert '"Sparge"' in error.value.errors["others"]
    # Unless a user says so
    chosen = [*listed, {"value": "hlt", "measurement": kettle[0]}]
    devices.update(run.id, options={"program": {"method": other.id}, "others": chosen})
    assert [one["value"] for one in devices.get(run.id).options["others"]] == ["kettle_full", "hot_water", "hlt"]


def test_it_stands_when_it_came_to_such_a_step_meanwhile(boot):
    was, program = kept(), attended("c")
    boot |= {"id": "two", "seconds": 30.0}
    # 50 minutes were left of the step it was in
    assert not stands_in(program, was, NOW + timedelta(minutes=49)).cut
    place = stands_in(program, was, NOW + timedelta(minutes=51))
    assert (place.cut, place.record.step, place.step_time) == (True, "b", 600.0)
    # Also when it would be over by now, and by the clock alone it goes on after any time
    assert stands_in(program, was, NOW + timedelta(hours=9)).cut
    assert after_off(attended(), CHOSEN, was, NOW + timedelta(hours=9), "now", True) is None
    late = stands_in(attended("a"), was, NOW + timedelta(minutes=80))
    assert not late.cut and late.record.step == "c"
    # Until the right time is known, it stands
    early = NOW - timedelta(days=9)
    asks = after_off(program, CHOSEN, was, early, "now", False)
    assert calc.place(program, calc.Record.from_plain(asks["record"]), early).cut
    assert not stands_in(program, asks, NOW + timedelta(minutes=49)).cut
    assert stands_in(program, asks, NOW + timedelta(minutes=51)).cut
