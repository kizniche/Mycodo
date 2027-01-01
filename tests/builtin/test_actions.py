"""The Actions that come with Mycodo, and the Function that only runs its Actions."""

import logging
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from mycodo.builtin.actions import activate, command, log, message, output, ramp, wait
from mycodo.builtin.functions import run_actions
from mycodo.daemon.actions import TAKES_MORE, limit_of
from mycodo.module import About, Answer, ModuleError
from mycodo.module.testing import FakeContext, create
from mycodo.registry import InvalidOptions, Registry
from mycodo.registry.options import missing_required

ID = "0b0e7f0c-7d3e-4d7e-9b46-3f1a2c5d6e70"
PUMP_ID, PROBE_ID = "1b0e7f0c-7d3e-4d7e-9b46-3f1a2c5d6e71", "2b0e7f0c-7d3e-4d7e-9b46-3f1a2c5d6e72"
FAN, PUMP, PROBE = {"channel": ID}, {"device": PUMP_ID}, {"device": PROBE_ID}


def test_they_load_with_the_other_modules_that_come_with_mycodo():
    registry = Registry.with_builtin()
    assert registry.problems == {}
    assert sorted(module.id for module in registry.all("action")) == [
        "activate",
        "command",
        "log",
        "message",
        "output",
        "ramp",
        "wait",
    ]
    assert sorted(module.id for module in registry.all("function")) == [
        "at_time",
        "bang_bang",
        "follow",
        "pid",
        "regulate_ph_ec",
        "rule",
        "run_actions",
        "run_program",
        "timer",
    ]
    # A ramp asks for outputs with an end: an Input's Action switches like a user, and has none
    assert registry.find("action", "ramp").declaration["applies_to"] == ["function"]
    assert registry.find("function", "run_actions").declaration["period"] is None


def test_an_action_that_waits_has_the_time_it_waits_for_and_some_more():
    registry = Registry.with_builtin()
    waits, ramps = registry.find("action", "wait"), registry.find("action", "ramp")

    class Device:
        options = {"seconds": 90.0, "over": 600.0}

    assert limit_of(waits, Device) == 90 + TAKES_MORE and limit_of(ramps, Device) == 600 + TAKES_MORE
    assert limit_of(registry.find("action", "command"), Device) == 150
    assert limit_of(registry.find("action", "log"), Device) == 60
    # However long its option allows, no longer than a module can say itself
    Device.options = {"seconds": 10 * 365 * 86400}
    assert limit_of(waits, Device) == 86400 + TAKES_MORE


def switch(options, context=None):
    context = context or FakeContext()
    action = create(output.SwitchOutput, {"channel": FAN} | options, context)
    return action.run({}), context.outputs.calls


def test_an_output_is_switched_on_for_a_time_or_until_something_else_switches_it():
    assert switch({"do": "on", "lasts": "time", "duration": 90}) == ("On for 90 s", [("set", ID, "on", None, 90.0)])
    said, calls = switch({"do": "on", "lasts": "until"})
    assert said == "On until something switches it" and calls == [("set", ID, "on", None, None)]
    assert switch({"do": "off"}) == ("Off", [("off", ID)])
    said, calls = switch({"do": "duty", "duty": 40, "lasts": "time", "duration": 5})
    assert said == "40 % for 5 s" and calls == [("set", ID, None, 40.0, 5.0)]
    assert switch({"do": "amount", "amount": 12.5}) == ("12.5 given", [("set", ID, None, 12.5, None)])


def test_an_output_is_toggled():
    context = FakeContext()
    toggle = {"do": "toggle", "lasts": "time", "duration": 90}
    # Not known: off
    assert switch(toggle, context)[0] == "Off"
    assert switch(toggle, context) == ("On for 90 s", [("off", ID), ("set", ID, "on", None, 90.0)])
    assert switch(toggle, context)[0] == "Off"
    # A dimmer that's at something
    context.outputs.states[ID] = 40.0
    assert switch(toggle, context)[0] == "Off"


def test_how_long_an_output_stays_on_is_always_said():
    # No default: "on" without an end is chosen, never what's there when nothing was. It isn't activated
    # without.
    options = output.MODULE["options"]
    assert missing_required(options, {}) == ["channel", "do"]
    assert missing_required(options, {"channel": FAN, "do": "on"}) == ["lasts"]
    assert missing_required(options, {"channel": FAN, "do": "toggle"}) == ["lasts"]
    assert missing_required(options, {"channel": FAN, "do": "duty", "lasts": "time"}) == ["duty", "duration"]
    assert missing_required(options, {"channel": FAN, "do": "on", "lasts": "until"}) == []
    assert missing_required(options, {"channel": FAN, "do": "off"}) == []
    assert missing_required(options, {"channel": FAN, "do": "amount"}) == ["amount"]
    assert missing_required(ramp.MODULE["options"], {"channel": FAN, "to": 50, "over": 60}) == ["lasts"]


