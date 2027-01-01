"""The PID, the bang-bang control and Follow: what they ask of their outputs, run by run."""

import json
import uuid
from types import SimpleNamespace

import pytest

from mycodo.builtin.functions import bang_bang, follow, pid
from mycodo.control import driving, regulating, timed
from mycodo.methods import Answer as MethodAnswer
from mycodo.methods import Is, Stands
from mycodo.module import About, Answer, ModuleError, uptime
from mycodo.module.testing import FakeContext, create
from mycodo.registry import InvalidOptions, Registry


def _id(name):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, name))


NAMES = {_id(name): name for name in ("air", "other", "heater", "fan", "plan")}
AIR, HEATER, FAN = {"measurement": _id("air")}, {"channel": _id("heater")}, {"channel": _id("fan")}
OTHER, PLAN = {"measurement": _id("other")}, {"method": _id("plan")}


class Run:
    """A Function on a clock the test plays, run every period."""

    def __init__(self, monkeypatch, tmp_path):
        self.now = 1000.0
        self.boot = tmp_path / "boot_id"
        self.boot.write_text("one")
        clock = SimpleNamespace(monotonic=lambda: self.now)
        for module in (driving, regulating, timed, pid, follow, uptime):
            monkeypatch.setattr(module, "time", clock)
        monkeypatch.setattr(uptime, "BOOT_ID", self.boot)
        self.context = FakeContext(latest={_id("air"): 20.0})

    def make(self, module, context=None, period=30.0, types=None, **options):
        cls = {"pid": pid.PID, "on_off": bang_bang.BangBang, "follow": follow.Follow}[module]
        first = {"measurement": AIR, "setpoint": 24, "raise_output": HEATER, "lower_output": FAN}
        self.context = context or self.context
        self.context.period = period
        for channel, about in (types or {}).items():
            self.context.outputs.channels[_id(channel)] = about if isinstance(about, About) else About(about)
        options = options if module == "follow" else first | options
        self.function = create(cls, options, self.context)
        self.function.setup()
        return self

    def run(self, air=None, on_time=True, wait=None):
        """One run, a period after the last. Returns what was asked in it."""
        if air is not None:
            self.context.latest_values[_id("air")] = air
        self.context.on_time, self.context.stands_down, self.context.waits = on_time, "", ""
        self.context.outputs.calls.clear()
        self.context.problems.clear()
        self.function.run()
        self.now += self.context.period if wait is None else wait
        return [(what, NAMES[channel], *more) for what, channel, *more in self.context.outputs.calls]

    def goes(self, air=None):
        """Whether its one output is on after a run."""
        self.run(air)
        return max(self.function.gave.values()) > 0

    @property
    def shown(self):
        return self.context.shown

    @property
    def problem(self):
        return self.context.problems[-1] if self.context.problems else ""

    def stored(self):
        return self.context.stored[-1][0]


@pytest.fixture
def play(monkeypatch, tmp_path):
    return Run(monkeypatch, tmp_path)


# A set time at the setpoint: both have it


def an_hour(**options):
    return {"lasts": "for", "time_for": 60, "time_near": 2, "period": 60.0} | options


def test_it_holds_the_setpoint_for_a_set_time(play):
    play.make("pid", kp=10, ki=0, **an_hour())
    play.run(20)
    assert play.shown == "20, setpoint 24, raising at 40 %, 1 h from when it's there"
    play.run(23)
    assert play.shown == "23, setpoint 24, raising at 10 %, 1 h left"
    assert play.context.again == 3600
    assert play.context.lists_run == ["reached"]
    assert play.context.actions_run == [{"message": "It's at 24", "setpoint": 24}]
    assert play.context.details == {
        "mode": "auto",
        "gives": "raising at 10 %",
        "time_left": 3600,
        "time_counts": True,
        "time_reached": True,
        "time_over": False,
        "time_stands": False,
    }
    for _ in range(30):
        play.run(23)
    assert play.shown.endswith("30 min left")
    # A door was opened
    play.run(20)
    assert play.shown.endswith("30 min left, waits until it's back")
    for _ in range(31):
        play.run(23)
    assert play.shown == "Off: its time at 24 is over"
    assert play.run(20) == [("off", "heater")] and not play.problem
    assert play.context.lists_run == ["reached", "over"]
    assert play.context.actions_run[1] == {"message": "Its time at 24 is over", "setpoint": 24}


def test_after_its_time_it_can_go_on_holding(play):
    play.make("pid", kp=10, ki=0, **an_hour(time_then="go_on", time_for=1))
    play.run(23), play.run(23)
    assert play.run(20) == [("set", "heater", "on", None, pytest.approx(24))]
    assert play.shown == "20, setpoint 24, raising at 40 %, its time is over"


def test_more_time_another_setpoint_and_starting_over(play):
    play.make("pid", kp=10, ki=0, **an_hour(time_for=1))
    play.run(23), play.run(23)
    assert play.shown.startswith("Off")
    assert play.function.more_time(5) == "5 min left"
    assert play.run(23) != [("off", "heater")] and play.shown.endswith("5 min left")
    for _ in range(6):
        play.run(23)
    assert play.function.start_time_over() == "1 min left"
    play.run(23), play.run(23)
    assert (
        play.function.set_setpoint(24)
        == 'The setpoint is 24, as before, and its time is over. "Start its time over" begins it again'
    )
    assert play.function.set_setpoint(30) == "The setpoint is 30"
    play.run(23)
    assert play.shown.endswith("1 min from when it's there")


