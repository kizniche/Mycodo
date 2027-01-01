"""The widgets that show a gauge, lights, an Output, a Control or a device, and what can be switched with them."""

import asyncio
import re
from datetime import UTC, datetime, timedelta

import pytest

from mycodo.measurements import Point, StoreError
from mycodo.registry import InvalidOptions, Registry
from mycodo.registry import options as option_tools
from mycodo.services import MethodService
from mycodo.web.daemon import DaemonRefused
from mycodo.widgets import WIDGETS
from tests.daemon.test_outputs import VALVES

from .test_dashboards import board, chosen, client, daemon, send, store, tank, text, value  # noqa: F401
from .test_devices import RUNNING, as_role, custom_role


def now():
    # Asked for by each test: a value of when the file was read would be old by the time a long run gets here
    return datetime.now(UTC)


@pytest.fixture
def valves(client, write_module):  # noqa: F811
    client.registry.add_file(write_module(VALVES, "valves.py"))
    return client.devices.update(client.devices.add("output", "valves", name="Valves").id, enabled=True)


@pytest.fixture
def heat(client, tank, valves):  # noqa: F811
    device = client.devices.add("function", "pid", name="Heat")
    raises = {"channel": valves.channels[2].id}
    options = {"measurement": {"measurement": tank.measurements[0].id}, "setpoint": 24, "raise_output": raises}
    return client.devices.update(device.id, options=options, enabled=True)


def part(client, widget):  # noqa: F811
    answer = client.get(f"/dashboards/widgets/{widget.id}/part", headers={"HX-Request": "true"})
    assert answer.status_code == 200
    return answer.text


def press(client, widget, what, **form):  # noqa: F811
    form = {"csrf": client.csrf, **form}
    return client.post(f"/dashboards/widgets/{widget.id}/{what}", data=form, headers={"HX-Request": "true"})


def an_output(client, board, channel, **options):  # noqa: F811
    return client.boards.add_widget(board.id, "output", "", {"channel": {"channel": channel.id}, **options})


def test_what_the_widgets_declare_is_right():
    for kind in WIDGETS.values():
        for option in kind.options:
            if option["type"] == "group_list":
                assert not option_tools.check_options(option["options"], {}, False, around=kind.options), kind.key
        plain = [one for one in kind.options if one["type"] != "group_list"]
        assert not option_tools.check_options(plain, {}, False), kind.key


def test_every_kind_is_offered_and_says_what_to_choose(client, board):  # noqa: F811
    offered = client.get(f"/dashboards/{board.id}/add").text
    for kind in ("Gauge", "Indicator", "Output", "Control", "Device"):
        assert f"<h2>{kind}</h2>" in offered
    for kind, said in (
        ("gauge", "No measurement is chosen yet"),
        ("indicator", "No light is set up yet"),
        ("output", "No output is chosen yet"),
        ("pid", "No Function is chosen yet"),
        ("device", "No device is chosen yet"),
    ):
        widget = client.boards.add_widget(board.id, kind, "", {})
        assert said in part(client, widget)
        assert client.get(f"/dashboards/widgets/{widget.id}").status_code == 200


def test_a_gauge_is_drawn_with_its_ranges(client, board, tank, daemon):  # noqa: F811
    warm = {"from_value": 24, "color": "red", "name": "Too <warm>"}
    options = {**chosen(tank.measurements[0]), "minimum": 10, "maximum": 35, "ranges": [warm]}
    needle = client.boards.add_widget(board.id, "gauge", "", options)
    arc = client.boards.add_widget(board.id, "gauge", "", {**options, "style": "arc"})
    daemon.values = {tank.measurements[0].id: value(now(), 22.5)}
    assert "g-needle" in part(client, needle) and "rotate(0.0 100 100)" in part(client, needle)
    assert "Too" not in part(client, needle)
    assert "g-needle" not in part(client, arc) and "g-filled" in part(client, arc)
    daemon.values = {tank.measurements[0].id: value(now(), 30)}
    assert "Too &lt;warm&gt;" in part(client, needle) and "g-filled c-red" in part(client, arc)
    # Without a value there's a scale and no needle
    daemon.values = {}
    empty = part(client, needle)
    assert "g-needle" not in empty and "g-number" in empty and "no value" in empty
    # The settings page has a field for each end, in the unit that's shown
    page = client.get(f"/dashboards/widgets/{needle.id}").text
    assert 'value="24"' in page and "Add color range" in page


