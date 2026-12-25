"""What an output should be at when several things want something of it."""

import pytest

from mycodo.daemon.demand import (
    ASKED,
    DEFAULT,
    HAND,
    KEEP_OFF,
    LIMIT,
    OFF,
    OVERRIDE,
    WAITING,
    Demand,
    Want,
)

ON = Want(True)


def at(amount):
    return Want(True, amount)


def shown(demand, now=0.0):
    decision = demand.decide(now)
    return decision.want, decision.source, decision.by


def test_on_while_any_function_asks():
    fan = Demand()
    fan.control("h", "Humidity PID")
    fan.control("t", "Temperature PID")
    assert shown(fan) == (OFF, ASKED, ("Humidity PID", "Temperature PID"))
    fan.ask("h", "Humidity PID", ON, 0)
    fan.ask("t", "Temperature PID", ON, 0)
    assert shown(fan) == (ON, ASKED, ("Humidity PID", "Temperature PID"))
    fan.withdraw("h")
    assert shown(fan) == (ON, ASKED, ("Temperature PID",))
    # Deactivated, or its sensor failed: nothing asks any more
    fan.leave("t")
    assert shown(fan) == (OFF, ASKED, ("Humidity PID",))
    fan.leave("h")
    assert shown(fan) == (OFF, DEFAULT, ())


def test_the_highest_duty_cycle_of_several():
    fan = Demand()
    fan.ask("h", "Humidity", at(30.0), 0)
    fan.control("t", "Temperature")
    fan.ask("t", "Temperature", at(55.0), 0)
    assert fan.decide(0).want == at(55.0)
    fan.ask("t", "Temperature", at(10.0), 1)
    assert fan.decide(1).want == at(30.0)


def test_kept_off_whoever_asks():
    pump = Demand(default=ON)
    pump.control("p", "Watering")
    pump.ask("p", "Watering", ON, 0)
    pump.keep_off("tank", "Tank empty", "the level is 2 cm")
    assert shown(pump) == (OFF, KEEP_OFF, ("Tank empty",))
    assert pump.kept_off_by() == [("Tank empty", "the level is 2 cm")] and pump.asking(0) == ["Watering"]
    # Also against a default state of on
    pump.leave("p")
    assert pump.decide(0).want == OFF
    # The rule fails: whether the tank is empty isn't known, so it stays off. Deactivated, it doesn't.
    pump.leave("tank", failed=True)
    assert pump.decide(0).want == OFF
    pump.leave("tank")
    assert shown(pump) == (ON, DEFAULT, ())
    # And when the rule knows that it isn't empty
    pump.keep_off("tank", "Tank empty", "not measured yet")
    pump.free("tank")
    assert pump.decide(0).want == ON


def test_of_several_asked_for_with_a_time_the_one_that_ends_last():
    light = Demand()
    light.ask("a", "A", ON, 0, lasts=600)
    light.ask("b", "B", ON, 60, lasts=300)
    assert (light.decide(60).until, light.decide(60).again) == (600, 360)
    light.ask("b", "B", ON, 100, lasts=900)
    assert light.decide(100).until == 1000
    assert shown(light, 700) == (ON, ASKED, ("B",))
    assert shown(light, 1000) == (OFF, DEFAULT, ())
    # The same one asks again: its request changes, there's no second one
    light.ask("c", "C", ON, 1000, lasts=600)
    light.ask("c", "C", ON, 1000, lasts=5)
    assert light.decide(1000).until == 1005


def test_when_it_goes_off_is_said_only_when_it_does():
    # Back to a default state of on, or on for another reason: the device isn't told a time
    light = Demand(default=ON)
    light.ask("a", "A", ON, 0, lasts=10)
    assert light.decide(0).until is None
    light = Demand()
    light.ask("a", "A", ON, 0, lasts=10)
    light.ask("b", "B", ON, 0)
    assert (light.decide(0).until, light.decide(0).again) == (None, 10)
    # Another duty cycle comes first: told when it does
    dimmer = Demand()
    dimmer.ask("a", "A", at(80.0), 0, lasts=10)
    dimmer.ask("b", "B", at(30.0), 0, lasts=20)
    assert dimmer.decide(0).until is None and dimmer.decide(0).again == 10
    assert dimmer.decide(10) == dimmer.decide(15) and dimmer.decide(10).until == 20


def test_a_function_that_works_and_doesnt_ask_means_off_also_with_a_default_of_on():
    pump = Demand(default=ON)
    pump.control("s", "Schedule")
    assert shown(pump) == (OFF, ASKED, ("Schedule",))
    # Its request can end by itself between two runs
    pump.ask("s", "Schedule", ON, 0, lasts=10)
    assert pump.decide(9).want == ON and pump.decide(10).want == OFF
    pump.leave("s", failed=True)
    assert shown(pump, 20) == (ON, DEFAULT, ())