def test_an_output_that_isnt_switched_fails_the_action_and_one_thats_held_back_says_why():
    context = FakeContext()
    context.outputs.answer = Answer("failed", "The relay board didn't answer")
    with pytest.raises(ModuleError, match="The relay board didn't answer"):
        switch({"do": "on", "lasts": "until"}, context)
    context.outputs.answer = Answer("waiting", "Fan is kept off by Door open")
    said, _ = switch({"do": "on", "lasts": "time", "duration": 60}, context)
    assert said == "On for 60 s (not yet: Fan is kept off by Door open)"
    context.outputs.answer = Answer("taken_over", "kyle switched it")
    assert switch({"do": "on", "lasts": "until"}, context)[0] == (
        "On until something switches it (over already: kyle switched it)"
    )


def ramped(options, context=None, **played):
    context = context or FakeContext()
    action = create(ramp.Ramp, {"channel": FAN, "lasts": "until"} | options, context)
    # What each step asked for, with the seconds after which it's over
    said, asks = action.run({}), context.outputs
    return said, [(call[3], call[4] or lapses) for call, lapses in zip(asks.calls, asks.lapses, strict=True)], context


def test_a_ramp_goes_from_what_the_channel_is_at_in_steps(monkeypatch):
    monkeypatch.setattr(ramp.time, "monotonic", lambda: 50.0)
    context = FakeContext()
    context.outputs.states[ID] = 20.0
    said, sets, _ = ramped({"to": 80, "over": 4}, context)
    # Each step but the last ends by itself a little later: a ramp that ends in the middle leaves nothing
    assert sets == [(20.0, 17.0), (35.0, 17.0), (50.0, 17.0), (65.0, 17.0), (80.0, None)]
    assert context.slept == [0.0, 1.0, 2.0, 3.0, 4.0]
    # They count as asked for without an end, as the last one is
    assert {call[4] for call in context.outputs.calls} == {None}
    assert said == "From 20 to 80 % in 4 s, until something switches it"


def test_a_ramp_ends_at_its_value_for_the_chosen_time_and_starts_at_zero_from_off(monkeypatch):
    monkeypatch.setattr(ramp.time, "monotonic", lambda: 50.0)
    context = FakeContext()
    context.outputs.states[ID] = "off"
    said, sets, _ = ramped({"to": 100, "over": 2, "lasts": "time", "duration": 3600}, context)
    assert sets == [(0.0, 17.0), (50.0, 17.0), (100.0, 3600.0)]
    assert None not in {call[4] for call in context.outputs.calls}
    assert said == "From 0 to 100 % in 2 s, for 3600 s"


def test_a_ramp_can_have_its_own_beginning(monkeypatch):
    monkeypatch.setattr(ramp.time, "monotonic", lambda: 50.0)
    context = FakeContext()
    context.outputs.states[ID] = 80.0
    said, sets, _ = ramped({"start": 0, "to": 50, "over": 2}, context)
    assert sets == [(0.0, 17.0), (25.0, 17.0), (50.0, None)]
    assert said == "From 0 to 50 % in 2 s, until something switches it"


def test_a_ramp_isnt_begun_under_a_manual_override():
    # It would only end what others asked for, and nothing would come of it
    context = FakeContext()
    context.outputs.channels[ID] = About("pwm", override="kyle")
    said, sets, _ = ramped({"to": 80, "over": 4}, context)
    assert sets == [] and said == "Not begun: kyle set a manual override"


def test_a_ramp_from_what_isnt_known_asks_for_nothing_before_its_first_step(monkeypatch):
    monkeypatch.setattr(ramp.time, "monotonic", lambda: 50.0)
    said, sets, context = ramped({"to": 100, "over": 2})
    assert sets == [(50.0, 17.0), (100.0, None)] and context.slept == [1.0, 2.0]


def test_a_long_ramp_has_at_most_600_steps(monkeypatch):
    monkeypatch.setattr(ramp.time, "monotonic", lambda: 50.0)
    _, sets, context = ramped({"to": 60, "over": 3600})
    # Nothing is known of the channel, so there's no step for what it's at
    assert len(sets) == ramp.STEPS_MOST and sets[0] == (pytest.approx(0.1), 27.0) and sets[-1] == (60.0, None)
    assert context.slept[:2] == [6.0, 12.0]


