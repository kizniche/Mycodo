"""The System page's pins, I2C devices and computer."""

import re
import sys
from html import unescape
from types import SimpleNamespace

import pytest

from mycodo import boards
from mycodo.web import hardware
from mycodo.web.daemon import DaemonRefused

from ..hardware.test_i2c import add_bus
from .test_devices import RUNNING, Browser, Daemon, as_role, client, token  # noqa: F401

linux = pytest.mark.skipif(sys.platform == "win32", reason="The system's buses are links in /sys")
ERROR = RUNNING | {"state": "error", "message": "Nothing answered at 0x48 on I2C bus 1"}
HTMX = {"HX-Request": "true"}


@pytest.fixture
def daemon():
    return Daemon()


@pytest.fixture(autouse=True)
def system(tmp_path, monkeypatch):
    """A computer with nothing in its /sys and /proc, until a test puts it there."""
    root = tmp_path / "root"
    root.mkdir()
    monkeypatch.setattr(hardware, "ROOT", root)
    monkeypatch.setattr(hardware, "_network", lambda: ("", None))
    return root


def pin_list(levels=None, **changed):
    """What the daemon says of a Compute Module 4, with pins that differ by name."""
    board = boards.boards()["raspberry_pi_cm4"]
    pins = [
        {
            "name": pin.name,
            "header": pin.header,
            "also": pin.also,
            "reserved": pin.reserved,
            "holder": "",
            "device_id": None,
            "pwm": None,
        }
        | changed.get(pin.name, {})
        for pin in board.pins
    ]
    power = {str(number): name for number, name in board.power.items()}
    return {"board": {"id": board.id, "name": board.name, "power": power}, "pins": pins, "levels": levels or {}}


def level(high, function="input"):
    return {"high": high, "function": function}


def relay(client, name, pin, enabled=True, module="gpio_on_off"):  # noqa: F811
    device = client.devices.add("output", module, name=name)
    return client.devices.update(device.id, options=device.options | {"pin": pin}, enabled=enabled)


def drawn(client, daemon):  # noqa: F811
    """The pins as the page draws them, by their number."""
    client.app_header = client._loop.run_until_complete(hardware.header(client.site, client.devices.all()))
    return {pin.number: pin for row in client.app_header.rows for pin in row}


@pytest.fixture(autouse=True)
def site(client, daemon):  # noqa: F811
    client.site = SimpleNamespace(daemon=daemon, registry=client.registry, devices=client.devices)


def test_each_pin_with_what_has_it(client, daemon):  # noqa: F811
    pump, fan = relay(client, "Pump", "GPIO17"), relay(client, "Fan", "GPIO22", module="gpio_pwm")
    relay(client, "Old valve", "GPIO24", enabled=False)
    heater = relay(client, "Heater", "GPIO27")
    relay(client, "Spare", "GPIO17", enabled=False)
    button = client.devices.add("input", "gpio_switch", name="Button")
    client.devices.update(button.id, options=button.options | {"pin": "GPIO23"}, enabled=True)
    daemon.states = {pump.id: RUNNING, fan.id: RUNNING, button.id: RUNNING, heater.id: ERROR}
    daemon.channel_states = {
        pump.channels[0].id: {"state": "on"},
        fan.channels[0].id: {"state": "on", "amount": 40.0},
    }
    daemon.pin_list = pin_list(
        {
            "GPIO2": level(True, "SDA1"),
            "GPIO3": level(True, "SCL1"),
            "GPIO5": level(True),
            "GPIO6": level(False),
            "GPIO14": level(True, "TXD0"),
            "GPIO10": level(False, "SPI0_MOSI"),
            "GPIO23": level(True),
        },
        GPIO4={"holder": "the system (onewire@4)"},
        GPIO16={"holder": "the system (spi0 CS0)"},
        GPIO12={"pwm": "hardware"},
    )
    pins = drawn(client, daemon)
    assert len(pins) == 40 and client.app_header.board == "Raspberry Pi Compute Module 4"
    shown = {number: (pin.kind, pin.name, pin.who, pin.state, pin.look) for number, pin in pins.items()}
    assert shown[1] == ("power33", "3.3 V", "", "", "") and shown[2][0] == "power5" and shown[39][0] == "ground"
    assert shown[11] == ("used", "GPIO17", "Pump", "on", "on")
    assert shown[15] == ("used", "GPIO22", "Fan", "40 %", "on")
    assert shown[13] == ("used", "GPIO27", "Heater", "error", "bad")
    # An Input's pin is high or low
    assert shown[16] == ("used", "GPIO23", "Button", "high", "")
    # A device that isn't active would want its pin again
    assert shown[18] == ("idle", "GPIO24", "Old valve", "not active", "off")
    assert pins[11].link == f"/outputs/{pump.id}" and pins[11].more == ("also set for Spare",)
    assert pins[11].title == "Pin 11 · GPIO17 · Pump · on · also set for Spare"
    # What the chip or the system uses, whatever it's called there
    assert shown[3][:3] == ("bus", "GPIO2", "I2C bus 1") and pins[3].link == "#i2c"
    assert shown[8][2] == "Serial port" and shown[19][2] == "SPI bus 0"
    assert shown[7][:4] == ("bus", "GPIO4", "1-Wire", "") and shown[36][2] == "the system (spi0 CS0)"
    assert shown[27] == ("system", "GPIO0", "ID EEPROM of a HAT", "reserved", "")
    # Free ones are high or low, or set up for PWM
    assert shown[29] == ("free", "GPIO5", "", "high", "") and shown[31][3] == "low"
    assert shown[32][::3] == ("free", "set up for PWM") and shown[12] == ("free", "GPIO18", "", "", "")
    assert client.app_header.used == 5
    assert client.app_header.free == sum(1 for pin in pins.values() if pin.kind == "free") == 28 - 5 - 8


