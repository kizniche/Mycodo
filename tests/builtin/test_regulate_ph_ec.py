"""Regulate pH and EC: doses in a simulated tank, and everything that can be wrong with one."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from mycodo.builtin.functions import regulate_ph_ec
from mycodo.control import dosing
from mycodo.methods import Answer as MethodAnswer
from mycodo.methods import Is
from mycodo.module import About, Answer, ModuleError, Reading
from mycodo.module.testing import FakeContext, FakeOutputs, create
from mycodo.registry import Registry

PH, EC = "00000000-0000-4000-8000-000000000001", "00000000-0000-4000-8000-000000000002"
PUMPS = {
    key: f"00000000-0000-4000-8000-0000000001{number:02}"
    for number, key in enumerate(("ph_raise", "ph_lower", "ec_a", "ec_b", "ec_c", "ec_d"))
}
KEYS = {channel: key for key, channel in PUMPS.items()}
CHANNEL = {key: number for number, key in enumerate(PUMPS)}


class Pumps(FakeOutputs):
    """Pumps with their bottles: what one gives goes into the tank."""

    def __init__(self, tank):
        super().__init__()
        self.tank = tank
        # What each answers instead of "done", and the bottles that are empty
        self.answers, self.empty = {}, set()
        self.given = []

    def set(self, channel, state=None, amount=None, duration=None, going_on=False, lapses=None):
        super().set(channel, state, amount, duration)
        key = KEYS[channel.channel]
        if key in self.answers:
            return self.answers[key]
        dose = duration if amount is None else amount
        self.given.append((round(self.tank.now), key, dose))
        if key not in self.empty:
            self.tank.add(key, dose)
        # A fake one is asked whether it's still at it only where a test says so
        self.states[channel.channel] = "off"
        return Answer("done")


class Tank:
    """50 liters of water, a clock, and sensors that measure once a minute."""

    def __init__(self, monkeypatch, ph=5.85, ec=1000.0):
        self.now, self.ph, self.ec = 10_000.0, ph, ec
        self.boot, self.clock_off = "one", 0.0
        self.context = self.function = None
        # The sensors that are broken: gone, or stuck at a value
        self.gone, self.stuck = set(), {}
        self.measured = {}
        clock = SimpleNamespace(monotonic=lambda: self.now, time=lambda: 1.8e9 + self.now + self.clock_off)
        tank = self

        class Now(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.fromtimestamp(1.8e9 + tank.now + tank.clock_off, tz)

        up = SimpleNamespace(
            now=lambda: SimpleNamespace(plain=lambda: [self.boot, self.now]),
            since=lambda saved: max(self.now - saved[1], 0.0) if saved and saved[0] == self.boot else None,
        )
        monkeypatch.setattr(regulate_ph_ec, "time", clock)
        monkeypatch.setattr(regulate_ph_ec, "datetime", Now)
        monkeypatch.setattr(dosing, "time", clock)
        monkeypatch.setattr(dosing, "uptime", up)

    def add(self, key, dose):
        if key.startswith("ph"):
            self.ph += (0.05 if key == "ph_raise" else -0.05) * dose
        else:
            self.ec += 20 * dose

    def measure(self):
        for which, value in ((PH, self.ph), (EC, self.ec)):
            if which not in self.gone:
                self.measured[which] = (self.stuck.get(which, value), self.now)

    def reading(self, measurement, max_age=None):
        found = self.measured.get(measurement.measurement)
        if found is None or (max_age is not None and self.now - found[1] > max_age):
            return None
        return Reading(found[0], datetime.now(UTC), self.now - found[1])

    def make(self, pumps=PUMPS, types=None, context=None, **options):
        self.context = context or FakeContext()
        self.context.reading = self.reading
        self.context.period = options.pop("period", 300.0)
        self.outputs = self.context.outputs = Pumps(self)
        for key, about in (types or {}).items():
            self.outputs.channels[PUMPS[key]] = about
        options = {
            "ph_measurement": {"measurement": PH},
            "ec_measurement": {"measurement": EC},
            "ec_setpoint": 1000,
            "ec_hysteresis": 100,
            **{f"{key}_output": {"channel": PUMPS[key]} for key in pumps},
        } | options
        self.function = create(regulate_ph_ec.RegulatePHEC, options, self.context)
        self.function.setup()
        return self

    def again(self, **options):
        """Mycodo is started again: only what was saved is there."""
        after = FakeContext(state=dict(self.context.state))
        after.run_state = dict(self.context.run_state)
        return self.make(context=after, **options)

    def run(self, seconds):
        """Let time pass: the sensors measure every minute, and it's run at each value and when it asked for it."""
        end, asked = self.now + seconds, None
        measures = self.now
        while True:
            self.now = min(one for one in (measures, asked, end) if one is not None)
            if self.now >= measures:
                self.measure()
                measures += 60
            self.context.again = None
            self.function.run()
            asked = self.now + max(self.context.again, 0.01) if self.context.again is not None else None
            if self.now >= end:
                return self

    @property
    def given(self):
        return self.outputs.given

    def dosed(self):
        return [key for _, key, _ in self.given]

    @property
    def problem(self):
        return self.context.problems[-1]