def test_hold_ends_with_its_time(play):
    play.make("pid", kp=10, ki=0, types={"heater": "pwm"}, **an_hour(time_for=2))
    play.run(23)
    play.function.hold()
    assert play.run(23.5)[0][3] == 10 and play.shown.endswith("held, 1 min left")
    assert play.run(23) == [("off", "heater")]
    with pytest.raises(ModuleError, match="Its outputs are off: its time at 24 is over"):
        play.function.hold()
    # Another setpoint is regulated to, not held at what it gave for the one before
    play.function.set_setpoint(60)
    assert play.run(58)[0][3] == 20 and play.run(80) == [("off", "heater")]


def test_more_time_is_only_for_a_set_time(play):
    play.make("pid")
    for command in (lambda: play.function.more_time(5), play.function.start_time_over):
        with pytest.raises(ModuleError, match="It holds the setpoint all the time"):
            command()
    # And one that's left over from before a method was chosen isn't one
    play.make("pid", setpoint_source="schedule", setpoint_method=PLAN, **an_hour())
    with pytest.raises(ModuleError, match="It holds the setpoint all the time"):
        play.function.start_time_over()


def test_after_mycodo_was_off_for_long_a_set_time_waits(play, monkeypatch):
    options = {"kp": 10, "ki": 0} | an_hour()
    play.make("pid", **options)
    play.run(23), play.run(23)
    play.function.teardown()
    monkeypatch.setattr(timed, "RUN", "another start")
    play.now += 7200
    context = FakeContext(latest={_id("air"): 23.0})
    context.run_state = json.loads(json.dumps(play.context.run_state))
    play.make("pid", context, **options)
    assert play.run() == [("off", "heater")]
    assert play.shown == 'Off: Mycodo was off for 2 h. "Resume" goes on, with 59 min left'
    assert play.context.lists_run == ["stands"]
    with pytest.raises(ModuleError, match="Its outputs are off: Mycodo was off"):
        play.function.by_hand(50)
    assert play.function.resume() == "59 min left"
    play.run()
    assert play.shown.endswith("59 min left")


@pytest.mark.parametrize(
    ("module", "distance", "says"),
    [
        ("pid", {"band": 2}, "Band"),
        ("on_off", {"below": 2, "above": 0.5}, "Hysteresis below"),
        ("on_off", {"below": 0.5, "above": 3}, "Hysteresis above"),
    ],
)
def test_close_enough_is_more_than_where_it_does_nothing(play, module, distance, says):
    found = Registry.with_builtin().get("function", {"pid": "pid", "on_off": "bang_bang"}[module])

    def saved(**options):
        given = {"measurement": AIR, "setpoint": 24, "lasts": "for", "time_for": 60, "time_near": 2}
        found.cls.validate(found.validate(given | distance | options))

    with pytest.raises(ModuleError, match=f'more than "{says}"'):
        saved()
    saved(time_near=3.5)
    # Without a set time it's of no matter
    saved(lasts="always")
    saved(setpoint_source="schedule", setpoint_method=PLAN)
    with pytest.raises(ModuleError, match="more than 0"):
        saved(time_near=0)


def test_a_set_time_counts_by_the_measurement_whatever_is_done_by_hand(play):
    play.make("on_off", below=0.5, above=0.5, **an_hour())
    play.run(23.8)
    play.function.pause()
    play.run(), play.run()
    assert play.context.details["mode"] == "paused" and play.context.details["time_left"] == 3480
    play.function.by_hand(100)
    assert play.run() == [("set", "heater", "on", None, pytest.approx(66))]
    assert play.shown == "23.8, setpoint 24, raising, by hand, 57 min left"


# Set by hand: both have it


def test_the_output_is_set_by_hand(play):
    play.make("pid", kp=10, ki=0, types={"heater": "pwm"}, raise_most=90)
    play.run(20)
    assert play.function.by_hand() == "By hand: raising at 40 %"
    assert play.function.by_hand(75) == "By hand: raising at 75 %"
    assert play.run(30) == [("set", "heater", None, 75, 35)]
    assert play.shown == "30, setpoint 24, raising at 75 %, by hand"
    said = {"mode": "by_hand", "percent": 75, "only_on_off": False}
    assert play.context.details == said | {"gives": "raising at 75 %"}
    # No more than it's set to give at most
    assert play.function.by_hand(100) == "By hand: raising at 90 %"
    assert "once you press Resume" in play.function.set_setpoint(24)
    play.function.hold()
    assert play.run(30) == [("set", "heater", None, 90, 35)] and play.shown.endswith("held")
    play.function.by_hand(0)
    assert play.run(10) == [("off", "heater")]
    assert play.function.resume() == "It goes on"
    assert play.run(20) == [("set", "heater", None, 40, 35)]


def test_with_an_output_for_each_below_0_lowers(play):
    play.make("pid", kp=10, ki=0, direction="both", types={"heater": "pwm", "fan": "pwm"})
    assert play.function.by_hand(-30) == "By hand: lowering at 30 %"
    assert play.run(20) == [("off", "heater"), ("set", "fan", None, 30, 35)]
    assert play.context.details["percent"] == -30


@pytest.mark.parametrize("module", ["pid", "on_off"])
def test_the_one_that_raises_takes_nothing_below_0(play, module):
    play.make(module, types={"heater": "pwm"})
    with pytest.raises(ModuleError, match="Below 0 is for an output that lowers"):
        play.function.by_hand(-50)
    assert not play.function.hand