def test_a_ramp_doesnt_go_on_against_a_switch_by_hand(monkeypatch):
    monkeypatch.setattr(ramp.time, "monotonic", lambda: 50.0)
    context = FakeContext()
    asks = context.outputs.set

    def third_is_too_late(*asked, **how):
        if len(context.outputs.calls) == 2:
            context.outputs.taken[ID] = "kyle set a manual override"
        return asks(*asked, **how)

    context.outputs.set = third_is_too_late
    said, sets, _ = ramped({"to": 80, "over": 4}, context)
    assert sets == [(20.0, 17.0), (40.0, 17.0)]
    assert said == "Ended at 40 %: kyle set a manual override"
    # Also one that comes before the first step
    context = FakeContext()
    context.outputs.states[ID] = 20.0
    context.sleep = lambda seconds: context.outputs.taken.update({ID: "kyle switched it"} if seconds else {})
    said, sets, _ = ramped({"to": 80, "over": 4}, context)
    assert sets == [(20.0, 17.0)] and said == "Ended at 20 %: kyle switched it"


def test_a_ramp_ends_when_its_run_is_over_and_fails_when_the_channel_cant_be_set(monkeypatch):
    monkeypatch.setattr(ramp.time, "monotonic", lambda: 50.0)
    context = FakeContext()
    context.stopping = True
    said, sets, _ = ramped({"to": 80, "over": 4}, context)
    assert sets == [] and said == "Ended at 0 %: its run was over"
    context = FakeContext()
    context.outputs.answer = Answer("failed", "Dimmer isn't running")
    with pytest.raises(ModuleError, match="Dimmer isn't running"):
        ramped({"to": 80, "over": 4}, context)
    # Only a channel that has a duty cycle
    assert ramp.MODULE["options"][0]["types"] == ["pwm"]


def test_a_wait_sleeps_and_returns_when_its_run_is_over():
    context = FakeContext()
    action = create(wait.Wait, {"seconds": 90}, context)
    assert action.run({}) == "Waited 90 s" and context.slept == [90.0]
    context.stopping = True
    assert action.run({}) == "Ended before its time: its run was over"
    with pytest.raises(InvalidOptions):
        create(wait.Wait, {"seconds": 90000})


def test_a_device_is_activated_or_deactivated():
    context = FakeContext()
    action = create(activate.Activate, {"device": PUMP, "do": "deactivate"}, context)
    assert action.run({}) == "Deactivated"
    action = create(activate.Activate, {"device": PUMP, "do": "activate"}, context)
    assert action.run({}) == "Activated"
    assert context.devices.activated == [(PUMP_ID, False), (PUMP_ID, True)]
    # Nothing is done to one that's active already, and that's what it says
    assert action.run({}) == "It was active already"
    context.devices.active[PUMP_ID] = False
    assert create(activate.Activate, {"device": PUMP, "do": "deactivate"}, context).run({}) == "It wasn't active"
    # What it does is always chosen
    assert missing_required(activate.MODULE["options"], {"device": PUMP}) == ["do"]


def test_a_command_is_run_with_its_fields_and_the_values_in_them():
    context = FakeContext()
    context.devices.says["dose"] = "Gave 10 ml"
    options = {"device": PUMP, "command": "dose", "fields": '{"volume": 10, "note": "{name} at {value}"}'}
    action = create(command.RunCommand, options, context)
    assert action.run({"name": "pH", "value": 6.25}) == "Gave 10 ml"
    assert context.devices.commands == [(PUMP_ID, "dose", {"volume": 10, "note": "pH at 6.25"})]
    # Without fields, and a command that says nothing
    action = create(command.RunCommand, {"device": PROBE, "command": "measure"}, context)
    assert action.run({}) == "Ran measure"
    assert context.devices.commands[-1] == (PROBE_ID, "measure", {})


@pytest.mark.parametrize("fields", ["{volume: 10}", "[1, 2]", '"ten"'])
def test_a_commands_fields_that_arent_right_are_refused_when_theyre_saved(fields):
    # What saving a device asks its module
    with pytest.raises(ModuleError, match="JSON|by their names"):
        command.RunCommand.validate(SimpleNamespace(fields=fields))
    command.RunCommand.validate(SimpleNamespace(fields=None))
    command.RunCommand.validate(SimpleNamespace(fields='{"volume": 10}'))


def test_a_line_is_logged_with_the_values_in_it():
    action = create(log.LogLine, {"text": "{name}: {value} {unit}\n at {time}, {other} {nothing}"})
    at = datetime(2026, 12, 27, 18, 30, tzinfo=UTC)
    values = {"name": "Tank", "value": 21.456789123, "unit": "°C", "time": at, "nothing": None}
    said = action.run(values)
    assert said == f"Tank: 21.4568 °C at {at.astimezone():%Y-%m-%d %H:%M:%S}, {{other}}"
    # What it has when nothing is typed
    assert create(log.LogLine).run({"message": "Temperature 21.5 °C"}) == "Temperature 21.5 °C"