@pytest.fixture
def tank(monkeypatch):
    return Tank(monkeypatch)


def test_in_range_nothing_is_given(tank):
    tank.make().run(3600)
    assert tank.given == [] and tank.problem == "" and tank.context.lists_run == []
    assert tank.context.shown.startswith("pH 5.85 (in range from 5.5 to 6.2). EC 1000 (in range from 900 to 1100)")


def test_acid_is_given_every_period_until_the_ph_is_in_range(tank):
    # 6.4, 6.3, 6.2: two doses of 2 s
    tank.ph = 6.4
    tank.make().run(3600)
    assert tank.dosed() == ["ph_lower", "ph_lower"]
    first, second = (when for when, _, _ in tank.given)
    assert first == 10_000 and 300 <= second - first <= 361
    assert tank.ph == pytest.approx(6.2)
    assert tank.outputs.calls[0] == ("set", PUMPS["ph_lower"], "on", None, 2.0)
    # Each dose is recorded, as seconds here
    assert [values for values, _ in tank.context.stored] == [{7: 2.0}, {7: 2.0}]
    assert "4 s of acid in 2 doses since" in tank.context.shown


def test_base_is_given_when_the_ph_is_too_low_and_a_pump_gives_a_volume(tank):
    tank.ph = 5.45
    tank.make(types={"ph_raise": About("amount")}, ph_raise_volume=1).run(900)
    assert tank.dosed() == ["ph_raise"] and tank.outputs.calls[0] == ("set", PUMPS["ph_raise"], None, 1.0, None)
    assert [values for values, _ in tank.context.stored] == [{0: 1.0}]
    assert "1 mL of base in 1 dose since" in tank.context.shown


def test_a_ph_in_the_danger_range_comes_before_the_nutrients_and_they_before_the_ph(tank):
    tank.ph, tank.ec = 7.15, 870
    tank.make(pumps=("ph_lower", "ec_a")).run(3600)
    # 7.15 and 7.05 are dangerous, then the EC is raised by 40 once, and then the pH goes on
    assert tank.dosed()[:4] == ["ph_lower", "ph_lower", "ec_a", "ph_lower"]
    assert tank.context.lists_run == ["danger"]
    assert tank.context.actions_run[0]["message"] == "The pH is dangerously high: 7.15"
    assert tank.context.actions_run[0]["value"] == 7.15


def test_the_nutrients_are_given_one_after_the_other(tank):
    tank.ec = 850
    tank.make(ec_a_seconds=1, ec_b_seconds=3, ec_wait=30).run(290)
    times = {key: when - 10_000 for when, key, _ in tank.given}
    assert list(times) == ["ec_a", "ec_b", "ec_c", "ec_d"]
    # Each from when the one before it is over
    assert times == {"ec_a": 0, "ec_b": 31, "ec_c": 64, "ec_d": 96}
    assert {key: dose for _, key, dose in tank.given} == {"ec_a": 1, "ec_b": 3, "ec_c": 2, "ec_d": 2}


def test_without_a_wait_the_next_one_still_waits_until_the_one_before_it_is_over(tank):
    tank.ec = 850
    tank.make(ec_wait=0).run(100)
    assert [when - 10_000 for when, _, _ in tank.given] == [0, 2, 4, 6]


