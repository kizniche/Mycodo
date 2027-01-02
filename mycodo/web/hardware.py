"""What the System page shows of the computer: its pins, the devices on its I2C buses, and how it's doing."""

import asyncio
import contextlib
import re
import shutil
import socket
import time
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from starlette.concurrency import run_in_threadpool

from mycodo.hardware.i2c import buses, for_hdmi, identity, what
from mycodo.registry import LoadedModule
from mycodo.registry import options as option_tools
from mycodo.services import DeviceInfo
from mycodo.web.daemon import DaemonClient, DaemonDown, DaemonRefused
from mycodo.web.devices import KINDS, Row, Site, plain, row_of

ROOT = Path("/")
# A module that takes more addresses than this says nothing about what's at one of them
SUGGESTED_OF = 16
# A search of all buses ends after this, in seconds: one whose line is held takes a while to say so
SEARCH_TIME = 25.0
# For this long a search says which devices don't answer, in seconds: later, that may be over
SAYS_SO_FOR = 600.0
PATHS = {kind.key: kind.path for kind in KINDS}


def page_of(device: DeviceInfo) -> str:
    return f"/{PATHS.get(device.kind, 'inputs')}/{device.id}"


def _chosen(module: LoadedModule | None, device: DeviceInfo, wanted: str) -> list[Any]:
    """What a device's options of a type are set to."""
    return option_tools.chosen(module.options, device.options, wanted) if module is not None else []


# ---- Pins ----


@dataclass
class PinView:
    """One pin of the header, as the drawing of the board shows it."""

    number: int
    # What colour it has: power33, power5, ground, used (by a device), idle (its device isn't active), bus, system, free
    kind: str
    # GPIO17, or "Ground"
    name: str
    # What has it, and its page
    who: str = ""
    link: str = ""
    # What else the pin can be
    also: str = ""
    # How its device is doing, or whether the pin is high: a word, and how it's shown (on, off, bad)
    state: str = ""
    look: str = ""
    # More devices set to the same pin
    more: tuple[str, ...] = ()

    @property
    def title(self) -> str:
        """All of it, for where there's no room."""
        parts = [f"Pin {self.number}", self.name, self.who or self.also, self.state, *self.more]
        return " · ".join(part for part in parts if part)


@dataclass
class Header:
    board: str
    rows: list[tuple[PinView, PinView]]
    # How many of its pins devices of Mycodo's are set to, and how many nothing has
    used: int
    free: int


_POWER = {"3.3 V": "power33", "5 V": "power5"}
_BUS_PIN = re.compile(r"(?:SDA|SCL)(\d+)$")
# What a part of the chip is called in the function of a pin, and for a person
_PARTS = (
    (re.compile(r"(?:TXD|RXD|CTS|RTS)\d*$"), "Serial port"),
    (re.compile(r"SPI(\d+)_"), "SPI bus {}"),
    (re.compile(r"PWM"), "PWM"),
    (re.compile(r"(?:PCM|I2S)"), "I2S"),
)


def _part(function: str) -> str:
    for pattern, words in _PARTS:
        if found := pattern.match(function):
            return words.format(*found.groups())
    return function