def test_a_gauge_marks_the_setpoint_of_what_holds_it(client, board, tank, heat, daemon):  # noqa: F811
    its = chosen(tank.measurements[0]) | {"minimum": 0, "maximum": 100}
    of_heat = client.boards.add_widget(board.id, "gauge", "", its | {"setpoint_of": {"device": heat.id}})
    daemon.values = {tank.measurements[0].id: value(now(), 21)}
    # Nothing is held until it runs and has said its setpoint
    assert "g-mark" not in part(client, of_heat)
    daemon.values[next(one for one in heat.measurements if one.channel == 0).id] = value(now(), 24)
    assert "g-mark" not in part(client, of_heat)
    daemon.states = {heat.id: RUNNING, tank.id: RUNNING}
    shown = part(client, of_heat)
    assert "g-mark" in shown and "Setpoint</span> 24\u00a0°C" in shown and "setpoint 24\u00a0°C" in shown
    # Another setpoint is news for it
    assert heat.id in client.get(f"/dashboards/{board.id}").text
    own = client.boards.add_widget(board.id, "gauge", "", its | {"setpoint": 30})
    assert "Setpoint</span> 30\u00a0°C" in part(client, own)
    # Only a Function that has one can be chosen
    timer = client.devices.add("function", "timer")
    with pytest.raises(InvalidOptions, match="setpoint_of"):
        client.boards.add_widget(board.id, "gauge", "", its | {"setpoint_of": {"device": timer.id}})


def test_a_gauge_shows_how_much_of_how_much(client, board, daemon):  # noqa: F811
    memory = client.devices.add("input", "system_memory")
    by = {one.channel: one for one in memory.measurements}
    full = {"counted": "part", "from_part": 90, "color": "red", "name": "Nearly full"}
    options = {**chosen(by[1]), "style": "arc", "minimum": 0, "ranges": [full], "show_maximum": True}
    options["maximum_of"] = {"measurement": by[5].id}
    widget = client.boards.add_widget(board.id, "gauge", "", options)
    daemon.values = {by[1].id: value(now(), 850), by[5].id: value(now(), 4000)}
    found = part(client, widget).replace("\u00a0", " ")
    assert ">0.85<" in found and ">of 4 GB<" in found and "Nearly full" not in found
    daemon.values[by[1].id] = value(now(), 3700)
    found = part(client, widget).replace("\u00a0", " ")
    assert ">3.70<" in found and "Nearly full" in found and "g-filled c-red" in found
    # Without the maximum it's a value like any other
    del daemon.values[by[5].id]
    found = part(client, widget).replace("\u00a0", " ")
    assert ">3.70<" in found and ">GB<" in found
    # Then nothing says how full it is
    assert "Nearly full" not in found and 'g-filled "' in found
    daemon.values[by[5].id] = value(now(), 0)
    assert ">of 0 MB<" in part(client, widget).replace("\u00a0", " ")
    # A maximum that measures something else is refused
    with pytest.raises(InvalidOptions, match="maximum_of"):
        client.boards.update_widget(widget.id, options=options | {"maximum_of": {"measurement": by[4].id}})
    # One that's set, with a unit that isn't automatic
    fan = client.devices.add("input", "fan_speed").measurements[0]
    options = {**chosen(fan), "maximum": 6000, "show_maximum": True}
    widget = client.boards.add_widget(board.id, "gauge", "", options)
    daemon.values = {fan.id: value(now(), 2500)}
    assert "of 6,000 rpm" in part(client, widget).replace("\u00a0", " ")