def test_the_one_that_lowers_takes_either_sign(play):
    play.make("pid", direction="lower", types={"fan": "pwm"})
    for typed in (40, -40):
        assert play.function.by_hand(typed) == "By hand: lowering at 40 %"


def test_a_bang_bang_control_sets_a_relay_on_or_off(play):
    play.make("on_off", below=0.5, above=0.5)
    with pytest.raises(ModuleError, match="only on or off"):
        play.function.by_hand(50)
    assert play.function.by_hand(100) == "By hand: raising"
    play.run(40)
    assert play.context.details["only_on_off"] is True
    assert play.run(40) == [("set", "heater", "on", None, 35)]
    play.function.resume()
    assert play.run(24) == [("off", "heater")]
    # A duty cycle can be any
    play.make("on_off", below=0.5, above=0.5, types={"heater": "pwm"})
    play.function.by_hand(35)
    assert play.run(40) == [("set", "heater", None, 35, 35)]


def test_one_output_that_does_both_by_hand(play):
    play.make("on_off", below=1, above=1, direction="one", one_output=HEATER, types={"heater": "pwm"})
    assert play.function.by_hand(70) == "By hand: the output at 70 %"
    assert play.run(20) == [("set", "heater", None, 70, 35)]
    with pytest.raises(ModuleError, match="takes 0 to 100"):
        play.function.by_hand(-10)


def test_by_hand_stops_without_a_measurement_and_a_setpoint(play):
    play.make("pid", setpoint_source="schedule", setpoint_method=PLAN, types={"heater": "pwm"})
    play.context.method_values["setpoint_method"] = MethodAnswer(what=Is.VALUE, value=24)
    play.function.by_hand(80)
    assert play.run(20) == [("set", "heater", None, 80, 35)]
    play.context.latest_values.clear()
    assert play.run() == [] and play.context.stands_down
    # It's by hand still, once there's one again
    assert play.run(20) == [("set", "heater", None, 80, 35)]
    play.context.method_values["setpoint_method"] = MethodAnswer(what=Is.FINISHED)
    assert play.run(20) == [("off", "heater")] and play.context.details == {"mode": "auto"}
    with pytest.raises(ModuleError, match="no setpoint now"):
        play.function.by_hand(80)


@pytest.mark.parametrize(("off", "goes_on"), [(300, True), (700, False)])
def test_by_hand_over_a_restart(play, off, goes_on):
    play.make("pid", kp=10, ki=0, types={"heater": "pwm"})
    play.run(20)
    play.function.by_hand(80)
    play.run()
    play.function.teardown()
    play.now += off
    context = FakeContext()
    context.run_state = json.loads(json.dumps(play.context.run_state))
    play.make("pid", context, kp=10, ki=0, types={"heater": "pwm"})
    assert play.run(20) == [("set", "heater", None, 80 if goes_on else 40, 35)]
    assert play.function.hand is goes_on


def test_the_integral_begins_with_what_was_given_by_hand(play):
    play.make("pid", kp=10, ki=0.5, types={"heater": "pwm"})
    play.function.by_hand(80)
    play.run(22)
    play.function.resume()
    # 20 of it are P's: there's no jump
    assert play.run(22, wait=0) == [("set", "heater", None, pytest.approx(80, abs=1), 35)]
    # Above the setpoint nothing goes on heating, and no more is kept than was given
    play.function.by_hand(80)
    play.run(60)
    play.function.resume()
    assert play.run(60) == [("off", "heater")]
    assert play.stored()[4] <= 80


# The PID


def test_an_output_on_or_off_is_on_for_its_part_of_the_period(play):
    play.make("pid", kp=10, ki=0)
    # 4 °C too cold at 10 % per °C: 40 % of 30 seconds
    assert play.run(20) == [("set", "heater", "on", None, pytest.approx(12))]
    assert play.shown == "20, setpoint 24, raising at 40 %"
    assert play.stored() == {0: 24, 1: 40, 3: 40, 4: 0, 5: 0}
    assert play.run(25) == [("off", "heater")]
    assert play.shown == "25, setpoint 24, off"


def test_a_duty_cycle_is_set_with_an_end_to_it(play):
    play.make("pid", kp=10, ki=0, raise_least=20, raise_most=60, types={"heater": "pwm"})
    # The period, and 5 seconds that it's late at most
    assert play.run(20) == [("set", "heater", None, 40, 35)]
    assert play.run(23) == [("set", "heater", None, 20, 35)]
    assert play.run(10) == [("set", "heater", None, 60, 35)]
    assert play.run(25) == [("off", "heater")]


def test_one_thats_never_off_is_so_only_while_it_works(play):
    play.make("pid", kp=10, ki=0, raise_least=20, raise_always=True, types={"heater": "pwm"})
    assert play.run(26) == [("set", "heater", None, 20, 35)]
    play.function.pause()
    assert play.run() == [] and play.context.stands_down == "Paused"
    play.function.resume()
    play.context.latest_values.clear()
    assert play.run() == [] and play.context.stands_down