def test_a_pump_that_says_when_its_done_is_waited_for(tank):
    tank.ec = 850
    about = About("amount", reports=True)
    tank.make(pumps=("ec_a", "ec_b"), types={"ec_a": about, "ec_b": about}, ec_wait=5)
    tank.run(0)
    tank.outputs.states[PUMPS["ec_a"]] = 2.0
    tank.run(60)
    assert tank.dosed() == ["ec_a"]
    tank.outputs.states[PUMPS["ec_a"]] = "off"
    tank.run(2)
    assert tank.dosed() == ["ec_a", "ec_b"]


def test_the_next_dose_waits_for_a_measurement_from_after_the_last_one(tank):
    tank.ph = 6.5
    tank.make(ph_max_age=3000, ec_max_age=3000)
    tank.run(0)
    assert tank.dosed() == ["ph_lower"]
    # The sensor stops: what it measured last is still new enough, and from before the dose
    tank.gone = {PH}
    tank.run(1200)
    assert tank.dosed() == ["ph_lower"] and "Waits for a new measurement" in tank.context.shown
    tank.gone = set()
    tank.run(60)
    assert tank.dosed() == ["ph_lower", "ph_lower"]


def test_it_stops_giving_what_changes_nothing_until_it_is_told_to_go_on(tank):
    tank.ph = 6.4
    tank.make(effect_doses=4)
    tank.outputs.empty = {"ph_lower"}
    tank.run(7200)
    assert tank.dosed() == ["ph_lower"] * 4
    said = "Stopped giving acid: after 4 doses, the pH is still 6.4. Is the bottle empty?"
    assert tank.problem == said
    assert tank.context.lists_run == ["stopped"] and tank.context.actions_run[0]["message"] == said
    # Nutrients are given all the same, and it stays stopped over a restart and when the pH was fine for a while
    tank.ec = 890
    tank.run(600)
    assert "ec_a" in tank.dosed()
    tank.again(effect_doses=4).run(3600)
    tank.ph = 5.9
    tank.run(600)
    tank.ph = 6.4
    tank.run(600)
    assert "ph_lower" not in tank.dosed() and tank.problem == said
    assert tank.function.dose_again() == "It gives doses again"
    tank.run(900)
    assert tank.ph == pytest.approx(6.2) and tank.problem == ""
    assert tank.function.dose_again() == "Nothing was stopped"


def test_doses_that_do_a_little_go_on(tank):
    # Each changes the pH by 0.05: 0.1 together in two
    tank.ph = 6.9
    tank.make(effect_doses=3, ph_lower_seconds=1).run(3 * 3600)
    assert tank.ph == pytest.approx(6.2) and len(tank.given) == 14 and tank.problem == ""


def test_a_stuck_ec_sensor_ends_the_nutrients(tank):
    tank.stuck = {EC: 500.0}
    tank.make(effect_doses=5).run(10 * 3600)
    assert tank.dosed() == ["ec_a", "ec_b", "ec_c", "ec_d"] * 5
    assert tank.problem.startswith("Stopped giving nutrients: after 5 doses, the EC is still 500")


def test_it_is_never_stopped_with_0(tank):
    tank.ph = 6.4
    tank.make(effect_doses=0)
    tank.outputs.empty = {"ph_lower"}
    tank.run(7200)
    assert len(tank.given) > 15 and tank.problem == ""


def test_without_one_measurement_the_other_goes_on(tank):
    tank.ph, tank.gone = 6.4, {EC}
    tank.make().run(3600)
    assert tank.dosed() == ["ph_lower", "ph_lower"]
    # It waited for the first value for as long as one counts
    assert tank.given[0][0] - 10_000 >= 360
    assert tank.problem == "There's no measurement of the EC that's new enough"
    assert tank.context.lists_run == ["missing"]
    # Told once, and again when it's gone another time
    tank.gone = set()
    tank.run(900)
    assert tank.problem == "" and tank.context.lists_run == ["missing"]
    tank.gone = {EC}
    tank.run(1200)
    assert tank.context.lists_run == ["missing", "missing"]


def test_it_tells_again_after_a_time(tank):
    tank.ec = 1500
    tank.make(tell_again=7200).run(5 * 3600)
    assert tank.given == [] and tank.context.lists_run == ["ec_high"] * 3
    tank.again(tell_again=0).run(3600)
    assert tank.context.lists_run == []


