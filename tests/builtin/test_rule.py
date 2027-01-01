"""The rule: what it keeps off or has on while something is so, and when it runs its Actions."""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from mycodo.builtin.functions import rule
from mycodo.module import About, Change, ModuleError, Reading, SetupError, uptime
from mycodo.module.testing import FakeContext, create
from mycodo.registry import options as option_tools

# A Thursday
NOON = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
TANK, LEVEL, AIR, PUMP, FAN, LIGHT, PID = (str(uuid.UUID(int=number)) for number in range(1, 8))
NAMES = {TANK: "Tank: Volume", LEVEL: "Level switch", AIR: "Air", PUMP: "Pump", FAN: "Fan", LIGHT: "Light", PID: "Oven"}


class Context(FakeContext):
    """Values have an age here: ``came`` says when each did."""

    def __init__(self, played, **given):
        super().__init__(**given)
        self.played, self.came, self.names = played, {}, dict(NAMES)

    def now_at(self, measurement, value):
        self.latest_values[measurement] = value
        self.came[measurement] = self.played.counted

    def reading(self, measurement, max_age=None):
        which = measurement.measurement
        if which not in self.latest_values:
            return None
        age = self.played.counted - self.came.get(which, self.played.counted)
        return Reading(self.latest_values[which], NOON, age) if age <= max_age else None


class Played:
    def __init__(self, monkeypatch):
        self.counted, self.clock, self.boot = 1000.0, NOON, "a"
        played = self

        class Now(datetime):
            @classmethod
            def now(cls, tz=None):
                # Local time is played as UTC
                return played.clock if tz is not None else played.clock.replace(tzinfo=None)

        monkeypatch.setattr(rule, "datetime", Now)
        monkeypatch.setattr(rule, "time", SimpleNamespace(monotonic=lambda: played.counted))
        monkeypatch.setattr(rule, "system_zone", lambda: UTC)
        monkeypatch.setattr(uptime, "now", lambda: uptime.Moment(played.boot, played.counted))

    def later(self, seconds):
        self.counted += seconds
        self.clock += timedelta(seconds=seconds)


@pytest.fixture
def played(monkeypatch):
    return Played(monkeypatch)


def below(limit=5, **more):
    return {"about": "measurement", "measurement": {"measurement": TANK}, "measured": "below", "limit": limit} | more


def switch(which="off", **more):
    return {"about": "measurement", "measurement": {"measurement": LEVEL}, "measured": which} | more


def keep_off(channel=PUMP):
    return {"output": {"channel": channel}, "how": "keep_off"}


def made(played, *conditions, context=None, **options):
    context = context or Context(played)
    given = [{"id": f"{number:032x}"} | one for number, one in enumerate(conditions, 1)]
    function = create(rule.Rule, {"conditions": given} | options, context)
    function.setup()
    return function, context


def again(context, played):
    """Started again: what it kept is there, and the outputs are asked anew."""
    after = Context(played)
    after.run_state, after.latest_values, after.came = dict(context.run_state), context.latest_values, context.came
    return after


def test_no_heat_without_water(played):
    function, context = made(played, switch("off"), outputs=[keep_off()])
    function.run()
    # Nothing is known yet: off
    assert context.outputs.calls == [("keep_off", PUMP, "Level switch has no value that still counts")]
    assert context.waits and "Pump is kept off" in context.shown
    context.now_at(LEVEL, 0.0)
    function.run()
    assert context.outputs.calls[1:] == [("keep_off", PUMP, "Level switch is off")]
    assert context.shown == "Met since 12:00: Level switch is off. Pump is kept off"
    assert context.details["state"] == "so"
    context.now_at(LEVEL, 1.0)
    function.run()
    assert context.outputs.calls[2:] == [("free", PUMP)]
    assert context.shown == "Not met: Level switch is on"
    # And off at once when the sensor is gone, while the Actions wait for a moment
    del context.latest_values[LEVEL]
    function.run()
    assert context.outputs.calls[3:] == [("keep_off", PUMP, "Level switch has no value that still counts")]
    played.later(3600)
    function.run()
    assert context.outputs.calls[4:] == [] and context.lists_run == ["begins", "ends"]
    assert context.shown.startswith("Not met: Level switch has no value that still counts")