def test_a_length_of_time_is_written_as_people_say_it(client, board, daemon):  # noqa: F811
    uptime = client.devices.update(client.devices.add("input", "system_uptime").id, enabled=True)
    (one,) = uptime.measurements
    widget = client.boards.add_widget(board.id, "measurement", "", {"values": [chosen(one)]})
    gauge = client.boards.add_widget(board.id, "gauge", "", chosen(one))
    daemon.values = {one.id: value(now(), 92159.35)}
    page = part(client, widget)
    number, unit = '<b data-size="1.7">{}</b>', '<span class="muted u" data-size="0.9">{}</span>'
    said = " ".join(number.format(a) + unit.format(b) for a, b in (("1", "d"), ("1", "h"), ("36", "min")))
    assert said in page and "data-fit" in page
    # As large as there's room for, unless a size was chosen
    client.boards.update_widget(
        widget.id, options=client.boards.widget(widget.id).options | {"fit_value": False, "value_size": 3}
    )
    page = part(client, widget)
    assert '<b data-size="3.0">' in page and "data-fit" not in page
    # A gauge has less room: without the smallest unit, and its scale begins at 0 of no unit
    page = part(client, gauge)
    assert page.count(">1</tspan><tspan") == 2 and ">h</tspan></text>" in page and ">0</text>" in page
    assert "Uptime: Uptime: 1\u00a0d 1\u00a0h " in page and "min" not in page
    # The numbers of its scale are those of a calendar
    assert ">12\u00a0h<" in part(client, gauge)
    assert "1\u00a0d 1\u00a0h 36\u00a0min" in client.get("/inputs").text
    # On its page that's a choice beside the units
    page = client.get(f"/inputs/{uptime.id}").text
    assert '<option value="">Automatic, by how large it is</option>' in page and '<option value="second">' in page
    form = {"csrf": client.csrf, f"name.{one.id}": "", f"enabled.{one.id}": "1", f"unit.{one.id}": "hour"}
    assert client.post(f"/inputs/{uptime.id}/measurements", data=form).status_code == 303
    assert "25.60" in part(client, widget)
    assert '<option value="hour" selected>' in client.get(f"/inputs/{uptime.id}").text


def test_lights_go_by_a_value_or_by_how_a_device_is_doing(client, board, tank, daemon):  # noqa: F811
    temperature, humidity = tank.measurements
    lights = [
        {"shows": "value", **chosen(temperature), "on_from": 23, "name": "Warm"},
        {"shows": "value", **chosen(humidity), "name": "Wet", "invert": True},
        {"shows": "device", "device": {"device": tank.id}},
    ]
    widget = client.boards.add_widget(board.id, "indicator", "", {"lights": lights})
    client.devices.update(tank.id, options={"label": "x"}, enabled=True)

    def lamps():
        return re.findall(r'class="lamp (\w+) c-(\w+)"', part(client, widget))

    daemon.states = {tank.id: RUNNING}
    daemon.values = {temperature.id: value(now(), 23), humidity.id: value(now(), 40)}
    assert lamps() == [("on", "green"), ("on", "red"), ("on", "green")]
    daemon.values = {temperature.id: value(now(), 22.9), humidity.id: value(now(), 0)}
    daemon.states = {tank.id: RUNNING | {"state": "error", "message": "No answer"}}
    assert lamps() == [("off", "red"), ("off", "green"), ("wrong", "red")]
    # A value that's too old says nothing about now, and neither does one that's missing
    daemon.values = {temperature.id: value(now() - timedelta(days=2), 23)}
    daemon.states = {}
    assert lamps() == [("unknown", "yellow")] * 3
    # What a light goes by was deleted
    client.devices.delete(tank.id, clear_uses=True)
    assert "What 3 lights go by isn" in part(client, widget)