def test_the_pin_of_the_one_wire_bus(client, daemon):  # noqa: F811
    daemon.pin_list = pin_list(GPIO4={"holder": "the system (onewire@4)"})
    water = client.devices.add("input", "ds18b20", name="Water")
    pin = drawn(client, daemon)[7]
    assert (pin.kind, pin.who, pin.link, pin.state) == ("bus", "Water", f"/inputs/{water.id}", "1-Wire")
    client.devices.add("input", "ds18b20", name="Air")
    pin = drawn(client, daemon)[7]
    assert (pin.who, pin.link, pin.state) == ("1-Wire", "", "2 devices")


@linux
def test_the_pins_of_a_software_bus(client, daemon, system):  # noqa: F811
    add_bus(system, 3, "platform/300000002.i2c", "300000002.i2c")
    gauge(client, "Room", "0x48", bus=3)
    has_it = {"holder": "the system (300000002.i2c)"}
    daemon.pin_list = pin_list({"GPIO0": level(True), "GPIO1": level(True)}, GPIO0=has_it, GPIO1=has_it)
    pins = drawn(client, daemon)
    assert {(pins[n].kind, pins[n].who, pins[n].link, pins[n].state) for n in (27, 28)} == {
        ("bus", "I2C bus 3", "#i2c", "1 device")
    }


def test_the_pins_on_the_page(client, daemon):  # noqa: F811
    pump = relay(client, "Pump <1>", "GPIO17")
    daemon.pin_list = pin_list({"GPIO5": level(True)})
    page = client.get("/system")
    assert page.status_code == 200 and 'id="pins"' in page.text and "Pump &lt;1&gt;" in page.text
    assert f'href="/outputs/{pump.id}"' in page.text and 'hx-get="/system/pins"' in page.text
    assert "1 pin is set for a device" in page.text
    part = client.get("/system/pins", headers=HTMX)
    assert part.status_code == 200 and "<html" not in part.text and "GPIO17" in part.text
    # A computer whose pins Mycodo doesn't know doesn't show any
    daemon.pin_list = {"board": {"id": "generic", "name": "This system"}, "pins": [{"name": "a", "header": None}]}
    assert 'id="pins"' not in client.get("/system").text
    daemon.up = False
    assert "what the pins are used for isn&#39;t known" in client.get("/system").text.replace("isn't", "isn&#39;t")


@pytest.fixture
def four_buses(system):
    """Bus 1 with a multiplexer of two channels (4 and 5) on it, an adapter (7), and an HDMI port's (20)."""
    where = "platform/soc/fe804000.i2c"
    add_bus(system, 1, where, "bcm2835 (i2c@7e804000)")
    add_bus(system, 4, f"{where}/i2c-1", "i2c-1-mux (chan_id 0)", multiplexer="1-0070")
    add_bus(system, 5, f"{where}/i2c-1", "i2c-1-mux (chan_id 1)", multiplexer="1-0070")
    add_bus(system, 7, "platform/scb/usb1/1-1/1-1.3/1-1.3:1.0", "i2c-tiny-usb at bus 001 device 004")
    add_bus(system, 20, "platform/soc/fef04500.i2c", "fef04500.i2c")
    node = system / "sys/bus/i2c/devices/i2c-20/of_node"
    node.mkdir()
    (node / "compatible").write_bytes(b"brcm,bcm2711-hdmi-i2c\0")
    return system


def gauge(client, name, address, bus=1, enabled=True, path=None):  # noqa: F811
    device = client.devices.add("input", "gauge", name=name)
    i2c = {"bus": bus, "address": address, "path": path}
    return client.devices.update(device.id, options={"i2c": i2c, "label": "x"}, enabled=enabled)