def test_what_switches_through_actions_has_a_say_only_while_it_asks():
    # A default state of on, and only "off at 22:00": on until 22:00
    fan = Demand(default=ON)
    assert fan.decide(0).want == ON
    fan.ask("at", "Night", OFF, 100)
    assert shown(fan, 100) == (OFF, ASKED, ("Night",))
    # Without an end the last one counts, on or off
    fan.ask("day", "Day", ON, 200)
    assert shown(fan, 200) == (ON, ASKED, ("Day",))
    fan.ask("at", "Night", OFF, 300)
    assert shown(fan, 300) == (OFF, ASKED, ("Night",))
    # And doesn't come back when the last one is deactivated: the default state does
    fan.leave("at")
    assert shown(fan, 300) == (ON, DEFAULT, ())


def test_a_pid_that_asks_for_on_wins_over_an_actions_off():
    heater = Demand()
    heater.control("p", "PID")
    heater.ask("p", "PID", ON, 0)
    heater.ask("at", "Off at 22:00", OFF, 10)
    assert shown(heater, 10) == (ON, ASKED, ("PID",))
    heater.withdraw("p")
    assert heater.decide(10).want == OFF
    # And an Action's on counts beside a PID that doesn't ask: on while any asks
    heater.ask("at", "On at 6:00", ON, 20)
    assert shown(heater, 20) == (ON, ASKED, ("On at 6:00",))


def test_off_for_a_time_comes_before_an_earlier_on():
    fan = Demand()
    fan.ask("day", "Day", ON, 0)
    fan.ask("quiet", "Quiet", OFF, 10, lasts=60)
    assert shown(fan, 10) == (OFF, ASKED, ("Quiet",))
    assert shown(fan, 70) == (ON, ASKED, ("Day",))
    fan.ask("quiet", "Quiet", OFF, 100, lasts=60)
    fan.ask("day", "Day", ON, 110)
    assert fan.decide(110).want == ON
    # On for a time isn't ended by it: on while any asks
    fan.ask("day", "Day", ON, 120, lasts=30)
    fan.ask("quiet", "Quiet", OFF, 125, lasts=60)
    assert fan.decide(125).want == ON and fan.decide(150).want == OFF


def test_a_rule_asks_while_its_condition_holds():
    fan = Demand()
    fan.switch(ON, "kyle", 0)
    assert not fan.controlled(0)
    fan.ask("cold", "Too cold", OFF, 10, holds=True)
    assert fan.controlled(10) and shown(fan, 10) == (OFF, ASKED, ("Too cold",))
    fan.withdraw("cold")
    assert shown(fan, 20) == (ON, HAND, ("kyle",))
    # Another's Action without an end leaves a rule that holds as it is
    fan.ask("warm", "Too warm", ON, 30, holds=True)
    fan.ask("at", "Night", OFF, 40)
    assert shown(fan, 40) == (ON, ASKED, ("Too warm",))
    fan.withdraw("warm")
    assert shown(fan, 40) == (OFF, ASKED, ("Night",))


def test_the_users_order():
    heater = Demand(order=("first", "second"))
    for function in ("first", "second", "third"):
        heater.control(function, function)
    heater.ask("second", "second", ON, 0)
    heater.ask("third", "third", ON, 0)
    # The highest that works decides, off too
    assert shown(heater) == (OFF, ASKED, ("first",))
    # It can't know yet: the next one
    heater.control("first", "first", knows=False)
    assert shown(heater) == (ON, ASKED, ("second",))
    heater.withdraw("second")
    assert shown(heater) == (OFF, ASKED, ("second",))
    # It failed, or was paused: then the one that isn't in the order
    heater.leave("second", failed=True)
    assert shown(heater) == (ON, ASKED, ("third",))
    heater.leave("third")
    assert shown(heater) == (None, WAITING, ("first",))
    # One that switches through Actions decides while it asks, on and off
    light = Demand(default=ON, order=("night", "motion"))
    light.ask("motion", "Motion", ON, 0, lasts=60)
    light.ask("night", "Night", OFF, 0, lasts=30)
    assert shown(light, 0) == (OFF, ASKED, ("Night",))
    assert shown(light, 30) == (ON, ASKED, ("Motion",))
    # What keeps it off counts more than any order
    light.keep_off("rule", "Rule", "why")
    assert light.decide(30).source == KEEP_OFF


def test_one_that_cant_know_yet_leaves_the_channel_as_it_is():
    heater = Demand()
    heater.control("p", "PID", knows=False)
    assert shown(heater) == (None, WAITING, ("PID",))
    heater.ask("at", "On at 6:00", ON, 0, lasts=60)
    assert heater.decide(0).want == ON
    assert heater.decide(60).want is None
    heater.control("p", "PID")
    assert heater.decide(60).want == OFF