async def header(site: Site, listed: Sequence[DeviceInfo]) -> Header | None:
    """The board's header. None when the daemon doesn't say, or for a computer without one Mycodo knows."""
    said = await site.daemon.pins(levels=True)
    if said is None:
        return None
    pins = {pin["header"]: pin for pin in said["pins"] if pin.get("header")}
    power = {int(number): name for number, name in (said["board"].get("power") or {}).items()}
    last = max((*pins, *power), default=0)
    if not pins or not power:
        return None
    states, live = await site.daemon.devices(), await site.daemon.channels()
    users: dict[str, list[DeviceInfo]] = defaultdict(list)
    several = set()
    # An active one comes first
    for device in sorted(listed, key=lambda one: not one.enabled):
        names = {
            str(name).strip().upper()
            for name in _chosen(site.registry.find(device.kind, device.module), device, "gpio_pin")
        }
        for name in names:
            users[name].append(device)
        if len(names) > 1:
            several.add(device.id)
    on_bus, software = await run_in_threadpool(lambda: (_count_by_bus(site, listed), _software_buses()))
    on_one_wire = [one for one in listed if _is_on(site.registry.find(one.kind, one.module), "1wire")]
    levels = said.get("levels") or {}

    def view(number: int) -> PinView:
        if number not in pins:
            name = power.get(number, "")
            return PinView(number, _POWER.get(name, "ground"), name)
        pin = pins[number]
        name, level = str(pin["name"]), levels.get(pin["name"]) or {}
        function = str(level.get("function") or "")
        high = "" if level.get("high") is None else "high" if level["high"] else "low"
        if users.get(name.upper()):
            device, *others = users[name.upper()]
            one = PinView(number, "used" if device.enabled else "idle", name, device.name, page_of(device))
            one.more = tuple(f"also set for {other.name}" for other in others)
            one.state, one.look = _device_state(device, states.get(device.id), live, device.id in several, high)
            return one
        also, holder = str(pin.get("also") or ""), str(pin.get("holder") or "")
        bus = int(by_chip.group(1)) if (by_chip := _BUS_PIN.match(function)) else software.get(holder)
        if bus is not None:
            count = on_bus.get(bus, 0)
            devices = f"{count} device{'' if count == 1 else 's'}" if count else ""
            return PinView(number, "bus", name, f"I2C bus {bus}", "#i2c", also, devices)
        if function not in ("", "input", "output", "none"):
            return PinView(number, "bus", name, _part(function), also=also)
        if holder:
            who = _holder(holder)
            if who == "1-Wire" and len(on_one_wire) == 1:
                return PinView(number, "bus", name, on_one_wire[0].name, page_of(on_one_wire[0]), state=who)
            several_on_it = f"{len(on_one_wire)} devices" if who == "1-Wire" and on_one_wire else ""
            return PinView(number, "bus" if who == "1-Wire" else "system", name, who, also=also, state=several_on_it)
        if pin.get("reserved"):
            return PinView(number, "system", name, also or "the system's", state="reserved")
        if pin.get("pwm"):
            return PinView(number, "free", name, also=also, state="set up for PWM")
        return PinView(number, "free", name, also=also, state=high)

    views = [view(number) for number in range(1, last + 1)]
    kinds = [one.kind for one in views]
    return Header(
        str(said["board"].get("name") or ""),
        list(zip(views[::2], views[1::2], strict=False)),
        kinds.count("used") + kinds.count("idle"),
        kinds.count("free"),
    )


def _is_on(module: LoadedModule | None, interface: str) -> bool:
    return module is not None and interface in module.declaration.get("interfaces", ())


def _holder(holder: str) -> str:
    """Who has a pin that no device's settings name: a part of Linux, or what the daemon says of it."""
    inside = re.fullmatch(r"the system \((.+)\)", holder)
    if inside is None:
        return holder
    if inside.group(1).startswith(("onewire", "w1")):
        return "1-Wire"
    return holder


def _device_state(
    device: DeviceInfo, status: Mapping[str, Any] | None, live: Mapping[str, Any], several: bool, high: str
) -> tuple[str, str]:
    """How the device on a pin is doing, in a word, and how that's shown."""
    if not device.enabled:
        return "not active", "off"
    if status is None or status["state"] in ("starting", "stopped"):
        return (status["state"] if status else "not running"), "off"
    if status["state"] == "error":
        return "error", "bad"
    if device.kind != "output":
        return high, ""
    if several or len(device.channels) != 1:
        # Which pin is which channel's is the module's to know
        return "", ""
    now = live.get(device.channels[0].id) or {}
    if now.get("state") == "on" and device.channels[0].type == "pwm" and now.get("amount") is not None:
        return f"{plain(now['amount'])} %", "on"
    return {"on": ("on", "on"), "off": ("off", "off")}.get(str(now.get("state")), ("", ""))


# ---- I2C ----


# A multiplexer's channel, as identity() has it: the bus it's on, the chip's address, and which channel
_CHANNEL = re.compile(r"(.+)/(?:multiplexer ([0-9a-f]+) )?channel (\S+)")


@dataclass
class Line:
    """Something on a bus: a device of Mycodo's, the system's, or one that answers and isn't set up."""

    address: str
    # A device of Mycodo's, with how it's doing
    row: Row | None = None
    link: str = ""
    # Whether it answered when the bus was searched. None when it wasn't asked.
    answers: bool | None = None
    # The driver of the system that has it
    driver: str = ""
    # The modules for a chip with this address
    could: list[LoadedModule] = field(default_factory=list)
    # Which channel of a multiplexer
    channel: str = ""