def test_either_measurement_can_be_left_out(tank):
    tank.ph, tank.ec = 6.4, 850
    tank.make(pumps=("ph_lower",), ec_measurement=None, ec_setpoint=None, ec_hysteresis=None).run(900)
    assert set(tank.dosed()) == {"ph_lower"} and "EC" not in tank.context.shown
    tank.ph, tank.ec = 6.4, 850
    tank.make(pumps=("ec_a",), ph_measurement=None).run(900)
    assert set(tank.dosed()) == {"ec_a"} and "pH" not in tank.context.shown


def test_a_dose_that_was_not_given_is_not_counted_and_tried_again(tank):
    tank.ph = 6.4
    tank.make()
    tank.outputs.answers = {"ph_lower": Answer("waiting", "kyle has overridden it")}
    tank.run(700)
    assert tank.given == [] and tank.context.stored == [] and "dose" not in tank.context.shown
    assert tank.problem == "Acid wasn't given: kyle has overridden it"
    # It isn't to be given later by itself
    assert tank.outputs.calls[1] == ("release", PUMPS["ph_lower"])
    tank.outputs.answers = {}
    tank.run(700)
    assert tank.dosed() == ["ph_lower", "ph_lower"] and tank.problem == ""


def test_a_nutrient_that_was_not_given_is_caught_up_before_the_others_go_on(tank):
    tank.ec = 500
    tank.make(pumps=("ec_a", "ec_b"))
    tank.outputs.answers = {"ec_b": Answer("failed", "It doesn't answer")}
    tank.run(1500)
    # A isn't given on and on without B
    assert tank.dosed() == ["ec_a"] and tank.problem == "Nutrient B wasn't given: It doesn't answer"
    tank.outputs.answers = {}
    tank.run(700)
    assert tank.dosed()[:4] == ["ec_a", "ec_b", "ec_a", "ec_b"]


def test_a_relay_with_a_longer_shortest_time_is_refused(tank):
    tank.ph = 6.4
    tank.make(types={"ph_lower": About("on_off", min_on=10)}).run(60)
    assert tank.given == [] and tank.problem == "Acid wasn't given: its output is on for 10 s at least"


def test_no_more_than_the_most_per_day(tank):
    tank.ph = 9.0
    tank.make(pumps=("ph_lower",), ph_lower_most_seconds=5).run(3600)
    assert len(tank.given) == 2
    assert tank.problem == "No more acid today: that's the most per day"
    assert tank.context.lists_run == ["danger", "stopped"]
    # Also over a restart, and after the totals were reset
    tank.again(pumps=("ph_lower",), ph_lower_most_seconds=5)
    tank.function.reset_totals("all")
    tank.run(12 * 3600)
    assert tank.given == []
    tank.run(13 * 3600)
    assert len(tank.given) == 2


def test_the_day_is_not_over_sooner_when_the_computer_was_started_and_its_clock_is_not_right(tank):
    tank.ph = 9.0
    tank.make(pumps=("ph_lower",), ph_lower_most_seconds=5).run(3600)
    tank.boot = "two"
    after = FakeContext(state=dict(tank.context.state))
    after.clock_right = False
    tank.make(context=after, pumps=("ph_lower",), ph_lower_most_seconds=5).run(20 * 3600)
    assert tank.given == []
    tank.run(6 * 3600)
    assert len(tank.given) == 2


def test_a_restart_gives_nothing_again_before_the_period_is_over(tank):
    tank.ph = 6.5
    tank.make().run(0)
    assert len(tank.given) == 1
    tank.now += 30
    tank.again().run(200)
    assert tank.given == []
    tank.run(200)
    assert len(tank.given) == 1
    # And what was given is still counted
    assert "4 s of acid in 2 doses" in tank.context.shown


def test_paused_it_gives_nothing_and_leaves_the_pumps_to_the_user(tank):
    tank.ph = 6.5
    tank.make()
    assert tank.function.resume() == "It wasn't paused"
    assert tank.function.pause() == "Paused"
    tank.run(3600)
    assert tank.given == [] and tank.context.stands_down == "Paused" and tank.context.shown == "Paused"
    tank.again().run(600)
    assert tank.given == []
    # What was given by hand has to mix first, and to be measured
    assert tank.function.resume().startswith("It goes on, and waits for a period first")
    tank.run(240)
    assert tank.given == []
    tank.run(120)
    assert tank.dosed() == ["ph_lower"]


