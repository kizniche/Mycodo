"""Programs with steps that wait for the measurement: what can run one, and what's kept of it after a power cut."""

from datetime import UTC, datetime, timedelta

import pytest

from mycodo import methods as calc
from mycodo.module import uptime
from mycodo.registry import InvalidOptions, Registry
from mycodo.registry.options import Chosen
from mycodo.services import DeviceService, MethodService, waiting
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


def heats(method, kettle, run=None, **options):
    """Options of a Bang-Bang Control that holds what a method says."""
    given = {"measurement": kettle[0], "setpoint_source": "method", "setpoint_method": {"method": method.id}}
    return given | ({"setpoint_run": {"device": run.id}} if run is not None else {}) | {"below": 0.5} | options


def wrong(devices, module, options):
    with pytest.raises(InvalidOptions) as refused:
        devices.add("function", module, options=options)
    return refused.value.errors


def test_only_a_run_that_measures_runs_one(devices, methods, mash, kettle):
    said = wrong(devices, "bang_bang", heats(mash, kettle))
    assert said == {"setpoint_method": f"{waiting.NOBODY_MEASURES} {waiting.RUN_IT}"}
    assert wrong(devices, "run_program", {"program": {"method": mash.id}}) == {"measurement": waiting.CHOOSE_IT}
    said = wrong(devices, "run_program", {"program": {"method": mash.id}, "measurement": kettle[1]})
    assert said == {"measurement": "This is of the kind Humidity, and the program's values are of the kind Temperature"}
    run = devices.add("function", "run_program", options={"program": {"method": mash.id}, "measurement": kettle[0]})
    devices.add("function", "bang_bang", options=heats(mash, kettle, run))
    # One that doesn't wait needs none of it
    devices.add("function", "run_program", options={"program": {"method": plain(methods).id}})


def test_a_program_that_gets_such_a_step_is_refused_while_its_used_so(devices, methods, kettle):
    made = plain(methods)
    heater = devices.add("function", "bang_bang", name="Heater", options=heats(made, kettle))
    with pytest.raises(InvalidMethod, match="Heater: This program has steps that wait for a measurement"):
        methods.set_rows(made.id, STEPS)
    devices.delete(heater.id)
    methods.set_rows(made.id, STEPS)


def test_a_controller_has_to_hold_it_closer_than_the_step_allows(devices, methods, mash, kettle):
    run = devices.add("function", "run_program", options={"program": {"method": mash.id}, "measurement": kettle[0]})
    # As far as is close enough is too far: it can stay there for ever
    [(field, said)] = wrong(devices, "bang_bang", heats(mash, kettle, run, below=1.0)).items()
    assert field == "below" and "is 1 °C, and step 1 of the program only counts within 1 °C" in said
    # In the unit the measurement is shown in
    measured = kettle[0]["measurement"]
    devices.update_measurement(measured, display_unit="fahrenheit")
    [said] = wrong(devices, "bang_bang", heats(mash, kettle, run, below=1.0)).values()
    assert "is 1.8 °F, and step 1 of the program only counts within 1.8 °F" in said
    heater = devices.add("function", "bang_bang", name="Heater", options=heats(mash, kettle, run, below=0.9))
    with pytest.raises(InvalidMethod, match='Heater: "Hysteresis below" is'):
        methods.change(mash.id, settings={"near": 0.5})
    with pytest.raises(InvalidMethod, match="Heater: "):
        methods.set_rows(mash.id, [STEPS[0] | {"near": 0.2}, STEPS[1]])
    assert methods.get(mash.id).rows[0].options["near"] is None
    # A run that's given the program of what goes by it already
    other = methods.copy(mash.id, "Other")
    methods.change(other.id, settings={"near": 0.5})
    devices.update(run.id, options={"program": {"method": other.id}, "measurement": kettle[0]})
    devices.update(heater.id, options=heats(other, kettle, run, below=0.4))
    # It holds another program of its own: how close that comes is no matter of the run's steps
    devices.update(heater.id, options=heats(mash, kettle, run, below=3.0))


def test_a_pids_band(devices, mash, kettle):
    run = devices.add("function", "run_program", options={"program": {"method": mash.id}, "measurement": kettle[0]})
    options = {key: value for key, value in heats(mash, kettle, run).items() if key != "below"}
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