@dataclass
class BusView:
    number: int
    words: str
    path: str | None
    lines: list[Line] = field(default_factory=list)
    # None when it wasn't searched, "" when that went well
    problem: str | None = None
    held_low: bool = False
    unasked: bool = False
    hdmi: bool = False
    # The multiplexers on it: the address of each, how many channels it has, and what's on them
    under: list["Multiplexer"] = field(default_factory=list)

    @property
    def says(self) -> bool:
        """Whether there's anything to show of it, other than that it's empty."""
        return bool(self.lines or self.problem or self.held_low or any(one.says for one in self.under))


@dataclass
class Multiplexer:
    address: str
    channels: list[BusView] = field(default_factory=list)

    @property
    def says(self) -> bool:
        return any(one.says for one in self.channels)

    @property
    def occupied(self) -> int:
        return sum(1 for one in self.channels if one.says)


@dataclass
class BusesView:
    # The ones with something on them, and then every one there is
    shown: list[BusView]
    every: list[BusView]
    # Searched, and nothing was there
    empty: list[int]
    # Devices whose bus isn't on this computer now
    lost: list[Line]
    searched_at: str
    set_up: int
    wrong: int
    found: int
    problem: str = ""


@dataclass
class _Answer:
    found: frozenset[int] = frozenset()
    drivers: Mapping[int, str] = field(default_factory=dict)
    unasked: frozenset[int] = frozenset()
    held_low: bool = False
    problem: str = ""


def _count_by_bus(site: Site, listed: Sequence[DeviceInfo]) -> dict[int, int]:
    """How many devices are set to each bus, those behind its multiplexers with it."""
    paths = _paths()
    found: dict[int, set[str]] = defaultdict(set)
    for device, value in _on_buses(site, listed):
        number = _number(paths, value)
        path = paths.get(number) if number is not None else None
        for other, its in paths.items():
            if other == number or (path and its and path.startswith((f"{its}/multiplexer ", f"{its}/channel "))):
                found[other].add(device.id)
    return {number: len(devices) for number, devices in found.items()}


def _paths() -> dict[int, str | None]:
    sys = ROOT / "sys"
    return {number: identity(number, sys) for number in buses(sys)}


def _software_buses() -> dict[str, int]:
    """The buses made of any two pins, by what the daemon says has the pins: Linux names both by the bus."""
    found = {}
    for number in buses(ROOT / "sys"):
        name = _read(ROOT / "sys/bus/i2c/devices" / f"i2c-{number}" / "name")
        if name:
            found[f"the system ({name})"] = number
    return found


def _on_buses(site: Site, listed: Sequence[DeviceInfo]) -> Iterator[tuple[DeviceInfo, Mapping[str, Any]]]:
    for device in listed:
        for value in _chosen(site.registry.find(device.kind, device.module), device, "i2c"):
            if isinstance(value, Mapping) and value.get("address"):
                yield device, value


def _number(paths: Mapping[int, str | None], value: Mapping[str, Any]) -> int | None:
    """The number a device's bus has now: it follows its bus by what it is, whatever number it was saved with."""
    if value.get("path"):
        return next((number for number, path in paths.items() if path == value["path"]), None)
    number = value.get("bus")
    return number if isinstance(number, int) and number in paths else None


def _address(number: int) -> str:
    return f"0x{number:02x}"