def test_an_output_is_switched_from_its_widget(client, board, valves, daemon):  # noqa: F811
    inlet, _, dimmer = valves.channels
    switch, slider = an_output(client, board, inlet), an_output(client, board, dimmer)
    daemon.states = {valves.id: RUNNING}
    daemon.channel_states = {
        inlet.id: {"channel": inlet.id, "state": "off", "amount": None, "since": now().isoformat(), "by": "startup"},
        dimmer.id: {"channel": dimmer.id, "state": "on", "amount": 41.26, "since": now().isoformat(), "by": "a user"},
    }
    page = client.get(f"/dashboards/{board.id}").text
    assert f"/dashboards/widgets/{switch.id}/channel/set" in page and "Valves: Inlet" in page
    assert "41.3 %" in " ".join(part(client, slider).split()).replace("</b>", "") and 'type="range"' in page
    assert 'type="range"' not in part(client, switch)

    done = press(client, switch, "channel/set", state="on", duration="30")
    assert done.status_code == 200 and "running" in done.text
    assert press(client, slider, "channel/set", amount="70").status_code == 200
    assert daemon.switched == [
        (inlet.id, {"state": "on", "amount": None, "duration": 30.0, "by": "the user kyle"}),
        (dimmer.id, {"state": None, "amount": 70.0, "duration": None, "by": "the user kyle"}),
    ]
    # What's wrong is said on the widget
    assert "are numbers" in press(client, switch, "channel/set", state="on", duration="soon").text
    daemon.refuse = DaemonRefused("The pump is empty")
    refused = press(client, switch, "channel/set", state="on").text
    # Marked, so that the page's script leaves it there long enough to be read
    assert "data-refused>The pump is empty" in refused
    assert press(client, switch, "channel/hold", hold="off").status_code == 200
    held = part(client, switch)
    assert "Held off by" in held and "Release" in held and "/channel/set" not in held
    # Only what the widget has a button for
    assert press(client, switch, "channel/order").status_code == 404
    assert press(client, switch, "active", active="off").status_code == 404
    assert press(client, switch, "command/pause").status_code == 404

    # Without the page's script the dashboard is opened again, or a page says what's wrong
    plain = send(client, f"/widgets/{switch.id}/channel/set", state="off")
    assert (plain.status_code, plain.headers["location"]) == (303, f"/dashboards/{board.id}")
    daemon.refuse = DaemonRefused("The pump is empty")
    refused = send(client, f"/widgets/{switch.id}/channel/set", state="on")
    assert refused.status_code == 409 and "The pump is empty" in refused.text


def test_a_controlled_output_is_overridden_and_asked_about_first(client, board, valves, daemon):  # noqa: F811
    dimmer = valves.channels[2]
    widget = an_output(client, board, dimmer)
    keeping = [{"function": "f1", "name": "Frost guard", "why": "It's <too> cold"}]
    wanted = {"state": "off", "controlled": True, "controllers": ["Heat"], "asking": [], "kept_off_by": keeping}
    daemon.channel_states = {dimmer.id: {"channel": dimmer.id, "state": "off", "amount": None, "wanted": wanted}}
    shown = part(client, widget)
    assert "Controlled by Heat. Manual override:" in shown and "Frost guard" in shown
    assert f"/widgets/{widget.id}/channel/set" not in shown
    asked = press(client, widget, "channel/override", state="on", amount="50", **{"for": "hour"})
    assert "Switch it on anyway?" in asked.text and "It&#39;s &lt;too&gt; cold" in asked.text
    assert "data-typed" in asked.text and f"/widgets/{widget.id}/part" in asked.text
    assert not hasattr(daemon, "overridden")
    form = {"state": "on", "amount": "50", "for": "hour", "despite": "f1"}
    assert "anyway?" not in press(client, widget, "channel/override", **form).text
    (override,) = daemon.overridden
    assert override[1]["duration"] == 3600 and override[1]["despite"] == ["f1"] and override[1]["amount"] == 50
    until = {"override": {"state": "on", "amount": 50, "until": None}}
    daemon.channel_states[dimmer.id]["wanted"] = wanted | until
    assert "until it" in part(client, widget) and "Give back now" in part(client, widget)
    press(client, widget, "channel/override", end="1")
    assert daemon.given_back == [(dimmer.id, {})]


def test_a_widget_shows_only_what_was_left_on(client, board, valves, daemon):  # noqa: F811
    inlet = valves.channels[0]
    daemon.channel_states = {inlet.id: {"channel": inlet.id, "state": "on", "amount": None, "since": now().isoformat()}}
    off = {"controls": False, "show_status": False, "show_time": False, "timed": False}
    plain = part(client, an_output(client, board, inlet, **off))
    assert "<button" not in plain and "Since" not in plain and "tag running" not in plain
    assert "for that long" not in part(client, an_output(client, board, inlet, timed=False))
    # Without the controls there's no slider either
    dimmer = valves.channels[2]
    daemon.channel_states[dimmer.id] = {"channel": dimmer.id, "state": "on", "amount": 40}
    assert "<input" in part(client, an_output(client, board, dimmer))
    assert "<input" not in part(client, an_output(client, board, dimmer, controls=False))
    # An Output that isn't active has nothing to switch
    client.devices.update(valves.id, enabled=False)
    inactive = part(client, an_output(client, board, inlet))
    assert "active" in inactive and "<button" not in inactive