def test_a_tank_that_fills_up_again(played):
    function, context = made(played, below(5, back=2), outputs=[keep_off()])
    context.now_at(TANK, 6)
    function.run()
    assert context.outputs.calls == []
    for value, off in ((4.9, True), (5.5, True), (6.9, True), (7, False), (6, False)):
        context.now_at(TANK, value)
        function.run()
        assert (context.outputs.calls[-1][0] == "keep_off") is off, value
    # Not once for each value: the reason is the same
    assert [call[0] for call in context.outputs.calls] == ["keep_off", "free"]


def test_the_first_look_frees_whats_kept_off_for_it(played):
    """Mycodo keeps it off before, and lets go of what wasn't asked for with the first run."""
    function, context = made(played, below(5), outputs=[keep_off()])
    context.now_at(TANK, 9)
    function.run()
    assert context.outputs.calls == [] and not context.waits


def test_the_actions_of_its_beginning_and_of_its_end(played):
    function, context = made(played, below(5))
    context.stored_units[TANK] = "liter"
    context.now_at(TANK, 9)
    function.run()
    assert context.lists_run == []
    context.now_at(TANK, 4)
    function.run()
    function.run()
    context.now_at(TANK, 6)
    function.run()
    function.run()
    assert context.lists_run == ["begins", "ends"]
    begins, ends = context.actions_run
    assert begins["message"] == "Tank: Volume is 4, below 5" and begins["value"] == 4 and begins["unit"] == "L"
    assert ends["message"] == "Over: Tank: Volume is 6"


def test_a_short_press_of_a_button_isnt_missed(played):
    function, context = made(played, switch("on"))
    context.now_at(LEVEL, 0.0)
    function.run()
    for value in (1.0, 0.0):
        function.changed(Change("measurement", LEVEL, value, NOON))
    function.run()
    assert context.lists_run == ["begins", "ends"]


def test_so_for_at_least(played):
    function, context = made(played, below(5, for_at_least=600), outputs=[{"output": {"channel": FAN}, "how": "on"}])
    context.now_at(TANK, 9)
    function.run()
    context.now_at(TANK, 4)
    function.run()
    assert context.shown == "Not met yet: Tank: Volume is 4, below 5, which counts from 12:10:00"
    played.later(599)
    context.now_at(TANK, 4)
    function.run()
    assert context.lists_run == [] and context.outputs.calls == []
    assert context.again == pytest.approx(1.05)
    played.later(1)
    function.run()
    assert context.lists_run == ["begins"] and context.outputs.calls == [("set", FAN, "on", None, None)]


def test_what_it_says_of_one_that_doesnt_count_yet(played):
    function, context = made(played, below(5, for_at_least=600), switch("on"), outputs=[keep_off()])
    context.now_at(TANK, 4)
    context.now_at(LEVEL, 0.0)
    function.run()
    # It isn't only the time that's missing
    low = "Tank: Volume is 4, below 5, but not for long enough yet"
    assert context.shown == f"Not met: {low} and Level switch is off"
    context.now_at(LEVEL, 1.0)
    function.run()
    # Nobody knows whether it was so before
    assert context.outputs.calls == [("keep_off", PUMP, low)]
    assert context.shown == "Not met yet: Tank: Volume is 4, below 5, which counts from 12:10:00. Pump is kept off"
    function, context = made(played, below(5, for_at_least=86400), switch("on", for_at_least=600), which="any")
    context.now_at(TANK, 4)
    context.now_at(LEVEL, 0.0)
    function.run()
    assert context.shown == "Not met yet: Tank: Volume is 4, below 5, which counts from 2027-01-01 12:00"