def test_an_amount_is_a_part_of_the_most_and_the_time_of_the_last_one_is_kept(play):
    options = {"kp": 10, "ki": 0, "raise_amount": 5, "raise_dose": 1, "types": {"heater": "amount"}}
    play.make("pid", **options)
    assert play.run(20) == [("set", "heater", None, 2, None)]
    # 10 %: saved up to the smallest
    assert play.run(23) == [] and play.run(23) == [("set", "heater", None, 1, None)]
    # Not between two periods, nor by one that's started again before a period is over
    assert play.run(20, on_time=False, wait=5) == []
    context = play.context
    play.now -= 15
    play.make("pid", FakeContext(latest={_id("air"): 20.0}, state=context.state), **options)
    assert play.run() == [] and play.run() == [("set", "heater", None, 2, None)]
    # The computer was started anew: it isn't known when that was, so a period is waited
    play.boot.write_text("two")
    play.make("pid", FakeContext(latest={_id("air"): 20.0}, state=play.context.state), **options)
    assert play.run() == [] and play.run() == [("set", "heater", None, 2, None)]


def test_an_amount_isnt_left_out_after_a_run_that_took_long(play):
    options = {"direction": "both", "raise_amount": 5, "types": {"heater": "amount"}}
    play.make("pid", kp=10, ki=0, **options)
    off = play.context.outputs.off

    def slow(channel):
        play.now += 4
        return off(channel)

    play.context.outputs.off = slow
    given = [("off", "fan"), ("set", "heater", None, 2, None)]
    assert play.run(20, wait=26) == given
    # The next period begins 26 seconds after that one was over
    play.context.outputs.off = off
    assert play.run(20) == given


def test_an_amount_that_failed_counts_as_given(play):
    play.make("pid", kp=10, ki=0, raise_amount=5, types={"heater": "amount"})
    play.context.outputs.answer = Answer("failed", "The pump doesn't answer")
    assert play.run(20, wait=1) and play.shown.endswith("raising at 40 %. The pump doesn't answer")
    assert play.run(20) == []


def test_what_an_amount_needs(play):
    with pytest.raises(ModuleError, match="Set the most per run"):
        play.make("pid", types={"heater": "amount"})
    with pytest.raises(ModuleError, match="stays at it"):
        play.make("pid", raise_amount=5, types={"heater": About("amount", level=True)})


def test_the_one_that_isnt_wanted_goes_off_first(play):
    play.make("pid", kp=10, ki=0, direction="both", band=0.5, types={"heater": "pwm", "fan": "pwm"})
    assert play.run(20) == [("off", "fan"), ("set", "heater", None, 35, 35)]
    assert play.run(28) == [("off", "heater"), ("set", "fan", None, 35, 35)]
    assert play.shown.endswith("lowering at 35 %")
    assert play.run(24.2) == [("off", "heater"), ("off", "fan")]

    # While that one can't be off yet, the other isn't asked for
    play.run(20)
    answers = {"heater": Answer("waiting", "Its shortest time on", going_off=True)}
    outputs = play.context.outputs
    off = outputs.off
    outputs.off = lambda channel: (off(channel), answers.get(NAMES[channel.channel], Answer("done")))[1]
    assert play.run(28) == [("off", "heater")]
    assert play.shown.endswith("Its shortest time on")
    # One that something else wants on is no reason: that can last for hours
    answers["heater"] = Answer("waiting", "Heater is on: that's what Damp asks for")
    assert play.run(28) == [("off", "heater"), ("set", "fan", None, 35, 35)]
    assert play.shown.endswith("lowering at 35 %. Heater is on: that's what Damp asks for")
    answers.clear()
    assert play.run(28) == [("off", "heater"), ("set", "fan", None, 35, 35)]


def test_the_integral_doesnt_grow_for_an_output_that_doesnt_follow(play):
    def integral(**about):
        play.make("pid", FakeContext(), kp=1, ki=1, types={"heater": About("pwm", **about)})
        for _ in range(10):
            play.run(20)
        return play.stored()[4]

    assert integral() == pytest.approx(18) and integral(override="kyle") == 0
    # Nor for one that couldn't be switched on
    play.make("pid", FakeContext(), kp=1, ki=1, types={"heater": "pwm"})
    play.context.outputs.answer = Answer("waiting", "The tank is empty")
    for _ in range(10):
        play.run(20)
    assert play.stored()[4] == 0


def test_the_integral_over_a_restart(play):
    options = {"kp": 1, "ki": 1, "types": {"heater": "pwm"}}

    def again(after, boot="", **changed):
        """What it is in the first run after a stop of so many seconds."""
        play.make("pid", FakeContext(), **options)
        for _ in range(11):
            play.run(20)
        play.function.teardown()
        kept = json.loads(json.dumps(play.context.run_state))
        play.now += after
        if boot:
            play.boot.write_text(boot)
        context = FakeContext()
        context.run_state = kept
        context.latest_values[_id("other")] = 20.0
        play.make("pid", context, **options | changed)
        play.run(20)
        return play.stored()[4]

    assert again(60) == pytest.approx(20) and again(560) == pytest.approx(20)
    # Too long ago, of another output or measurement, or from before the computer was started
    assert again(700) == 0 and again(60, raise_output=FAN) == 0
    assert again(60, measurement=OTHER) == 0
    assert again(60, boot="two") == 0