def test_a_pid_is_read_set_and_paused(client, board, tank, heat, daemon):  # noqa: F811
    widget = client.boards.add_widget(board.id, "pid", "", {"device": {"device": heat.id}})
    daemon.states = {heat.id: RUNNING | {"doing": "21 °C, setpoint 24 °C"}, tank.id: RUNNING}
    daemon.values = {tank.measurements[0].id: value(now(), 21.04)}
    shown = text(client.get(f"/dashboards/{board.id}"))
    assert "Heat" in shown and "Set 24" in shown and "21.0" in shown and "21 °C, setpoint 24 °C" in shown
    # The news of its Input is news for it too
    assert f'data-devices="{heat.id} {tank.id}"' in client.get(f"/dashboards/{board.id}").text
    fields = dict(re.findall(r'name="((?:shown|unit)[^"]*)" value="([^"]*)"', part(client, widget)))
    assert press(client, widget, "command/set_setpoint", **{"option.to": "22.5"}, **fields).status_code == 200
    assert press(client, widget, "command/pause").status_code == 200
    commands = [one[2:4] for one in daemon.asked_for]
    assert commands[0][0] == "set_setpoint" and commands[0][1]["to"] == pytest.approx(22.5)
    assert commands[1] == ("pause", {})
    # A command of the PID that this widget has no button for, and one there isn't
    assert press(client, widget, "command/change_setpoint").status_code == 404
    assert press(client, widget, "command/nothing").status_code == 404
    daemon.refuse = DaemonRefused("It isn't running")
    assert "It isn&#39;t running" in press(client, widget, "command/resume").text
    # Deactivated from here, and activated again
    assert press(client, widget, "active", active="off").status_code == 200
    assert not client.devices.get(heat.id).enabled and daemon.reloaded == [heat.id]
    inactive = part(client, widget)
    assert "Activate" in inactive and "Pause" not in inactive


def says(heat, **details):
    return {heat.id: RUNNING | {"doing": "21 °C, setpoint 24 °C, raising at 30 %", "details": details}}


def plain(shown):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", shown)).replace("&#39;", "'").replace(" ,", ",")


def pressed(shown):
    """The way it goes now, by the button that's marked."""
    return re.findall(r'aria-pressed="true"[^>]*>([^<]*)<', shown)


def test_a_control_says_how_it_goes_and_changes_it(client, board, heat, daemon):  # noqa: F811
    widget = client.boards.add_widget(board.id, "pid", "Heat", {"device": {"device": heat.id}})
    assert pressed(part(client, widget)) == []
    for mode, button in (("auto", "Auto"), ("hold", "Hold"), ("by_hand", "By hand"), ("paused", "Pause")):
        daemon.states = says(heat, mode=mode, gives="raising at 30 %", percent=30.04)
        shown = part(client, widget)
        assert pressed(shown) == [button]
        # What's shown beside it isn't said again
        assert "Raising at 30 %" in shown and "21 °C, setpoint" not in shown
        # By hand there's a field for how much, in place of the one for the setpoint
        assert ("option.percent" in shown, "option.to" in shown) == (
            (True, False) if mode == "by_hand" else (False, True)
        )
    daemon.states = says(heat, mode="by_hand", percent=30.04)
    assert 'value="30"' in part(client, widget)
    for sent, wanted in (({"shown.percent": "1", "option.percent": "45"}, {"percent": 45}), ({}, {})):
        assert press(client, widget, "command/by_hand", **sent).status_code == 200
        assert daemon.asked_for[-1][2] == "by_hand" and daemon.asked_for[-1][3] == wanted
    # An output of a Bang-Bang Control that's on or off
    daemon.states = says(heat, mode="by_hand", percent=100, only_on_off=True)
    assert pressed(part(client, widget)) == ["On", "By hand"]
    # Each can be left out
    client.boards.update_widget(widget.id, options=widget.options | {"by_hand": False})
    assert "By hand" not in part(client, widget)
    client.boards.update_widget(widget.id, options=widget.options | {"controls": False})
    assert pressed(part(client, widget)) == [] and "option.to" in part(client, widget)