def test_a_gap_in_a_sensors_values_ends_it_only_after_a_moment(played):
    fan = {"output": {"channel": FAN}, "how": "duty", "percent": 40}
    function, context = made(played, below(5), outputs=[fan])
    context.outputs.channels[FAN] = About("pwm")
    context.now_at(TANK, 4)
    function.run()
    assert context.outputs.calls == [("set", FAN, None, 40, None)]
    del context.latest_values[TANK]
    function.run()
    played.later(29)
    function.run()
    assert context.lists_run == ["begins"] and len(context.outputs.calls) == 1
    assert context.again == pytest.approx(1.05)
    played.later(1)
    function.run()
    assert context.lists_run == ["begins", "ends"] and context.outputs.calls[1:] == [("release", FAN)]
    said = context.actions_run[1]["message"]
    assert said == "Over, as it isn't known any more: Tank: Volume has no value that still counts"


def test_a_switch_whose_input_is_saved_again_isnt_a_door_that_was_closed(played):
    function, context = made(played, switch("on", for_at_least=5))
    context.now_at(LEVEL, 1.0)
    function.run()
    played.later(5)
    function.run()
    function.changed(Change("measurement", LEVEL, None, NOON))
    played.later(2)
    function.run()
    assert context.lists_run == ["begins"]


def test_it_goes_on_over_a_restart(played):
    fan = {"output": {"channel": FAN}, "how": "on"}
    function, context = made(played, below(5), outputs=[fan, keep_off()])
    context.now_at(TANK, 4)
    function.run()
    function.teardown()
    played.later(20)
    after = again(context, played)
    values, after.latest_values = after.latest_values, {}
    function, context = made(played, below(5), context=after, outputs=[fan, keep_off()])
    function.run()
    # Its sensor has given nothing yet: no "over", nothing on, and off what's kept off
    assert context.lists_run == [] and [call[0] for call in context.outputs.calls] == ["keep_off"] and context.waits
    context.waits = ""
    context.latest_values = values
    context.now_at(TANK, 4)
    function.run()
    assert context.lists_run == [] and ("set", FAN, "on", None, None) in context.outputs.calls and not context.waits
    assert context.shown.startswith("Met since 12:00: ")


@pytest.mark.parametrize(("at_start", "runs"), [("once", []), ("again", ["begins"])])
def test_after_a_start_of_mycodo_the_actions_are_run_again_if_wanted(played, monkeypatch, at_start, runs):
    function, context = made(played, below(5), at_start=at_start)
    context.now_at(TANK, 4)
    function.run()
    function.teardown()
    # Saving its settings isn't a start of Mycodo
    function, context = made(played, below(5), context=again(context, played), at_start=at_start)
    function.run()
    assert context.lists_run == []
    monkeypatch.setattr(rule, "THIS_START", "another")
    function, context = made(played, below(5), context=again(context, played), at_start=at_start)
    function.run()
    function.run()
    assert context.lists_run == runs


def test_one_that_began_too_soon_and_is_run_after_a_start_has_an_end(played, monkeypatch):
    options = {"at_start": "again", "at_most_every": 3600}
    function, context = made(played, switch("on"), **options)
    for value in (1.0, 0.0, 1.0):
        context.now_at(LEVEL, value)
        function.run()
    assert context.lists_run == ["begins", "ends"]
    function.teardown()
    monkeypatch.setattr(rule, "THIS_START", "another")
    function, context = made(played, switch("on"), context=again(context, played), **options)
    function.run()
    context.now_at(LEVEL, 0.0)
    function.run()
    assert context.lists_run == ["begins", "ends"]


def test_what_ended_while_mycodo_was_off_is_seen_to(played):
    function, context = made(played, below(5))
    context.now_at(TANK, 4)
    function.run()
    function.teardown()
    context.now_at(TANK, 9)
    function, context = made(played, below(5), context=again(context, played))
    function.run()
    assert context.lists_run == ["ends"]