def test_hold_pause_and_resume(play):
    play.make("pid", kp=10, ki=0, types={"heater": "pwm"})
    play.run(20)
    assert "Held" in play.function.hold() and play.context.again == 0
    assert play.run(10) == [("set", "heater", None, 40, 35)] and play.shown.endswith("raising at 40 %, held")
    # Without a measurement it goes off, and then on as it was held
    play.context.latest_values.clear()
    assert play.run() == [] and play.context.stands_down
    assert play.run(23) == [("set", "heater", None, 40, 35)]
    play.function.pause()
    assert play.run() == [] and play.shown == "Paused"
    with pytest.raises(ModuleError, match="resume it first"):
        play.function.hold()
    # Paused is kept, and held isn't
    context = FakeContext(latest={_id("air"): 20.0})
    context.run_state = dict(play.context.run_state)
    play.make("pid", context, kp=10, ki=0, types={"heater": "pwm"})
    assert play.run() == [] and play.context.stands_down == "Paused"
    play.function.resume()
    assert play.run() == [("set", "heater", None, 40, 35)]
    assert "wasn't" in play.function.resume()


def test_without_a_measurement(play):
    play.context.latest_values.clear()
    play.make("pid", max_age=60)
    # It has just begun: it may come yet
    assert play.run(wait=58) == [] and play.context.waits and play.context.again == 5
    assert play.run(wait=2) == [] and play.context.again == 2
    assert play.run() == [] and "no measurement" in play.problem and play.context.stands_down
    # Once it had one, that it's gone is a problem at once
    assert play.run(20) and play.problem == "" and not play.context.stands_down
    play.context.latest_values.clear()
    play.run()
    assert "no measurement" in play.problem and play.context.stands_down


def test_a_percentage_without_a_measurement(play):
    play.make("pid", without="percent", raise_without=30, types={"heater": "pwm"})
    play.run(20)
    play.context.latest_values.clear()
    assert play.run() == [("set", "heater", None, 30, 35)]
    assert play.shown == "Without a measurement: raising at 30 %" and "no measurement" in play.problem


def test_a_schedule_that_says_nothing_isnt_an_error(play):
    methods = play.context.method_values
    play.make("pid", setpoint_source="schedule", setpoint_method=PLAN)
    for what, said in ((Is.NOTHING, "no setpoint for now"), (Is.FINISHED, ""), (Is.NOT_STARTED, "hasn't started")):
        methods["setpoint_method"] = MethodAnswer(what)
        assert play.run(20) == [("off", "heater")]
        assert play.shown.startswith("Off: ") and said in play.shown and play.problem == ""
        assert play.stored() == {1: 0}
    methods["setpoint_method"] = MethodAnswer(Is.NO_VALUE, why="The method was deleted")
    play.run(20)
    assert play.context.waits == "No setpoint: The method was deleted"
    methods["setpoint_method"] = 22.0
    assert play.run(20)[0][:3] == ("set", "heater", "on")
    methods["setpoint_method"] = MethodAnswer(Is.NO_VALUE, why="The method was deleted")
    play.run(20)
    assert play.problem == "No setpoint: The method was deleted"


def test_its_setpoint_by_a_command(play):
    play.make("pid")
    assert play.function.set_setpoint(26) == "The setpoint is 26" and play.context.again == 0
    assert play.function.change_setpoint(-1.5) == "The setpoint is 24.5"
    assert play.context.saved_options == [{"setpoint": 26}, {"setpoint": 24.5}]
    play.context.method_values["setpoint_method"] = 21.0
    said = play.function.choose_method(SimpleNamespace(method="plan"))
    assert said == "The setpoint follows it: 21 now"
    for change in (play.function.set_setpoint, play.function.change_setpoint):
        with pytest.raises(ModuleError, match="under Methods"):
            change(1)


def test_the_gains_of_mycodo_8(play):
    play.make("pid")
    said = play.function.convert(10, 1, 5, 30, False)
    assert said == "Kp 33.33, Ki 6.67, Kd 8.33. Not saved" and not play.context.saved_options
    # A duty cycle was a part of the period there too
    play.make("pid", types={"heater": "pwm"})
    assert play.function.convert(10, 1, 5, 30, False) == said
    # An amount was in its own unit: at most 5 ml here
    play.make("pid", raise_amount=5, types={"heater": "amount"})
    assert "Saved" in play.function.convert(1, 0.1, 0.5, 30, True)
    assert play.context.saved_options == [{"kp": 20, "ki": 4, "kd": 5}]
    # Two that 100 % isn't the same of
    both = {"direction": "both", "types": {"heater": "amount", "fan": "amount"}}
    play.make("pid", raise_amount=5, lower_amount=5, **both)
    assert play.function.convert(1, 0.1, 0.5, 30, False) == "Kp 20, Ki 4, Kd 5. Not saved"
    play.make("pid", raise_amount=5, lower_amount=2, **both)
    assert "Kp 20, Ki 4, Kd 5, right for the output that raises it" in play.function.convert(1, 0.1, 0.5, 30, False)


def test_a_number_isnt_set_while_a_run_gives_the_setpoint(play):
    play.make("pid", setpoint_source="program", setpoint_program=PLAN, setpoint_run={"device": _id("tent")})
    play.context.method_values["setpoint_program"] = 24.0
    with pytest.raises(ModuleError, match="set a value in the Run a Program Function"):
        play.function.set_setpoint(25)
    # A schedule takes its place
    play.context.method_values["setpoint_method"] = 21.0
    assert play.function.choose_method(SimpleNamespace(method="plan")) == "The setpoint follows it: 21 now"
    assert play.context.saved_options[0]["setpoint_source"] == "schedule"


def test_at_least_is_no_more_than_at_most(play):
    # For an output that's on or off by now, "At least" isn't shown: it isn't refused
    found = Registry.with_builtin().get("function", "pid")
    found.cls.validate(found.validate({"raise_least": 30, "raise_most": 20}))
    play.make("pid", kp=10, ki=0, raise_least=30, raise_most=20, types={"heater": "pwm"})
    assert play.run(20) == [("set", "heater", None, 20, 35)]