@pytest.mark.parametrize(
    ("time", "says_so", "buttons"),
    [
        ({"counts": True, "reached": True}, "42 min left", ["+ 5 min"]),
        ({"reached": True}, "42 min left, waits until it's back", ["+ 5 min"]),
        ({}, "42 min from when it's there", ["+ 5 min"]),
        ({"reached": True, "over": True}, "Its time is over", ["+ 5 min", "Start over"]),
        ({"reached": True, "stands": True}, "42 min left, waits for you: Mycodo was off", ["Resume", "Start over"]),
    ],
)
def test_a_control_says_whats_left_of_its_time(client, board, heat, daemon, time, says_so, buttons):  # noqa: F811
    names = ("counts", "reached", "over", "stands")
    daemon.states = says(heat, mode="auto", time_left=2510, **{f"time_{one}": bool(time.get(one)) for one in names})
    client.devices.update(heat.id, options=heat.options | {"lasts": "for", "time_for": 60, "time_near": 1})
    widget = client.boards.add_widget(board.id, "pid", "", {"device": {"device": heat.id}})
    shown = part(client, widget)
    line = shown[shown.index('class="p-left"') : shown.index('class="p-trend"')]
    assert says_so in plain(line)
    assert re.findall(r"<button[^>]*>([^<]*)<", line) == buttons
    sent = {"shown.minutes": "1", "option.minutes": "5"}
    assert press(client, widget, "command/more_time", **sent).status_code == 200
    assert daemon.asked_for[-1][2:4] == ("more_time", {"minutes": 5})
    assert press(client, widget, "command/start_time_over", sure="1").status_code == 200
    assert daemon.asked_for[-1][2] == "start_time_over"
    client.boards.update_widget(widget.id, options=widget.options | {"add_minutes": 0})
    assert "+ 5 min" not in part(client, widget)
    client.boards.update_widget(widget.id, options=widget.options | {"show_left": False})
    assert "p-left" not in part(client, widget)


def test_a_control_says_what_sets_its_setpoint(client, board, heat, tank, daemon, database):  # noqa: F811
    widget = client.boards.add_widget(board.id, "pid", "Heat", {"device": {"device": heat.id}})
    methods = MethodService(database, client.registry)
    mash = methods.add("program", "Mash <day>", {"kind": "temperature", "unit": "celsius"})
    methods.set_rows(mash.id, [{"name": "Rest", "length": 60, "value": 66}])
    run = client.devices.add("function", "run_program", options={"program": {"method": mash.id}})
    by_run = {"setpoint_source": "program", "setpoint_run": {"device": run.id}}
    client.devices.update(heat.id, options=heat.options | by_run)
    daemon.states = says(heat, mode="auto", step="Rest")
    shown = part(client, widget)
    assert "Mash &lt;day&gt;: Rest" in shown and "option.to" not in shown
    # Its program says how much it gives, in the setpoint's place
    daemon.states = says(heat, mode="auto", step="Boil", power=75.04)
    shown = plain(part(client, widget))
    assert "Power 75 %" in shown and "Set " not in shown.partition("Auto")[0]
    follows = {"setpoint_source": "measurement", "setpoint_measurement": {"measurement": tank.measurements[0].id}}
    client.devices.update(heat.id, options=heat.options | follows)
    daemon.states = says(heat, mode="auto")
    assert "Tank &lt;1&gt;: Temperature" in part(client, widget)
    client.boards.update_widget(widget.id, options=widget.options | {"show_source": False})
    assert "p-source" not in part(client, widget)


@pytest.mark.parametrize(
    ("options", "unit", "step"),
    [({}, None, "0.5"), ({}, "fahrenheit", "0.5"), ({"step": 2}, None, "2")],
)
def test_what_a_press_changes_the_setpoint_by(client, board, heat, daemon, options, unit, step):  # noqa: F811
    widget = client.boards.add_widget(board.id, "pid", "", {"device": {"device": heat.id}, **options})
    steps = re.findall(r'data-step="([^"]*)"', part(client, widget))
    assert steps == [f"-{step}", step]