def plays(daemon, **by_bus):
    """Has the daemon answer for each bus, and keeps which were asked."""
    daemon.searched = []

    async def bus(number, path=None):
        daemon.searched.append(number)
        said = by_bus.get(f"bus{number}", {})
        if isinstance(said, Exception):
            raise said
        empty = {"found": [], "drivers": {}, "unasked": [], "in_use": {}, "held_low": False}
        return {"bus": number} | empty | said

    daemon.bus = bus


@linux
def test_searching_shows_what_matters_and_the_empty_buses_in_one_line(client, daemon, four_buses):  # noqa: F811
    well, broken = gauge(client, "Room", "0x49"), gauge(client, "Broken", "0x48")
    tent = gauge(client, "Tent", "0x48", bus=4, path="platform/soc/fe804000.i2c/multiplexer 0070 channel 0")
    gone = gauge(client, "Unplugged", "0x49", bus=9, path="platform/scb/usb1/1-1/1-1.9/1-1.9:1.0")
    daemon.states = {well.id: RUNNING, broken.id: ERROR, tent.id: RUNNING, gone.id: ERROR}
    # Before a search: Mycodo's own devices, without a word on whether they answer
    page = client.get("/system")
    assert "4 set up" in page.text and "Not searched yet" in page.text and "Doesn't answer" not in page.text
    assert "On a bus this computer doesn't have now" in page.text and "Unplugged" in page.text
    plays(
        daemon,
        bus1={
            "found": ["0x44", "0x62"],
            "in_use": {"0x49": [well.id]},
            "drivers": {"0x68": "rtc-ds1307", "0x70": "pca954x"},
        },
        # What is on bus 1 answers on its multiplexer's channels too
        bus4={"found": ["0x44", "0x49", "0x62", "0x68", "0x70"], "in_use": {"0x48": [tent.id]}},
        bus5={"found": ["0x44", "0x49", "0x62", "0x68", "0x70"]},
    )
    part = client.post("/system/i2c", data={"csrf": token(page)}, headers=HTMX)
    assert part.status_code == 200 and "<html" not in part.text
    # Not the one of an HDMI port
    assert daemon.searched == [1, 4, 5, 7]
    text = " ".join(unescape(part.text).split())
    assert "4 set up" in text and "2 in error" in text and "2 found that aren't set up." in text
    assert text.count("<code>0x62</code>") == 1 and text.count("<code>0x49</code>") == 2
    assert 'href="/inputs/add?q=SCD4' in text and 'href="/inputs/add?q=SHT3' in text
    # A module that takes every address isn't a guess
    assert "Atlas" not in text
    assert text.count("Doesn't answer") == 1 and "rtc-ds1307" in text and "pca954x" not in text
    assert "Multiplexer at 0x70: 1 of its 2 channels has something" in text or "1 of its 2 channels have" in text
    assert "Nothing found on 2 buses: 5, 7" in text and "Bus 20: an HDMI port's own bus" in text
    # It's kept, and the timer's part is without the list of buses
    assert "Last searched:" in client.get("/system").text
    lines = client.get("/system/i2c", headers=HTMX).text
    assert "<code>0x62</code>" in lines and "<details" not in lines
    # Without JavaScript the page is loaded again
    plain = client.post("/system/i2c", data={"csrf": token(page)})
    assert (plain.status_code, plain.headers["location"]) == (303, "/system#i2c")


@linux
def test_a_search_that_doesnt_go_well(client, daemon, four_buses):  # noqa: F811
    broken = gauge(client, "Broken", "0x48")
    daemon.states = {broken.id: ERROR}
    page = client.get("/system")
    plays(daemon, bus1=DaemonRefused("I2C bus 1 didn't respond in time"), bus7={"found": [], "held_low": True})
    text = client.post("/system/i2c", data={"csrf": token(page)}, headers=HTMX).text
    # The others are searched all the same. What didn't respond says nothing of a device on it
    assert daemon.searched == [1, 4, 5, 7] and "didn't respond in time" in text.replace("&#39;", "'")
    assert "held low" in text and "Doesn't answer" not in text and "Nothing found on 2 buses:" in text
    # The daemon is down: what was found before stays, with why there's nothing newer
    daemon.up = False
    daemon.bus = Daemon.bus.__get__(daemon)
    text = client.post("/system/i2c", data={"csrf": token(page)}, headers=HTMX).text
    assert "nothing could be searched" in text and "held low" in text