@pytest.mark.parametrize("module", ["pid", "on_off"])
def test_the_same_output_cant_do_both(play, module):
    registry = Registry.with_builtin()
    found = registry.get("function", {"pid": "pid", "on_off": "bang_bang"}[module])
    options = found.validate({"direction": "both", "raise_output": FAN, "lower_output": FAN})
    with pytest.raises(ModuleError, match="can't both raise and lower"):
        found.cls.validate(options)
    # Only while both are used
    found.cls.validate(found.validate({"direction": "raise", "raise_output": FAN, "lower_output": FAN}))


# The bang-bang control


def test_it_goes_on_below_and_off_above(play):
    play.make("on_off", period=60, setpoint=24, below=0.5, above=1)
    on, off = [("set", "heater", "on", None, 66)], [("off", "heater")]
    assert [play.run(air) for air in (24, 23.5, 23.4, 24, 25, 25.1, 24, 23.4)] == [off, off, on, on, on, off, off, on]
    assert play.stored() == {0: 24, 1: 100}
    play.make("on_off", FakeContext(), period=60, direction="lower", setpoint=24, below=0.5, above=1)
    on, off = [("set", "fan", "on", None, 66)], [("off", "fan")]
    assert [play.run(air) for air in (24, 25, 25.1, 24, 23.5, 23.4, 24)] == [off, off, on, on, on, off, off]


def test_one_thats_on_isnt_switched_on_again_at_each_value(play):
    play.make("on_off", period=60, setpoint=24, below=0.5, above=1)
    on, asked = [("set", "heater", "on", None, 66)], play.context.outputs.asked
    assert play.run(20, wait=2) == on
    assert play.run(20.1, on_time=False, wait=2) == [] and play.run(20.2, on_time=False, wait=2) == []
    assert play.shown.endswith("raising")
    # The period's own run asks for longer
    assert play.run(20.3, wait=2) == on and play.run(20.3, on_time=False, wait=2) == []
    # Nothing is asked for any more after two runs that failed
    asked.clear()
    assert play.run(20.4, on_time=False, wait=2) == on
    # Nor when it was longer ago than a period, since the period's own run failed: it would go off
    assert play.run(20, wait=62) == on
    assert play.run(20, on_time=False, wait=2) == on and play.run(20, on_time=False, wait=2) == []
    # Who has overridden it is said at once
    play.context.outputs.channels[_id("heater")] = About("on_off", override="kyle")
    play.context.outputs.answer = Answer("waiting", "It's overridden by kyle")
    assert play.run(20, on_time=False, wait=2) == on and play.shown.endswith("overridden by kyle")
    play.context.outputs.channels.clear()
    play.context.outputs.answer = Answer("done")
    assert play.run(20, on_time=False, wait=2) == on and play.run(20, on_time=False, wait=2) == []
    # Off in between
    assert play.run(26, on_time=False) == [("off", "heater")] and play.run(20, on_time=False) == on
    # One that waits for something says what's so now, and one that failed is tried again by Mycodo
    play.context.outputs.answer = Answer("waiting", "The tank is empty")
    assert play.run(20, wait=2) == on and play.run(20, on_time=False, wait=2) == on
    play.context.outputs.answer = Answer("failed", "No answer")
    assert play.run(20, wait=2) == on and play.run(20, on_time=False) == []
    assert play.shown.endswith("raising. No answer")


def test_with_both_each_goes_on_until_the_setpoint(play):
    play.make("on_off", period=60, direction="both", setpoint=24, below=1, above=1)

    def at(air):
        play.run(air)
        return play.stored()[1], play.stored()[2]

    found = [at(air) for air in (23.5, 22.9, 23.9, 24, 24.9, 25.1, 24.1, 24, 22.5, 25.5)]
    neither, heats, cools = (0, 0), (100, 0), (0, 100)
    assert found == [neither, heats, heats, neither, neither, cools, cools, neither, heats, cools]


def test_a_duty_cycle_for_on_and_for_the_rest(play):
    types = {"fan": "pwm"}
    play.make("on_off", direction="lower", below=1, above=1, lower_on=80, lower_idle=20, types=types)
    assert play.run(24) == [("set", "fan", None, 20, 35)] and play.run(26) == [("set", "fan", None, 80, 35)]


def test_one_output_that_does_both(play):
    one = {"direction": "one", "one_output": FAN, "raise_output": None, "lower_output": None}
    play.make("on_off", period=60, setpoint=24, below=0.5, above=1, types={"fan": "pwm"}, **one)

    def at(air):
        ((_, _, _, percent, _),) = play.run(air)
        assert play.stored() == {0: 24, 3: percent}
        return percent

    # As far as the hysteresis goes on each side it's maintained, also on the way back
    assert [at(air) for air in (23.4, 23.5, 24, 25, 25.1, 24.9, 23.4)] == [90, 55, 55, 55, 20, 55, 90]
    assert play.shown.endswith("the output at 90 %")
    play.function.hold()
    assert at(30) == 90
    play.make("on_off", FakeContext(), below=1, above=1, one_maintain=0, one_decrease=100, types={"fan": "pwm"}, **one)
    assert play.run(24) == [("off", "fan")] and play.run(26) == [("set", "fan", None, 100, 35)]