def test_a_control_draws_the_last_while(client, board, heat, tank, daemon, store):  # noqa: F811
    widget = client.boards.add_widget(board.id, "pid", "", {"device": {"device": heat.id}, "trend_minutes": 10})
    client.devices.update(heat.id, options=heat.options | {"band": 0.5})
    of, aim = tank.measurements[0].id, next(one.id for one in heat.measurements if one.channel == 0)
    moment = datetime.now(UTC)
    points = [Point(of, moment - timedelta(seconds=n), 20 + (600 - n) / 150) for n in range(20, 600, 20)]
    points += [Point(aim, moment - timedelta(seconds=n), 24.0) for n in range(20, 600, 20)]
    asyncio.run(store.write(points))
    # A dashboard opens without it, and it's asked for then
    page = client.get(f"/dashboards/{board.id}").text
    assert "<svg viewBox" not in page[page.index("w-pid") :] and 'hx-trigger="load, refresh"' in page
    shown = part(client, widget)
    assert all(f'class="{one}"' in shown for one in ("t-near", "t-set", "t-now"))
    assert "Last 10 min" in shown and "20.1 to 23.9" in plain(shown)
    # An answer to a press has what was read last
    daemon.states = says(heat, mode="hold")
    assert 'class="t-now"' in press(client, widget, "command/hold").text
    # Another Function with the same measurement has its own setpoint
    other = client.devices.add("function", "pid", name="Other")
    other = client.devices.update(
        other.id, options=client.devices.get(heat.id).options | {"setpoint": 50}, enabled=True
    )
    client.boards.update_widget(widget.id, options=widget.options | {"device": {"device": other.id}})
    shown = part(client, widget)
    assert 'class="t-now"' in shown and 'class="t-set"' not in shown
    client.boards.update_widget(widget.id, options=widget.options | {"show_trend": False})
    assert "p-trend" not in part(client, widget)


@pytest.mark.parametrize("error", [StoreError("gone"), ValueError("unexpected")])
def test_a_control_is_there_without_its_drawing(client, board, heat, daemon, store, monkeypatch, error):  # noqa: F811
    async def fails(*given):
        raise error

    monkeypatch.setattr("mycodo.web.trends.read", fails)
    widget = client.boards.add_widget(board.id, "pid", "", {"device": {"device": heat.id}})
    shown = part(client, widget)
    assert "<svg viewBox" not in shown and "command/pause" in shown and "Deactivate" in shown


def test_a_device_is_watched_and_activated(client, board, tank, daemon):  # noqa: F811
    widget = client.boards.add_widget(board.id, "device", "", {"device": {"device": tank.id}, "show_values": True})
    assert "Inactive" in text(client.get(f"/dashboards/{board.id}"))
    # Its label isn't set yet
    refused = press(client, widget, "active", active="on")
    assert refused.status_code == 200 and "Not activated" in refused.text and not daemon.reloaded
    client.devices.update(tank.id, options={"label": "x"})
    assert "Not activated" not in press(client, widget, "active", active="on").text
    assert client.devices.get(tank.id).enabled and daemon.reloaded == [tank.id]
    daemon.states = {tank.id: RUNNING | {"state": "error", "message": "No <answer>"}}
    daemon.values = {tank.measurements[0].id: value(now(), 21)}
    shown = part(client, widget)
    assert "No &lt;answer&gt;" in shown and "Deactivate" in shown and "21" in shown
    client.devices.delete(tank.id, clear_uses=True)
    assert "No device is chosen yet" in part(client, widget)
    assert press(client, widget, "active", active="on").status_code == 404