def test_for_at_least_goes_on_over_a_short_stop_and_begins_anew_after_a_long_one(played):
    for off, left in ((60, 40), (3600, 300)):
        function, context = made(played, below(5, for_at_least=300))
        context.now_at(TANK, 4)
        function.run()
        played.later(200)
        function.teardown()
        played.later(off)
        context.now_at(TANK, 4)
        function, context = made(played, below(5, for_at_least=300), context=again(context, played))
        function.run()
        context.now_at(TANK, 4)
        played.later(left - 1)
        function.run()
        assert context.lists_run == []
        played.later(1)
        context.now_at(TANK, 4)
        function.run()
        assert context.lists_run == ["begins"]


def test_after_the_computer_was_started_it_isnt_waited_for_again(played):
    function, context = made(played, below(5, for_at_least=300))
    context.now_at(TANK, 4)
    function.run()
    played.later(300)
    context.now_at(TANK, 4)
    function.run()
    assert context.lists_run == ["begins"]
    # Without having been stopped: the power failed
    played.boot, played.counted = "b", 5.0
    after = again(context, played)
    after.now_at(TANK, 4)
    function, context = made(played, below(5, for_at_least=300), context=after)
    function.run()
    assert context.lists_run == [] and context.shown.startswith("Met since 12:05: ")


def test_again_while_it_lasts(played):
    function, context = made(played, below(5), again_every=60)
    context.now_at(TANK, 4)
    function.run()
    assert context.again == pytest.approx(60.05)
    played.later(59)
    function.run()
    assert context.lists_run == ["begins"]
    played.later(1)
    function.run()
    function.run()
    assert context.lists_run == ["begins", "begins"]
    assert context.actions_run[1]["message"] == "Still so since 12:00: Tank: Volume is 4, below 5"
    context.now_at(TANK, 9)
    function.run()
    played.later(60)
    function.run()
    assert context.lists_run == ["begins", "begins", "ends"]


def test_at_most_every_so_often(played):
    function, context = made(played, switch("on"), at_most_every=10)
    for seconds in (0, 1, 8.9, 0.1):
        played.later(seconds)
        context.now_at(LEVEL, 1.0)
        function.run()
        context.now_at(LEVEL, 0.0)
        function.run()
    # At 0 and at 10 s. What didn't begin doesn't end
    assert context.lists_run == ["begins", "ends", "begins", "ends"]


def test_what_began_too_soon_is_told_of_later_if_its_to_be_told_of_again(played):
    function, context = made(played, switch("on"), at_most_every=3600, again_every=1800)
    for seconds, value, run in (
        (0, 1.0, ["begins"]),
        (300, 0.0, ["begins", "ends"]),
        # Too soon, and it stays so
        (1800, 1.0, ["begins", "ends"]),
        (1000, 1.0, ["begins", "ends"]),
        (500, 1.0, ["begins", "ends", "begins"]),
        (1700, 1.0, ["begins", "ends", "begins"]),
        (100, 1.0, ["begins", "ends", "begins", "begins"]),
        (10, 0.0, ["begins", "ends", "begins", "begins", "ends"]),
    ):
        played.later(seconds)
        context.now_at(LEVEL, value)
        function.run()
        assert context.lists_run == run, seconds
    assert context.actions_run[2]["message"].startswith("Still so since ")


def test_one_output_that_cant_be_kept_off_doesnt_keep_the_next_one_on(played, monkeypatch):
    function, context = made(played, switch("off"), outputs=[keep_off(FAN), keep_off()])
    asked = context.outputs.keep_off

    def refused(channel, why, wait=True):
        if channel.channel == FAN:
            raise ModuleError("There's no such channel")
        return asked(channel, why, wait)

    monkeypatch.setattr(context.outputs, "keep_off", refused)
    context.now_at(LEVEL, 0.0)
    with pytest.raises(ModuleError, match="no such channel"):
        function.run()
    assert context.outputs.calls == [("keep_off", PUMP, "Level switch is off")]