def test_after_an_activation_only_what_is_measured_from_then_on_counts(tank):
    tank.ph = 6.5
    tank.measure()
    tank.now += 30
    # Something was given by hand, and then it's activated
    tank.make().function.run()
    assert tank.given == [] and "Waits for a new measurement" in tank.context.shown
    tank.ph = 6.0
    tank.run(900)
    assert tank.given == []


def test_without_a_setpoint_nothing_is_given_in_the_danger_range_either(tank):
    tank.ph = 8.0
    tank.make(ph_setpoint_source="schedule", ph_setpoint_method={"method": PH}, ph_setpoint=None)
    tank.context.method = lambda option: MethodAnswer(Is.NOTHING)
    tank.run(3600)
    assert tank.given == [] and tank.context.lists_run == ["danger"]
    # The EC has one, and is looked after
    tank.ec = 850
    tank.run(600)
    assert set(tank.dosed()) == {"ec_a", "ec_b", "ec_c", "ec_d"}


def test_the_rest_of_the_nutrients_is_not_given_once_the_setpoint_is_gone(tank):
    tank.ec = 850
    tank.make(ec_setpoint_source="schedule", ec_setpoint_method={"method": PH}, ec_setpoint=None)
    tank.context.method = lambda option: MethodAnswer(Is.VALUE, 1000.0)
    tank.run(10)
    tank.context.method = lambda option: MethodAnswer(Is.NOTHING)
    tank.run(3600)
    assert tank.dosed() == ["ec_a"]


def test_a_dose_that_failed_may_have_been_given_and_ends_it_all_the_same(tank):
    tank.ph, tank.stuck = 6.4, {PH: 6.4}
    tank.make(effect_doses=4)
    tank.outputs.answers = {"ph_lower": Answer("failed", "It doesn't answer")}
    tank.run(7200)
    tried = [call for call in tank.outputs.calls if call[0] == "set"]
    assert len(tried) == 4 and tank.context.stored == [] and "of acid in" not in tank.context.shown
    said = "Stopped giving acid: after 4 doses, 4 of which failed, the pH is still 6.4. Is the pump working?"
    assert tank.problem == said
    # The nutrients, of which each is tried
    tank.ph, tank.stuck, tank.ec = 5.8, {}, 500
    tank.make(effect_doses=3, pumps=("ec_a", "ec_b"))
    tank.outputs.answers = {key: Answer("failed", "It doesn't answer") for key in PUMPS}
    tank.run(7200)
    assert len([call for call in tank.outputs.calls if call[0] == "set"]) == 6
    assert tank.problem.startswith("Stopped giving nutrients: after 3 doses, 3 of which failed")


def test_a_dose_that_failed_counts_for_the_most_per_day(tank):
    tank.ph = 9.0
    tank.make(pumps=("ph_lower",), ph_lower_most_seconds=5)
    tank.outputs.answers = {"ph_lower": Answer("failed", "It doesn't answer")}
    tank.run(7200)
    assert len([call for call in tank.outputs.calls if call[0] == "set"]) == 2
    assert tank.problem == "No more acid today: that's the most per day"


def test_an_overridden_pump_does_not_count_for_anything(tank):
    tank.ph = 9.0
    tank.make(pumps=("ph_lower",), ph_lower_most_seconds=5, effect_doses=3)
    tank.outputs.answers = {"ph_lower": Answer("waiting", "kyle has overridden it")}
    tank.run(7200)
    assert tank.problem == "Acid wasn't given: kyle has overridden it"
    tank.outputs.answers = {}
    tank.run(900)
    assert len(tank.given) == 2


def test_a_time_by_a_clock_that_is_not_right_is_not_gone_by_later(tank):
    tank.ph = 9.0
    context = FakeContext()
    context.clock_right = False
    tank.clock_off = -30 * 86400
    tank.make(context=context, pumps=("ph_lower",), ph_lower_most_seconds=5).run(600)
    assert len(tank.given) == 2
    # Started anew, and the clock has the time from the network by now
    tank.boot, tank.clock_off = "two", 0.0
    tank.again(pumps=("ph_lower",), ph_lower_most_seconds=5).run(3600)
    assert tank.given == []