class Search:
    """What answered when the buses were last searched, which is kept until the web server ends."""

    def __init__(self) -> None:
        # By what the bus is, so that another bus with its number later isn't taken for it
        self._answers: dict[str, _Answer] = {}
        self._at = ""
        self._problem = ""
        self._one_at_a_time = asyncio.Lock()

    async def search(self, daemon: DaemonClient) -> None:
        """Ask every bus, one after another. Not those of HDMI ports, which are for the monitor."""
        async with self._one_at_a_time:
            sys = ROOT / "sys"
            until = time.monotonic() + SEARCH_TIME
            answers: dict[str, _Answer] = {}
            self._problem = ""
            for number, path in (await run_in_threadpool(_paths)).items():
                if path is None or await run_in_threadpool(for_hdmi, number, sys):
                    continue
                if time.monotonic() > until:
                    self._problem = "Searching took too long, so not every bus was searched."
                    break
                try:
                    said = await daemon.bus(number, path)
                except DaemonDown:
                    self._problem = "The daemon isn't running, so nothing could be searched."
                    return
                except DaemonRefused as error:
                    answers[path] = _Answer(problem=str(error))
                    continue
                answers[path] = _Answer(
                    frozenset(int(one, 16) for one in (*said["found"], *said["in_use"])),
                    {int(one, 16): str(driver) for one, driver in said["drivers"].items()},
                    frozenset(int(one, 16) for one in said["unasked"]),
                    bool(said["held_low"]),
                )
            self._answers, self._at = answers, datetime.now(UTC).isoformat()

    def view(
        self, site: Site, listed: Sequence[DeviceInfo], states: Mapping[str, Mapping[str, Any]]
    ) -> BusesView | None:
        """The buses with what's on them. None for a computer that has none, and no device set to one.
        Reads files: it's for a thread."""
        sys = ROOT / "sys"
        paths = _paths()
        own: dict[int | None, dict[int, list[DeviceInfo]]] = defaultdict(lambda: defaultdict(list))
        for device, value in _on_buses(site, listed):
            own[_number(paths, value)][int(str(value["address"]), 16)].append(device)
        if not paths and not own:
            return None
        every = []
        for number, path in paths.items():
            bus = BusView(number, what(number, sys), path, hdmi=for_hdmi(number, sys))
            answer = self._answers.get(path) if path else None
            if answer is not None:
                bus.problem, bus.held_low, bus.unasked = answer.problem, answer.held_low, bool(answer.unasked)
            bus.lines = self._lines(site, own[number], states, answer, self._above(path))
            every.append(bus)
        shown = _under(every)
        lines = [line for bus in every for line in bus.lines]
        lost = self._lines(site, own[None], states, None, frozenset())
        rows = [line for line in (*lines, *lost) if line.row is not None]
        return BusesView(
            shown=[bus for bus in shown if bus.says],
            every=every,
            empty=[bus.number for bus in every if bus.problem == "" and not bus.says],
            lost=lost,
            searched_at=self._at,
            set_up=len(rows),
            wrong=sum(1 for line in rows if line.row is not None and line.row.state == "error"),
            found=sum(1 for line in lines if line.row is None and not line.driver),
            problem=self._problem,
        )

    def _above(self, path: str | None) -> frozenset[int]:
        """What answers on the bus a multiplexer is on. It answers on every channel too: it's shown once."""
        found: set[int] = set()
        while path and (channel := _CHANNEL.fullmatch(path)):
            path = channel.group(1)
            if answer := self._answers.get(path):
                found |= answer.found | set(answer.drivers)
        return frozenset(found)

    def _is_newest(self, device: DeviceInfo, status: Mapping[str, Any] | None) -> bool:
        """Whether the search is the last that's known of whether a device answers: it wasn't long ago, and the
        device has neither measured nor been changed since."""
        if not self._at:
            return False
        searched, measured = datetime.fromisoformat(self._at), (status or {}).get("last_measured_at")
        if (datetime.now(UTC) - searched).total_seconds() > SAYS_SO_FOR or device.updated_at > searched:
            return False
        return not measured or datetime.fromisoformat(measured) < searched

    def _lines(
        self,
        site: Site,
        own: Mapping[int, Sequence[DeviceInfo]],
        states: Mapping[str, Mapping[str, Any]],
        answer: _Answer | None,
        above: frozenset[int],
    ) -> list[Line]:
        lines = []
        # A problem, or a line that's held low, says nothing of any address
        asked = answer if answer is not None and not answer.problem and not answer.held_low else None
        for address, devices in own.items():
            answers = None
            if asked is not None and address not in asked.unasked and address not in asked.drivers:
                answers = address in asked.found
            for device in devices:
                module = site.registry.find(device.kind, device.module)
                row = row_of(device, module, states.get(device.id), [], [])
                since = answers if self._is_newest(device, states.get(device.id)) else None
                lines.append(Line(_address(address), row, page_of(device), since))
        if asked is not None:
            for address, driver in asked.drivers.items():
                # A multiplexer's own line is the heading of its channels
                if address not in own and address not in above and not driver.startswith("pca954x"):
                    lines.append(Line(_address(address), driver=driver))
            for address in asked.found - set(own) - above:
                lines.append(Line(_address(address), could=_modules_for(site, address)))
        return sorted(lines, key=lambda line: int(line.address, 16))