def test_all_of_them_or_any(played):
    for which, expected in (("all", []), ("any", ["begins"])):
        function, context = made(played, below(5), switch("on"), which=which)
        context.now_at(TANK, 4)
        context.now_at(LEVEL, 0.0)
        function.run()
        assert context.lists_run == expected
    assert context.actions_run[0]["message"] == "Tank: Volume is 4, below 5"
    # One that isn't known doesn't matter where another decides
    function, context = made(played, below(5), switch("on"), outputs=[keep_off()])
    context.now_at(LEVEL, 0.0)
    function.run()
    assert context.outputs.calls == [] and context.shown == "Not met: Level switch is off"


def test_an_output(played):
    light = {"about": "output", "output": {"channel": LIGHT}}
    fan = {"output": {"channel": FAN}, "how": "on"}
    function, context = made(played, light, outputs=[fan])
    context.outputs.states[LIGHT] = "on"
    function.run()
    assert context.outputs.calls == [("set", FAN, "on", None, None)]
    # What it wants, not that it is so: another can keep it off
    assert context.shown.endswith(". It wants Fan on")
    context.outputs.states[LIGHT] = "off"
    function.run()
    assert context.outputs.calls[1:] == [("release", FAN)]
    function, context = made(played, light | {"switched": "above", "duty": 30})
    for state, runs in ((30.0, 0), (31.0, 1), ("off", 1)):
        context.outputs.states[LIGHT] = state
        function.run()
        assert context.lists_run.count("begins") == runs
    assert context.actions_run[0]["message"] == "Light is at 31 %, above 30 %"


def test_its_asked_for_again_after_a_run_that_failed(played):
    fan = {"output": {"channel": FAN}, "how": "on"}
    function, context = made(played, switch("on"), outputs=[fan])
    context.now_at(LEVEL, 1.0)
    function.run()
    function.run()
    assert len(context.outputs.calls) == 1
    context.outputs.asked.clear()
    function.run()
    assert len(context.outputs.calls) == 2


def test_a_device(played):
    oven = {"about": "device", "device": {"device": PID}}
    function, context = made(played, oven)
    for state, runs in (("running", []), ("error", ["begins"]), ("running", ["begins", "ends"])):
        context.devices.states[PID] = state
        function.run()
        assert context.lists_run == runs
    assert context.actions_run[0]["message"] == "Oven is in error"
    function, context = made(played, oven | {"doing": "not_active"})
    function.run()
    assert context.actions_run[0]["message"] == "Oven isn't active"


def test_the_time_of_day_over_midnight_and_the_day(played):
    night = {"about": "time", "from_time": "22:00", "to_time": "06:00"}
    function, context = made(played, night)
    function.run()
    # It looks at least every minute, since the clock can be set
    assert context.shown == "Not met: it isn't between 22:00 and 06:00" and context.again <= 60.05
    played.clock = NOON.replace(hour=21, minute=59, second=30)
    function.run()
    assert context.again == pytest.approx(30.05)
    played.later(30)
    function.run()
    played.clock += timedelta(hours=7, minutes=59)
    function.run()
    assert context.lists_run == ["begins"]
    played.clock += timedelta(minutes=1)
    function.run()
    assert context.lists_run == ["begins", "ends"]
    function, context = made(played, {"about": "day", "days": [5, 6]})
    function.run()
    assert context.lists_run == [] and context.shown == "Not met: it's Friday"
    played.clock += timedelta(days=1)
    function.run()
    assert context.lists_run == ["begins"]


def test_a_clock_that_isnt_right(played):
    night = {"about": "time", "from_time": "11:00", "to_time": "13:00"}
    function, context = made(played, night, outputs=[keep_off()])
    context.clock_right = False
    for _ in range(3):
        played.later(3600)
        function.run()
    assert context.lists_run == [] and context.outputs.calls == [("keep_off", PUMP, "The clock isn't right yet")]
    function, context = made(played, night, wait_for_clock=False)
    context.clock_right = False
    played.clock = NOON
    function.run()
    assert context.lists_run == ["begins"]