def test_a_second_stop_is_told_of_after_it_was_turned_off_in_between(tank):
    tank.ph, tank.stuck = 6.4, {PH: 6.4}
    tank.make(effect_doses=2).run(1800)
    assert tank.context.lists_run == ["stopped"]
    tank.again(effect_doses=0).run(600)
    assert tank.given != []
    tank.again(effect_doses=2).run(1800)
    assert tank.context.lists_run == ["stopped"]


def test_the_setpoint_follows_a_schedule_and_nothing_is_done_where_it_has_none(tank):
    tank.ec = 850
    tank.make(ec_setpoint_source="schedule", ec_setpoint_method={"method": PH}, ec_setpoint=None)
    tank.context.method_values = {"ec_setpoint_method": MethodAnswer(Is.NOTHING)}
    tank.context.method = lambda option: tank.context.method_values["ec_setpoint_method"]
    tank.run(900)
    assert tank.given == [] and tank.problem == ""
    tank.context.method_values = {"ec_setpoint_method": MethodAnswer(Is.NO_VALUE, why="It was deleted")}
    tank.run(600)
    assert tank.given == [] and tank.problem == "EC Setpoint: It was deleted"
    tank.context.method_values = {"ec_setpoint_method": MethodAnswer(Is.VALUE, 1600.0)}
    tank.run(600)
    assert "ec_a" in tank.dosed() and "in range from 1500 to 1700" in tank.context.shown


def test_totals_are_counted_by_what_each_pump_gives_and_reset(tank):
    tank.ph, tank.ec = 6.3, 870
    tank.make(pumps=("ph_lower", "ec_a"), types={"ph_lower": About("amount")}).run(1200)
    assert "2 mL of acid in 1 dose" in tank.context.shown
    assert "2 s of nutrient A in 1 dose" in tank.context.shown
    assert tank.function.reset_totals("ph_lower") == "Counts from 0 again"
    tank.run(0)
    assert "of acid in" not in tank.context.shown and "of nutrient A in" in tank.context.shown


@pytest.mark.parametrize(
    "options, said",
    [
        ({"ph_raise_output": {"channel": PUMPS["ph_lower"]}}, "an output of its own"),
        ({"ph_hysteresis": 0}, "more than 0"),
        ({"ph_danger_low": 7.5}, "below the high end"),
        ({"ph_danger_low": 5.6}, "outside"),
    ],
)
def test_settings_that_cannot_work(options, said):
    found = Registry.with_builtin().get("function", "regulate_ph_ec")
    works = {"ph_measurement": {"measurement": PH}, "ec_measurement": {"measurement": EC}, "ec_setpoint": 1000}
    works |= {"ec_hysteresis": 100} | {f"{key}_output": {"channel": channel} for key, channel in PUMPS.items()}
    found.cls.validate(found.validate(works))
    with pytest.raises(ModuleError, match=said):
        found.cls.validate(found.validate(works | options))


def test_it_says_what_is_not_chosen_yet_when_it_is_activated_and_not_when_it_is_added(tank):
    found = Registry.with_builtin().get("function", "regulate_ph_ec")
    found.cls.validate(found.validate({}))
    with pytest.raises(ModuleError, match="Choose the measurement"):
        tank.make(ph_measurement=None, ec_measurement=None, ec_setpoint=None, ec_hysteresis=None)
    with pytest.raises(ModuleError, match="at least one pump"):
        tank.make(pumps=())
    with pytest.raises(ModuleError, match="for a measurement that's chosen too"):
        tank.make(pumps=("ec_a",), ec_measurement=None, ec_setpoint=None, ec_hysteresis=None)


def test_an_output_that_stays_at_its_level_and_a_dose_of_nothing_are_refused(tank):
    with pytest.raises(ModuleError, match="set to a level"):
        tank.make(types={"ec_a": About("amount", level=True)})
    with pytest.raises(ModuleError, match="Set how much one dose of nutrient A is"):
        tank.make(ec_a_seconds=0)