def _modules_for(site: Site, address: int) -> list[LoadedModule]:
    """The modules for a chip that can have this address."""
    found = []
    for kind in ("input", "output"):
        for module in site.registry.all(kind):
            for option in module.options:
                known = option.get("addresses") or ()
                if option["type"] != "i2c" or len(known) > SUGGESTED_OF:
                    continue
                if address in {int(one, 16) for one in known}:
                    found.append(module)
    return found


def _under(every: Sequence[BusView]) -> list[BusView]:
    """The buses that are no channels of another, each with its multiplexers."""
    by_path = {bus.path: bus for bus in every if bus.path}
    top = []
    for bus in every:
        matched = _CHANNEL.fullmatch(bus.path or "")
        parent = by_path.get(matched.group(1)) if matched else None
        if matched is None or parent is None:
            top.append(bus)
            continue
        chip, channel = matched.group(2), matched.group(3)
        address = f"0x{chip[-2:]}" if chip else ""
        for line in bus.lines:
            line.channel = channel
        mux = next((one for one in parent.under if one.address == address), None)
        if mux is None:
            mux = Multiplexer(address)
            parent.under.append(mux)
        mux.channels.append(bus)
    return top


# ---- The computer ----


@dataclass
class ComputerView:
    """How the computer is doing. None is what it doesn't say."""

    model: str = ""
    # Whether its power supply gives enough voltage now: only a Raspberry Pi says
    weak: bool | None = None
    celsius: float | None = None
    memory: tuple[float, float] | None = None
    disk: tuple[float, float] | None = None
    # How long it has been on, in a number of minutes, hours or days
    on_for: tuple[int, str] | None = None
    address: str = ""
    wireless: bool | None = None


def _read(file: Path) -> str:
    try:
        return file.read_bytes().decode("utf-8", "replace").strip("\0\n ")
    except OSError:
        return ""


def computer(data_dir: Path) -> ComputerView:
    """Read from files of Linux's, each of which may not be there. For a thread."""
    found = ComputerView()
    found.model = _read(ROOT / "proc/device-tree/model") or _read(ROOT / "sys/class/dmi/id/product_name")
    for sensor in sorted((ROOT / "sys/class/hwmon").glob("hwmon*")):
        if _read(sensor / "name") == "rpi_volt" and (alarm := _read(sensor / "in0_lcrit_alarm")):
            found.weak = alarm != "0"
    found.celsius = _celsius()
    sizes = dict(re.findall(r"^(\w+):\s+(\d+) kB", _read(ROOT / "proc/meminfo"), re.MULTILINE))
    with contextlib.suppress(KeyError):
        total = int(sizes["MemTotal"]) / 2**20
        found.memory = total - int(sizes["MemAvailable"]) / 2**20, total
    with contextlib.suppress(OSError):
        usage = shutil.disk_usage(data_dir if data_dir.exists() else ROOT)
        # As df has it: what's reserved for root counts as neither
        found.disk = usage.used / 2**30, usage.free / 2**30
    with contextlib.suppress(ValueError, IndexError):
        found.on_for = _how_long(float(_read(ROOT / "proc/uptime").split()[0]))
    found.address, found.wireless = _network()
    return found


def _celsius() -> float | None:
    zones = [(_read(zone / "type").lower(), zone / "temp") for zone in (ROOT / "sys/class/thermal").glob("thermal_*")]
    for part in ("cpu", "x86_pkg", "soc", "acpitz"):
        for name, file in sorted(zones):
            with contextlib.suppress(ValueError):
                if part in name:
                    return int(_read(file)) / 1000
    return None


def _how_long(seconds: float) -> tuple[int, str]:
    minutes = int(seconds // 60)
    if minutes < 60:
        return minutes, "minutes"
    return (minutes // 60, "hours") if minutes < 48 * 60 else (minutes // (24 * 60), "days")


def _network() -> tuple[str, bool | None]:
    """The address other computers in the network reach this one at, and whether that's by Wi-Fi."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as way:
        try:
            # Sends nothing: it only has Linux choose the way out. The address is one set aside for examples.
            way.connect(("192.0.2.1", 9))
            address = str(way.getsockname()[0])
        except OSError:
            return "", None
    for line in _read(ROOT / "proc/net/route").splitlines()[1:]:
        name, destination, *_ = line.split()
        if destination == "00000000":
            return address, (ROOT / "sys/class/net" / name / "wireless").exists()
    return address, None