def test_one_output_without_a_measurement(play):
    one = {"direction": "one", "one_output": FAN, "raise_output": None, "lower_output": None}
    options = {"below": 1, "above": 1, "without": "percent", "one_without": 40} | one
    play.make("on_off", types={"fan": "pwm"}, max_age=1, **options)
    play.run(20)
    play.context.latest_values.clear()
    assert play.run() == [("set", "fan", None, 40, 35)]
    assert play.shown == "Without a measurement: the output at 40 %"


def test_what_was_on_goes_on_after_a_short_stop(play):
    def after(seconds):
        play.make("on_off", FakeContext(), below=1, above=1)
        play.run(22)
        play.function.teardown()
        context = FakeContext()
        context.run_state = play.context.run_state
        play.now += seconds
        play.make("on_off", context, below=1, above=1)
        return play.run(24)[0][:3]

    assert after(60) == ("set", "heater", "on") and after(700) == ("off", "heater")


def test_its_hysteresis(play):
    found = Registry.with_builtin().get("function", "bang_bang")

    def check(**options):
        found.cls.validate(found.validate(options))

    check()
    check(below=0, above=1)
    with pytest.raises(ModuleError, match="has to be above 0"):
        check(below=0, above=0)
    with pytest.raises(ModuleError, match="on both sides"):
        check(below=0, above=1, direction="both")
    with pytest.raises(InvalidOptions):
        check(below=-1, above=1)


# Follow


def test_it_follows_on_and_off_and_a_percentage(play):
    methods = play.context.method_values
    play.make("follow", period=60, method=PLAN, output=FAN)
    methods["method"] = True
    assert play.run() == [("set", "fan", "on", None, 66)] and play.shown == "On"
    methods["method"] = False
    assert play.run() == [("off", "fan")] and play.shown == "Off"
    methods["method"] = 40.0
    with pytest.raises(ModuleError, match="on or off, and a percentage is followed"):
        play.run()
    play.make("follow", period=60, method=PLAN, output=FAN, least=20, most=80, types={"fan": "pwm"})
    assert play.run(wait=2) == [("set", "fan", None, 40, 66)] and play.shown == "40 %" and play.stored() == {0: 40}
    assert play.run(on_time=False) == []
    methods["method"] = 5.0
    assert play.run(on_time=False) == [("set", "fan", None, 20, 66)]
    methods["method"] = None
    assert play.run() == [("off", "fan")] and play.shown == "Off, the method has nothing for now"


def test_it_follows_a_measurement_by_two_points(play):
    options = {
        "source": "measurement",
        "measurement": AIR,
        "output": FAN,
        "from_value": 22,
        "from_percent": 20,
        "to_value": 30,
        "types": {"fan": "pwm"},
    }
    play.make("follow", **options)
    found = [play.run(air)[0][3] for air in (15, 22, 26, 30, 40)]
    assert found == [20, 20, 60, 100, 100] and play.shown == "100 %, 40"
    # The other way round: less the warmer it is
    play.make("follow", **options | {"from_value": 30, "to_value": 22})
    assert [play.run(air)[0][3] for air in (15, 26, 40)] == [100, 60, 20]
    found = Registry.with_builtin().get("function", "follow")
    with pytest.raises(ModuleError, match="two values are the same"):
        found.cls.validate(found.validate({"source": "measurement", "from_value": 22, "to_value": 22}))


def test_it_follows_a_measurement_thats_a_percentage(play):
    options = {"source": "measurement", "scale": "as_it_is", "measurement": AIR, "output": FAN}
    play.context.stored_units[_id("air")] = "percent"
    play.make("follow", types={"fan": "pwm"}, **options)
    assert play.run(35)[0][3] == 35
    play.context.stored_units[_id("air")] = "celsius"
    with pytest.raises(ModuleError, match="isn't a percentage"):
        play.run()


def test_an_amount_every_period(play):
    play.context.method_values["method"] = 50.0
    play.make("follow", period=60, method=PLAN, output=FAN, amount=10, types={"fan": "amount"})
    assert play.run() == [("set", "fan", None, 5, None)] and play.run(on_time=False) == []
    assert play.run() == [("set", "fan", None, 5, None)]


def test_without_a_value_and_paused(play):
    options = {"source": "measurement", "measurement": AIR, "output": FAN, "from_value": 20, "to_value": 30}
    play.make("follow", without="percent", without_percent=25, types={"fan": "pwm"}, **options)
    play.run(25)
    play.context.latest_values.clear()
    assert play.run()[0][3] == 25 and play.problem
    play.function.pause()
    assert play.run() == [] and play.context.stands_down == "Paused"


# A program with more values than one


def gives(value=66.0, what=Is.VALUE, step="Mash", cut=False, off=(), **others):
    stands = Stands("a", 1, 3, step, cut=cut, frozen=bool(off), attended=bool(off))
    return MethodAnswer(what, value if what is Is.VALUE else None, others=others, off=off, stands=stands)


TENT = {"device": _id("tent")}
BY_PLAN = {"setpoint_source": "program", "setpoint_program": PLAN, "setpoint_run": TENT}


def test_a_setpoint_is_one_of_the_programs_values(play):
    play.make("on_off", **BY_PLAN, setpoint_value="hot", setpoint_offset=5, below=1, above=1, direction="raise")
    plan = play.context.method_values
    plan["setpoint_program"] = gives(hot=78.0)
    assert play.goes(70) is True and "setpoint 78" in play.shown
    # The offset is for the program's own
    assert play.stored()[regulating.SETPOINT] == 78.0
    plan["setpoint_program"] = gives(hot=None)
    assert play.goes(70) is False and play.shown == 'Off: "Mash" has no setpoint for now'
    plan["setpoint_program"] = gives(what=Is.NOTHING, cut=True, hot=None)
    play.run(70)
    assert play.shown == 'Off: Mash, stands since Mycodo was off, waits for "Resume"'
    plan["setpoint_program"] = gives()
    play.run(70)
    assert "no value 'hot'" in play.problem