@linux
def test_a_search_says_nothing_of_what_came_later(client, daemon, four_buses, monkeypatch):  # noqa: F811
    broken = gauge(client, "Broken", "0x48")
    daemon.states = {broken.id: ERROR}
    plays(daemon)

    def says_so():
        return "Doesn't answer" in client.get("/system").text

    def search():
        client.post("/system/i2c", data={"csrf": token(client.get("/system"))})

    search()
    assert says_so()
    # It has measured since, and is in error for another reason
    daemon.states = {broken.id: ERROR | {"last_measured_at": "2999-01-01T00:00:00+00:00"}}
    assert not says_so()
    daemon.states = {broken.id: ERROR | {"last_measured_at": "2020-01-01T00:00:00+00:00"}}
    assert says_so()
    # Its settings were saved since
    client.devices.update(broken.id, name="Mended")
    assert not says_so()
    search()
    assert says_so()
    # And it was long ago
    monkeypatch.setattr(hardware, "SAYS_SO_FOR", -1.0)
    assert not says_so()


@linux
def test_an_address_thats_hidden_is_nobodys(client, daemon, four_buses):  # noqa: F811
    board = client.devices.add("input", "atlas_ph", name="By USB")
    serial = {"connection": "uart", "uart": {"device": "/dev/ttyUSB0", "baud": 9600}}
    hidden = {"i2c": {"bus": 1, "address": "0x63", "path": None}}
    client.devices.update(board.id, options=board.options | hidden | serial, enabled=True)
    daemon.states = {board.id: ERROR}
    plays(daemon, bus1={"found": ["0x63"]})
    page = client.get("/system")
    text = client.post("/system/i2c", data={"csrf": token(page)}, headers=HTMX).text
    assert "By USB" not in text and "0 set up" in text and "1 found" in text and "<code>0x63</code>" in text
    # By I2C it's the board's
    client.devices.update(board.id, options=board.options | hidden)
    text = client.get("/system/i2c", headers=HTMX).text
    assert "By USB" in text and "1 set up" in text and "0 found" in text


def test_the_page_is_one_column_of_sections(client, daemon):  # noqa: F811
    gauge(client, "Room", "0x48")
    daemon.pin_list = pin_list()
    page = client.get("/system").text
    sections = [unescape(name) for name in re.findall(r'^ *<section class="card"[^>]*>\s*<h2>(.*?)</h2>', page, re.M)]
    rest = ["Updates", "Title of the browser tab", "Anonymous statistics", "This installation"]
    assert sections == ["Daemon", "Pins", "I2C devices", "Computer", *rest]


@linux
def test_who_may_search(client, daemon, four_buses):  # noqa: F811
    plays(daemon)
    assert client.post("/system/i2c", data={"csrf": "wrong"}).status_code == 403 and daemon.searched == []
    as_role(client, "monitor")
    page = client.get("/system")
    assert page.status_code == 200 and 'action="/system/i2c"' not in page.text
    refused = client.post("/system/i2c", data={"csrf": token(page)})
    assert refused.status_code == 403 and daemon.searched == []


def test_a_computer_without_buses(client, daemon):  # noqa: F811
    assert 'id="i2c"' not in client.get("/system").text
    assert client.get("/system/i2c", headers=HTMX).text == ""
    gauge(client, "Lost", "0x48")
    page = client.get("/system").text
    assert "Lost" in page and "This computer shows no I2C bus" in page


def test_the_computer(client, daemon, system, tmp_path):  # noqa: F811
    def put(name, text):
        file = system / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(text.encode())

    # What isn't there isn't shown
    bare = client.get("/system/computer", headers=HTMX).text
    assert (
        re.search(r"<dt>Storage</dt><dd>[\d.]+ of [\d.]+ GB in use<", bare)
        and "Memory" not in bare
        and "Power supply" not in bare
    )
    put("proc/device-tree/model", "Raspberry Pi 4 Model B Rev 1.4\0")
    put("proc/meminfo", "MemTotal:        3881656 kB\nMemFree: 1 kB\nMemAvailable:    2976360 kB\n")
    put("proc/uptime", "259560.33 1000000.00\n")
    put("sys/class/thermal/thermal_zone0/type", "cpu-thermal\n")
    put("sys/class/thermal/thermal_zone0/temp", "48199\n")
    put("sys/class/hwmon/hwmon2/name", "rpi_volt\n")
    put("sys/class/hwmon/hwmon2/in0_lcrit_alarm", "0\n")
    page = client.get("/system/computer", headers=HTMX).text
    assert "Raspberry Pi 4 Model B Rev 1.4<" in page and "0.9 of 3.7 GB in use" in page and "48 °C" in page
    assert "3 days" in page and "enough voltage" in page
    put("sys/class/hwmon/hwmon2/in0_lcrit_alarm", "1\n")
    assert "the voltage is too low" in client.get("/system").text


@pytest.mark.parametrize(
    ("seconds", "said"),
    [
        (59, (0, "minutes")),
        (3599, (59, "minutes")),
        (3600, (1, "hours")),
        (172799, (47, "hours")),
        (172800, (2, "days")),
    ],
)
def test_how_long_it_has_been_on(seconds, said):
    assert hardware._how_long(seconds) == said