def test_a_line_can_be_a_warning_or_an_error(caplog):
    caplog.set_level(logging.DEBUG)
    assert create(log.LogLine, {"text": "Fine"}).run({}) == "Fine"
    assert caplog.records == []
    for level in ("warning", "error"):
        # It's a line of its parent's log like any other, and one of its own at that level
        assert create(log.LogLine, {"text": "Too {message}", "level": level}).run({"message": "warm"}) == "Too warm"
    assert [(record.levelname, record.getMessage()) for record in caplog.records] == [
        ("WARNING", "Too warm"),
        ("ERROR", "Too warm"),
    ]
    assert create(log.LogLine, {"text": "{message}"}).run({"message": ""}) == "(nothing)"


def test_the_function_that_runs_its_actions_does_so_when_its_asked():
    context = FakeContext()
    function = create(run_actions.RunActions, context=context)
    function.run()
    assert context.lists_run == [] and context.again is None
    assert function.run_now() == "Its Actions were started" and context.lists_run == [""]
    context.actions_start = False
    assert function.run_now() == "Its Actions still run: they weren't started again"


VALUES = {"name": "Tank", "value": 12.5, "unit": "°C", "message": "Tank is at 12.5 °C"}


def test_a_message_is_filled_in_and_sent():
    context = FakeContext()
    said = create(message.SendMessage, {}, context).run(VALUES)
    assert said == "To be sent"
    options = {
        "title": "{name}\nis cold",
        "text": "{value} {unit}",
        "send_by": "email",
        "email_to": "a@example.org, b@example.org\nc@example.org",
    }
    create(message.SendMessage, options, FakeContext(state={})).run(VALUES)
    context.state.clear()
    create(message.SendMessage, options, context).run(VALUES)
    assert context.messages == [
        {"text": "Tank is at 12.5 °C", "title": "Tank", "by": [], "to": []},
        {
            "text": "12.5 °C",
            "title": "Tank is cold",
            "by": ["email"],
            "to": ["a@example.org", "b@example.org", "c@example.org"],
        },
    ]
    # Recipients that are left from when it was sent by email
    context.state.clear()
    create(message.SendMessage, options | {"send_by": "ntfy"}, context).run(VALUES)
    assert context.messages[-1]["to"] == [] and context.messages[-1]["by"] == ["ntfy"]


def test_whats_to_do_is_sent_in_any_case():
    context = FakeContext()
    action = create(message.SendMessage, {"text": "{message}", "pause": 300}, context)
    for which in ("now", "soon", "now"):
        assert action.run(VALUES | {"needed": which}) == "To be sent"
    assert [one["needed"] for one in context.messages] == ["now", "soon", "now"]
    # Those don't hold up another
    assert action.run(VALUES) == "To be sent" and "needed" not in context.messages[-1]
    assert action.run(VALUES).startswith("Not sent")


def test_messages_in_quick_succession_are_left_out_and_counted(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(message.time, "time", lambda: now[0])
    context = FakeContext()
    action = create(message.SendMessage, {"text": "Cold", "pause": 300}, context)
    assert action.run(VALUES) == "To be sent"
    for _ in range(2):
        now[0] += 100
        assert action.run(VALUES) == "Not sent: the last message was less than 300 seconds ago"
    now[0] += 101
    assert action.run(VALUES) == "To be sent"
    now[0] += 301
    action.run(VALUES)
    # Started again, it still knows
    now[0] += 1
    assert create(message.SendMessage, {"text": "Cold"}, context).run(VALUES).startswith("Not sent")
    now[0] += 300
    action.run(VALUES)
    assert [one["text"] for one in context.messages] == [
        "Cold",
        "Cold\n\n2 messages before this one were left out.",
        "Cold",
        "Cold\n\n1 message before this one was left out.",
    ]
    # The clock was set back
    now[0] = 5.0
    assert action.run(VALUES) == "To be sent"
    assert create(message.SendMessage, {"pause": 0}, context).run(VALUES) == "To be sent"


def test_a_message_that_cant_be_sent_doesnt_count_as_one():
    context = FakeContext()
    context.cant_send = "Not sent: email isn't set up on the Notifications page"
    action = create(message.SendMessage, {}, context)
    with pytest.raises(ModuleError, match="email isn't set up"):
        action.run(VALUES)
    context.cant_send = ""
    # Nothing is set up at all: that's only said
    send, context.send_message = context.send_message, lambda *given, **more: "Not sent: nothing is set up"
    assert action.run(VALUES) == "Not sent: nothing is set up"
    context.send_message = send
    assert action.run(VALUES) == "To be sent"


def test_a_message_goes_to_addresses_only():
    module = Registry.with_builtin().find("action", "message")
    # As it comes it can be activated
    assert missing_required(module.options, module.validate({}).model_dump()) == []
    with pytest.raises(ModuleError, match="Recipients of the email: Ann <ann@example.org> isn't an email address"):
        module.cls.validate(module.validate({"email_to": "Ann <ann@example.org>"}))