def test_a_measurement_thats_missing(played):
    function, context = made(played, below(measured="missing", max_age=100))
    function.run()
    assert context.lists_run == [] and context.shown == "Tank: Volume has no value yet"
    played.later(100)
    function.run()
    assert context.lists_run == ["begins"]
    assert context.actions_run[0]["message"] == "Tank: Volume has no value that still counts"
    context.now_at(TANK, 4)
    function.run()
    assert context.lists_run == ["begins", "ends"] and context.again == pytest.approx(100.05)
    # Its Input is started again: nobody is told for that
    del context.latest_values[TANK]
    function.run()
    assert context.lists_run == ["begins", "ends"] and context.again == pytest.approx(30.05)
    assert "Volume has no value right now" in context.shown
    context.now_at(TANK, 4)
    function.run()
    del context.latest_values[TANK]
    function.run()
    played.later(29)
    function.run()
    assert context.lists_run == ["begins", "ends"]
    played.later(1.1)
    function.run()
    assert context.lists_run == ["begins", "ends", "begins"]


def test_pausing_it_gives_everything_back(played):
    fan = {"output": {"channel": FAN}, "how": "on"}
    function, context = made(played, switch("off"), outputs=[keep_off(), fan])
    context.now_at(LEVEL, 0.0)
    function.run()
    assert function.pause() == "Paused"
    function.run()
    assert ("free", PUMP) in context.outputs.calls and context.stands_down == "Paused" and context.actions_ended == 1
    before = list(context.outputs.calls)
    function.changed(Change("measurement", LEVEL, 1.0, NOON))
    function.run()
    # Also after a restart
    function.teardown()
    function, after = made(played, switch("off"), outputs=[keep_off(), fan], context=again(context, played))
    function.run()
    assert context.outputs.calls == before and after.outputs.calls == [] and after.stands_down
    after.stands_down = ""
    assert function.resume() == "It goes on"
    function.run()
    assert [call[0] for call in after.outputs.calls] == ["keep_off", "set"] and after.lists_run == ["begins"]
    assert function.resume() == "It wasn't paused"


def test_whats_wrong_with_its_settings(played):
    light = {"about": "output", "output": {"channel": LIGHT}}
    two = below(measured="between", low=8, high=5)
    for conditions, outputs, said in (
        ([two], [], "Condition 1: The first value has to be the lower one"),
        ([below(), below(measured="outside", low=5, high=6, back=1)], [], "Condition 2: It could never be back"),
        ([{"about": "time", "from_time": "06:00", "to_time": "06:00"}], [], "the same time"),
        ([light | {"switched": "between", "duty_low": 50, "duty_high": 20}], [], "has to be the lower one"),
        ([light], [keep_off(LIGHT)], "it would go by itself"),
        ([below()], [keep_off(), keep_off()], "in the list twice"),
    ):
        with pytest.raises((ModuleError, option_tools.InvalidOptions), match=said):
            rule.Rule.validate(made(played, *conditions, outputs=outputs)[0].options)


def test_without_a_condition_it_does_nothing(played):
    with pytest.raises(SetupError, match="Add a condition"):
        made(played, outputs=[keep_off()])


def test_what_it_keeps_off_is_known_from_its_settings():
    options = rule.MODULE["options"]
    fan = {"output": {"channel": FAN}, "how": "on"}
    values = {"conditions": [], "outputs": [keep_off(), fan]}
    assert option_tools.kept_off(options, values) == [PUMP]
    assert option_tools.held(options, values) == [PUMP, FAN]
    # Saved values that don't fit any more
    assert (
        option_tools.kept_off(options, {"outputs": ["x", {"how": "keep_off"}, {"output": "x", "how": "keep_off"}]})
        == []
    )