def test_who_may_only_look_has_no_buttons(client, board, tank, valves, heat, daemon):  # noqa: F811
    inlet = valves.channels[0]
    daemon.states = {one.id: RUNNING for one in (tank, valves, heat)}
    daemon.channel_states = {inlet.id: {"channel": inlet.id, "state": "on", "amount": None}}
    output = an_output(client, board, inlet)
    pid = client.boards.add_widget(board.id, "pid", "", {"device": {"device": heat.id}})
    device = client.boards.add_widget(board.id, "device", "", {"device": {"device": tank.id}})
    assert "<button" in part(client, output) and f"/outputs/{valves.id}" in part(client, output)
    as_role(client, "kiosk")
    for widget in (output, pid, device):
        shown = part(client, widget)
        assert not re.search(r"<(button|form|input|a) ", shown), widget.kind
    assert "On" in part(client, output)
    for widget, what in ((output, "channel/set"), (pid, "command/pause"), (pid, "active"), (device, "active")):
        assert press(client, widget, what, state="off", active="off").status_code == 403
    assert not hasattr(daemon, "switched") and client.devices.get(tank.id).id == tank.id
    assert client.devices.get(heat.id).enabled


def test_who_only_sees_dashboards_isnt_told_which_user_did_it(client, database, board, valves, heat, daemon):  # noqa: F811
    inlet, dimmer = valves.channels[0], valves.channels[2]
    daemon.states = {valves.id: RUNNING, heat.id: RUNNING | {"doing": "Inlet is overridden by the user jo.b-1"}}
    daemon.channel_states = {
        inlet.id: {"state": "on", "amount": None, "since": now().isoformat(), "by": "the user jo.b-1, through the API"},
        dimmer.id: {"state": "on", "amount": 40, "hold": "on", "hold_by": "the user jo.b-1"},
    }
    widgets = [an_output(client, board, inlet), an_output(client, board, dimmer)]
    widgets.append(client.boards.add_widget(board.id, "device", "", {"device": {"device": heat.id}}))
    assert all("by the user jo.b-1" in part(client, one) for one in widgets)
    as_role(client, "kiosk")
    switched, held, doing = (part(client, one) for one in widgets)
    assert "by a user, through the API" in switched and "Held on by a user" in held
    assert "Inlet is overridden by a user" in doing
    # One that may switch as well, but not see the settings: a refusal has no name in it either
    custom_role(client, database, "Switcher", "view_stats", "edit_controllers")
    daemon.refuse = DaemonRefused("Inlet is held off by the user jo.b-1: release it first")
    refused = press(client, widgets[0], "channel/set", state="on").text
    assert "Inlet is held off by a user: release it first" in refused and "jo.b" not in refused
    assert "jo.b" not in switched + held + doing + client.get(f"/dashboards/{board.id}").text.split("<main")[1]


def test_switching_needs_the_token_of_the_page(client, board, valves, daemon):  # noqa: F811
    inlet = valves.channels[0]
    widget = an_output(client, board, inlet)
    for token in ("", "wrong"):
        assert press(client, widget, "channel/set", state="on", csrf=token).status_code == 403
    assert not hasattr(daemon, "switched")
    # A widget of nothing switches nothing
    client.devices.delete(valves.id, clear_uses=True)
    assert press(client, widget, "channel/set", state="on").status_code == 404


def test_a_dashboard_is_shown_without_the_menu(client, board, tank):  # noqa: F811
    client.boards.add_widget(board.id, "device", "", {"device": {"device": tank.id}})
    usual = client.get(f"/dashboards/{board.id}").text
    assert "data-full>" not in usual and f"/dashboards/{board.id}?full=1" in usual
    full = client.get(f"/dashboards/{board.id}?full=1").text
    assert re.search(r"<html[^>]* data-full>", full) and "Leave full screen" in full
    # Arranging it needs the bar
    assert not re.search(r"<html[^>]* data-full>", client.get(f"/dashboards/{board.id}?full=1&edit=1").text)


def test_the_functions_have_the_commands_their_widgets_use():
    from mycodo.registry.commands import commands
    from mycodo.web.dashboards import COMMANDS
    from mycodo.widgets import REGULATING, RUNS

    registry, modules = Registry.with_builtin(), {"pid": REGULATING, "program": RUNS, "to_do": RUNS}
    assert modules.keys() == COMMANDS.keys()
    for kind, used in COMMANDS.items():
        for module in modules[kind]:
            found = {one["id"] for one in commands(registry.find("function", module))}
            assert {*used} <= found, (kind, module)