def test_a_function_started_again_keeps_its_request_a_moment():
    heater = Demand()
    heater.control("p", "PID")
    heater.ask("p", "PID", ON, 0)
    heater.lapse("p", 60)
    assert heater.decide(59).want == ON and heater.decide(60).want == OFF
    # Asked again in time: no off and on in between
    heater.ask("p", "PID", ON, 10)
    assert heater.decide(100).want == ON
    # What ends sooner still does
    heater.ask("p", "PID", ON, 100, lasts=5)
    heater.lapse("p", 160)
    assert heater.decide(105).want == OFF


def test_a_manual_override_comes_before_the_functions():
    heater = Demand(order=("p",))
    heater.control("p", "PID")
    heater.ask("p", "PID", ON, 0)
    assert heater.controlled(0)
    with pytest.raises(ValueError):
        heater.switch(OFF, "kyle", 0)
    heater.take_over(OFF, "kyle", 0, lasts=3600)
    assert shown(heater) == (OFF, OVERRIDE, ("kyle",)) and heater.decide(0).again == 3600
    assert shown(heater, 3600) == (ON, ASKED, ("PID",))
    heater.take_over(at(20.0), "kyle", 4000)
    assert heater.decide(9e9).want == at(20.0)
    heater.give_back()
    assert heater.decide(4000).want == ON


def test_an_override_against_what_keeps_it_off_is_asked_twice():
    pump = Demand()
    pump.control("p", "Watering")
    pump.take_over(ON, "kyle", 0)
    assert pump.decide(0).want == ON
    # The tank runs empty meanwhile: off, until the user says it's wanted anyway
    pump.keep_off("tank", "Tank empty", "the level is 2 cm")
    assert shown(pump) == (OFF, KEEP_OFF, ("Tank empty",))
    pump.take_over(ON, "kyle", 0, despite_keep_off=True)
    assert shown(pump) == (ON, OVERRIDE, ("kyle",))
    pump.take_over(OFF, "kyle", 0)
    assert shown(pump) == (OFF, OVERRIDE, ("kyle",))


def test_a_switch_by_hand_where_nothing_controls_it():
    light = Demand(default=ON)
    light.ask("at", "Evening", ON, 0)
    light.ask("m", "Motion", ON, 0, lasts=60)
    light.switch(OFF, "kyle", 10)
    # In place of what the Actions asked for
    assert shown(light, 10) == (OFF, HAND, ("kyle",)) and light.asking(10) == []
    # Until the next one
    light.ask("m", "Motion", ON, 20, lasts=60)
    assert shown(light, 20) == (ON, ASKED, ("Motion",)) and shown(light, 80) == (OFF, HAND, ("kyle",))
    light.ask("at", "Evening", ON, 90)
    light.leave("at")
    assert shown(light, 90) == (ON, DEFAULT, ())
    # On for a time is off afterwards, whatever the default state
    light.switch(ON, "kyle", 100, lasts=5)
    assert light.decide(100).until == 105 and shown(light, 105) == (OFF, HAND, ("kyle",))
    # A Function that controls it takes it over, and leaves the default state behind
    light.control("s", "Schedule")
    light.leave("s")
    assert shown(light, 110) == (ON, DEFAULT, ())


@pytest.mark.parametrize("default", [OFF, ON])
def test_after_its_longest_time_on_it_rests(default):
    pump = Demand(default=default, rest=600)
    pump.control("p", "PID")
    pump.ask("p", "PID", ON, 0)
    pump.ran_out(100)
    assert shown(pump, 100) == (OFF, LIMIT, ()) and pump.decide(100).again == 700
    assert not pump.stays_off
    # Then what's asked for counts again, or the default state
    assert pump.decide(700).want == ON
    pump.ran_out(800)
    pump.leave("p")
    assert pump.decide(1399).want == OFF and shown(pump, 1400) == (default, DEFAULT, ())


def test_without_a_rest_it_stays_off_until_a_user_says_so():
    pump = Demand(default=ON)
    pump.ran_out(100)
    assert pump.stays_off and shown(pump, 9e9) == (OFF, LIMIT, ())
    pump.end_limit()
    assert pump.decide(100).want == ON


def test_a_user_who_switches_it_on_during_a_rest_ends_it():
    pump = Demand(rest=600)
    pump.switch(ON, "kyle", 0)
    pump.ran_out(100)
    # On by hand isn't asked for again by itself
    assert shown(pump, 700) == (OFF, DEFAULT, ())
    pump.ran_out(800)
    pump.switch(OFF, "kyle", 810)
    assert pump.decide(810).source == LIMIT
    pump.switch(ON, "kyle", 820)
    assert shown(pump, 820) == (ON, HAND, ("kyle",))
    # An override does too, and one that ran into the limit counts again after the rest
    pump.control("p", "PID")
    pump.ran_out(900)
    pump.take_over(ON, "kyle", 910)
    assert pump.decide(910).want == ON
    pump.ran_out(1000)
    assert pump.decide(1000).want == OFF and pump.decide(1600).want == ON