def test_where_a_step_has_none_its_the_programs_own(play):
    play.make("on_off", **BY_PLAN, setpoint_value="hot", setpoint_or_own=True, setpoint_offset=5, below=1, above=1)
    plan = play.context.method_values
    plan["setpoint_program"] = gives(hot=78.0)
    play.run(70)
    assert play.stored()[regulating.SETPOINT] == 78.0
    plan["setpoint_program"] = gives(hot=None)
    play.run(70)
    assert play.stored()[regulating.SETPOINT] == 71.0
    # The program stands: neither
    plan["setpoint_program"] = gives(what=Is.NOTHING, cut=True, hot=None)
    assert play.goes(20) is False


def test_a_step_says_how_much_the_output_gives(play):
    play.make("pid", **BY_PLAN, power_value="power", kp=10, ki=1, types={"heater": "pwm"}, direction="raise")
    plan = play.context.method_values
    plan["setpoint_program"] = gives(98.0, step="Boil", power=75.0)
    play.run(97)
    assert play.shown == "97, setpoint 98, raising at 75 %, as the program says"
    assert play.context.details["power"] == 75.0 and play.context.details["mode"] == "auto"
    assert play.stored()[regulating.RECORDED["raise"]] == 75.0
    # Whatever is measured, but not without a measurement
    play.run(120)
    assert play.function.gave == {"raise": 75.0}
    play.context.latest_values.clear()
    play.run()
    assert play.function.gave == {"raise": 0.0} and "no measurement" in play.problem
    # By hand is the user's word, and Resume gives it back to the program
    play.run(97)
    play.function.by_hand(40)
    play.run(97)
    assert play.function.gave == {"raise": 40.0} and play.shown.endswith("by hand")
    play.function.resume()
    play.run(97)
    assert play.function.gave == {"raise": 75.0}
    # A step without: it's held at the setpoint, and nothing is left of the boil
    plan["setpoint_program"] = gives(20.0, step="Chill", power=None)
    play.run(97)
    assert play.function.gave == {"raise": 0.0} and "power" not in play.context.details


@pytest.mark.parametrize("module", ["pid", "on_off"])
def test_a_power_thats_off_for_now_isnt_a_setpoint_to_hold(play, module):
    more = {"kp": 10, "ki": 1} if module == "pid" else {"below": 1, "above": 1}
    play.make(module, **BY_PLAN, power_value="power", types={"heater": "pwm"}, direction="raise", **more)
    plan = play.context.method_values
    plan["setpoint_program"] = gives(98.0, step="Boil", power=75.0)
    assert play.goes(80) is True
    # Frozen, where somebody should be there: with the setpoint held it would heat with all it has
    plan["setpoint_program"] = gives(98.0, step="Boil", power=None, off=("power",))
    assert play.goes(80) is False
    assert play.shown == "Off: it's frozen in a step where somebody should be there" and not play.problem
    with pytest.raises(ModuleError, match="Its outputs are off: it's frozen"):
        play.function.by_hand(40)
    # Held at nothing it would stay off once the program goes on
    with pytest.raises(ModuleError, match="Its outputs are off: it's frozen"):
        play.function.hold()
    # A step that has no power is held, frozen or not
    plan["setpoint_program"] = gives(98.0, step="Heat", power=None, off=("pump",))
    assert play.goes(80) is True


def test_a_power_that_the_output_cant_give_is_off_and_said(play):
    # Refused as it's saved: it's only so when the output is another one since
    play.make("on_off", **BY_PLAN, power_value="power", below=1, above=1, direction="raise")
    play.context.method_values["setpoint_program"] = gives(98.0, step="Boil", power=75.0)
    assert play.goes(80) is False
    assert play.problem.startswith("The program says 75 %. This output is only on or off here")


def test_power_without_a_setpoint(play):
    play.make("on_off", **BY_PLAN, power_value="heater", below=1, above=1, direction="raise")
    plan = play.context.method_values
    plan["setpoint_program"] = gives(what=Is.NOTHING, heater=True)
    assert play.goes(97) is True and play.shown == "97, raising, as the program says"
    assert regulating.SETPOINT not in play.stored()
    assert play.function.hold() and play.run(97) and play.function.gave == {"raise": 100.0}
    play.function.resume()
    plan["setpoint_program"] = gives(what=Is.NOTHING, heater=False)
    assert play.goes(97) is False
    plan["setpoint_program"] = gives(what=Is.NOTHING, heater=None)
    assert play.goes(97) is False and play.shown.startswith("Off")


def test_it_follows_another_value_of_the_program(play):
    play.make("follow", period=60, source="program", program=PLAN, run=TENT, value="pump", output=FAN)
    plan = play.context.method_values
    plan["program"] = gives(pump=True)
    assert play.goes() is True
    plan["program"] = gives(pump=None)
    assert play.goes() is False and play.shown == 'Off, "Mash" has nothing for now'
    plan["program"] = gives(pump=None, off=("pump",))
    assert play.goes() is False and play.shown == "Off, it's frozen in a step where somebody should be there"
