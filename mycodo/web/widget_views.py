"""What each kind of widget shows: put together from its settings, the devices there are and what the daemon says.

A graph's values aren't here: it asks for them itself (see ``mycodo.web.graphs``).
"""

import math
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from starlette.concurrency import run_in_threadpool

from mycodo.measurements import MeasurementStore, Point
from mycodo.methods import words
from mycodo.registry import Registry
from mycodo.registry.commands import offered
from mycodo.services import DeviceInfo, MethodService, WidgetInfo
from mycodo.services.devices import ChannelInfo, channel_label
from mycodo.services.places import Places
from mycodo.text import lasts
from mycodo.units import UnitError, Units
from mycodo.units.automatic import SECOND, STEPS, number, round_number, said, written, written_of
from mycodo.web import forms, gauges, graphs, histories, programs, trends
from mycodo.web.ages import age_of, is_old
from mycodo.web.daemon import DaemonClient
from mycodo.web.devices import KINDS, ChannelView, Row, Value, row_of, shown_values, unbroken
from mycodo.widgets import RUNS, WIDGETS, WidgetKind, span_of

# Where a gauge begins and ends by itself, by what's measured: the unit these are in, and the two ends
USUAL = {
    "temperature": ("celsius", 0.0, 50.0),
    "ion_concentration": ("ph", 0.0, 14.0),
}
PATHS = {one.key: one.path for one in KINDS}
# The kinds of widget that show a program that runs
OF_A_RUN = ("program", "steps", "to_do")
# Who did something, as the daemon was told by the pages and the API (what a name can be: mycodo.services.users)
WHO = re.compile(r"(^|\bby )the user [a-z0-9](?:[a-z0-9._-]*[a-z0-9_-])?")


@dataclass
class ShownValue:
    """One value of a widget."""

    name: str
    # What it's of, as far as the widget shows it: the device, what's measured, the channel
    of: str = ""
    text: str = ""
    symbol: str = ""
    time: str = ""
    old: bool = False
    # As a number, in the unit it's shown in
    number: float | None = None
    # A length of time as its numbers, each with its unit: 9 d, 14 h, 24 min
    pairs: Sequence[tuple[str, str]] = ()


@dataclass
class Light:
    """One light of an Indicator."""

    name: str
    # on, off, wrong (a device that failed), or unknown
    state: str
    color: str
    text: str = ""
    time: str = ""
    # The page of the device, for one that shows how a device is doing
    href: str = ""


@dataclass
class ShownHistory:
    """What an On/Off History says of one measurement."""

    name: str
    color: str
    # That of the dot beside what it's at now
    dot: str = "gray"
    # on, off or unknown, and what the user calls it
    state: str = "unknown"
    called: str = ""
    # How long it has been so, and whether it was already when the time that's looked at began
    lasted: str = ""
    longer: bool = False
    times: int = 0
    # Too many values to look at each: it was on at least so often, and for about so long
    about: bool = False
    total: str = ""
    part: str = ""
    longest: str = ""
    # When it was on last, and for how long
    last: str = ""
    last_for: str = ""
    # The paths of the strip: where it's on, and where it isn't known
    on: str = ""
    unknown: str = ""
    # Nothing is known of all of that time, or only of this much of it
    nothing: bool = False
    known: str = ""
    # What the user calls it while it's on
    on_called: str = ""
    # It's all the time from then on
    known_since: bool = False


def _trend_span(options: Mapping[str, Any]) -> int:
    """How many seconds the small drawing of a Control widget goes back."""
    return max(60, round(float(options.get("trend_minutes") or 30) * 60))


def _close_enough(options: Mapping[str, Any]) -> tuple[float, float]:
    """How far below and above the setpoint is close enough for a Function that regulates, by its options."""
    if options.get("setpoint_source", "number") == "number" and options.get("lasts") == "for":
        distance = float(options.get("time_near") or 0.0)
        return distance, distance
    band = float(options.get("band") or 0.0)
    return float(options.get("below") or band), float(options.get("above") or band)


# Where the method is that the setpoint comes from, by where it's from
BY_METHOD = {"schedule": "setpoint_method", "program": "setpoint_program"}


def _step_of(options: Mapping[str, Any], one: graphs.Measured | None) -> str:
    """What − and + change a setpoint by."""
    if options.get("step"):
        return round_number(float(options["step"]))
    kind = one.measurement.kind if one is not None else ""
    return {"temperature": "0.5", "ion_concentration": "0.1"}.get(kind, "1")


@dataclass
class ShownPID:
    row: Row
    setpoint: ShownValue | None = None
    # The setpoint that's set on its page, while it doesn't run
    set_to: str = ""
    now: ShownValue | None = None
    # How much it asks of its outputs, and what makes that up
    asks: list[Value] = field(default_factory=list)
    parts: list[Value] = field(default_factory=list)
    # The field for another setpoint, where it goes by a number, and what − and + change it by
    to: forms.Field | None = None
    step: str = ""
    # What sets the setpoint where it isn't a number: the method with its step, or the measurement
    source: str = ""
    # auto, hold, by_hand or paused, and what it asks of its outputs in words. "" while the daemon doesn't say it
    mode: str = ""
    gives: str = ""
    # How much its program says that it gives, in percent, while that's in the setpoint's place
    power: str = ""
    # By hand: how much it gives, whether it can only be on or off, and which sides it has: raise, lower, both or one
    percent: str = ""
    only_on_off: bool = False
    direction: str = ""
    # Its set time: what's left of it, and how it stands (counts, begins, away, over or stands). "" without one
    left: str = ""
    time: str = ""
    # The small drawing, once it was read. None: it isn't yet, or nothing was measured
    trend: trends.Trend | None = None
    trend_of: str = ""


@dataclass
class ShownWidget:
    """A widget as the page shows it."""

    info: WidgetInfo
    kind: WidgetKind | None
    title: str
    options: Mapping[str, Any]
    # The devices whose news it shows
    devices: list[str] = field(default_factory=list)
    values: list[ShownValue] = field(default_factory=list)
    # How many of its measurements aren't there any more, or weren't chosen yet
    missing: int = 0
    # Whether nothing was chosen for it at all
    empty: bool = False
    # By the kind of widget: a gauge's drawing, an Indicator's lights, an Output's channel with its name and its
    # device, how a device is doing, and a PID
    gauge: gauges.Drawing | None = None
    # What a gauge's value should be, in words
    setpoint: str = ""
    lights: list[Light] = field(default_factory=list)
    # None: they aren't worked out yet, and the page asks for them
    histories: list[ShownHistory] | None = None
    span: str = ""
    channel: ChannelView | None = None
    channel_name: str = ""
    row: Row | None = None
    pid: ShownPID | None = None
    # A program that runs. None: its Function has none, or it can't be read
    program: programs.ShownProgram | None = None
    # The programs that can be picked for it, by ID and name, and which it has
    programs: Sequence[tuple[str, str]] = ()
    program_id: str = ""
    # The page of the device it's of
    href: str = ""

    @property
    def called(self) -> str:
        """What it's called where it has to have a name."""
        return self.info.name or (self.kind.name if self.kind else self.info.kind)


def chosen(item: Mapping[str, Any], what: str = "measurement", option: str = "") -> str:
    """The ID of what an option chose, "" for nothing.

    :param what: what it chooses
    :param option: the option's ID, where that's another
    """
    one = item.get(option or what)
    return str(one.get(what) or "") if isinstance(one, Mapping) else ""


def items(options: Mapping[str, Any], name: str) -> list[Mapping[str, Any]]:
    return [item for item in options.get(name) or [] if isinstance(item, Mapping)]


def _range(low: float | None, high: float | None, color: str = "", name: str = "") -> gauges.Range:
    """From one value to another, whichever of them is the higher: a unit can count the other way round."""
    if low is not None and high is not None and low > high:
        low, high = high, low
    return gauges.Range(low, high, color, name)


def _switched(item: Mapping[str, Any], convert: Callable[[float], float | None]) -> Callable[[float], bool]:
    """Whether something counts as on at a value: from and up to the ones that are set, or else at any but 0.

    :param convert: makes a stored value, as the settings have them, one of those that are asked about
    """
    low, high = (convert(float(item[end])) if item.get(end) is not None else None for end in ("on_from", "on_to"))
    if low is None and high is None:
        return lambda value: value != 0
    return _range(low, high).has


def _paired(text: str) -> list[tuple[str, str]]:
    """The numbers of a length of time, each with its unit."""
    words = text.split()
    return list(zip(words[::2], words[1::2], strict=True)) if len(words) % 2 == 0 else []


def _as_wide(pairs: Sequence[tuple[str, str]]) -> str:
    """As many digits as a length of time is wide, with its units smaller than its numbers."""
    return "0" * math.ceil(sum(len(number) + 0.6 * len(unit) + 0.4 for number, unit in pairs))


def _short(text: str) -> str:
    """A length of time without its smallest unit, where it has three: "9 d 14 h" of "9 d 14 h 24 min"."""
    return unbroken(" ".join(text.split()[:4]))


def _told(name: str, item: Mapping[str, Any], known: histories.History, span: float) -> ShownHistory:
    """:param span: how many seconds it looks back"""

    def long(seconds: float) -> str:
        # A whole number of seconds: nothing that's stored says when something changed more exactly
        return unbroken(said(round(seconds) if seconds >= 1 else seconds, SECOND))

    found = ShownHistory(name, str(item.get("color") or "green"), about=known.about)
    found.nothing = not known.known
    if known.now is not None:
        found.state = "on" if known.now else "off"
        found.called = str(item.get("on_text" if known.now else "off_text") or "")
        found.dot = found.color if known.now else str(item.get("off_color") or "gray")
    found.on_called = str(item.get("on_text") or "")
    # A few seconds would be wrong a few seconds later, as it's asked for again after up to a minute
    found.lasted, found.longer = long(known.lasted) if known.lasted >= 60 else "", known.longer
    times = known.times
    found.times, found.total = len(times), long(known.total)
    if known.known:
        # "Never in 30 days" would be wrong of a sensor that was added yesterday
        if known.known < 0.98 * span:
            found.known = _short(long(known.known))
            # Known from some time on, without much that's missing after that
            after = sum(one.seconds for at, one in enumerate(known.stretches) if at or one.on is not None)
            found.known_since = known.known >= 0.98 * after
        part = 100 * known.total / known.known
        found.part = "< 0.01\u00a0%" if 0 < part < 0.01 else f"{round_number(float(f'{part:.3g}'))}\u00a0%"
    if times:
        found.longest = long(max(one.seconds for one in times))
        if not known.now:
            found.last, found.last_for = times[-1].start.isoformat(), long(times[-1].seconds)
    found.on, found.unknown = histories.drawn(known, True), histories.drawn(known, None)
    return found


def nameless(said: Any) -> Any:
    """What the daemon says, with "a user" in place of a user's name."""
    if isinstance(said, str):
        return WHO.sub(r"\1a user", said)
    if isinstance(said, Mapping):
        return {key: nameless(value) for key, value in said.items()}
    return [nameless(one) for one in said] if isinstance(said, list) else said


class Views:
    """The devices there are, and what the daemon says of them, for some widgets.

    :param names: whether users are named: not for someone who only sees dashboards, such as a display on the wall
    """

    def __init__(
        self,
        registry: Registry,
        devices: Sequence[DeviceInfo],
        methods: MethodService,
        places: Places,
        names: bool = True,
    ) -> None:
        self.registry, self.methods, self.places = registry, methods, places
        self.names = names
        self.units: Units = registry.units
        self.measured = graphs.measured_by_id(devices)
        self.devices = {one.id: one for one in devices}
        self.channels: dict[str, tuple[DeviceInfo, ChannelInfo]] = {
            channel.id: (one, channel) for one in devices if one.kind == "output" for channel in one.channels
        }
        self.latest: Mapping[str, Mapping[str, Any]] = {}
        self.states: Mapping[str, Mapping[str, Any]] = {}
        self.live: Mapping[str, Mapping[str, Any]] = {}
        # By the device's ID
        self.programs: dict[str, programs.ShownProgram] = {}
        # Those that can be picked, by ID and name
        self.pickable: list[tuple[str, str]] = []
        # By the widget's ID, for those that were asked for: by the item's place, what's known of it
        self.histories: dict[str, dict[int, histories.History]] = {}
        # By the widget's ID, what was read for its small drawing
        self.trends: dict[str, trends.Known] = {}
        # By their IDs, for a Control widget whose setpoint is one's
        self.method_names: dict[str, str] = {}

    async def ask(self, daemon: DaemonClient, widgets: Sequence[WidgetInfo]) -> None:
        """Ask the daemon for what these widgets show, and for nothing else."""
        ids = sorted({one for widget in widgets for one in self._measurements(widget)} & self.measured.keys())
        kinds = {widget.kind for widget in widgets}
        if ids:
            self.latest = await daemon.latest(ids)
        if ids or kinds & {"indicator", "pid", "device", "output", *OF_A_RUN}:
            self.states = await daemon.devices()
        if "output" in kinds:
            self.live = await daemon.channels()
        if not self.names:
            self.states, self.live = nameless(self.states), nameless(self.live)
        controls = [self.devices.get(chosen(one.options, "device")) for one in widgets if one.kind == "pid"]
        if any(one is not None and one.options.get("setpoint_source") in BY_METHOD for one in controls):
            self.method_names = {one.id: one.name for one in await run_in_threadpool(self.methods.all)}
        runs = {chosen(one.options, "device") for one in widgets if one.kind in OF_A_RUN}
        runs |= {
            id
            for one in widgets
            if one.kind == "gauge" and self._is_run(id := chosen(one.options, "device", "setpoint_of"))
        }
        runs &= self.devices.keys()
        if runs:
            kept = await daemon.runs()
            await run_in_threadpool(self._read_programs, runs, kept)

    def _is_run(self, device_id: str) -> bool:
        return device_id in self.devices and self.devices[device_id].module in RUNS

    def _read_programs(self, runs: Iterable[str], kept: Mapping[str, Mapping[str, Any]]) -> None:
        methods = {one.id: one for one in self.methods.all()}
        every = [(one.id, one.name) for one in methods.values() if one.type == "program" and one.rows and not one.fault]
        self.pickable = sorted(every, key=lambda one: one[1].casefold())
        for run in runs:
            now = self.places.run_now(run, kept.get(run))
            if now is not None and now.program.id in methods:
                self.programs[run] = programs.shown(self.units, now, methods[now.program.id])

    def _measurements(self, info: WidgetInfo) -> list[str]:
        options = info.options
        if info.kind == "measurement":
            return [chosen(item) for item in items(options, "values")]
        if info.kind == "gauge":
            holds = self.devices.get(chosen(options, "device", "setpoint_of"))
            own = [one.id for one in holds.measurements if one.channel == 0] if holds is not None else []
            return [chosen(options), chosen(options, option="maximum_of"), *own]
        if info.kind == "indicator":
            return [chosen(item) for item in items(options, "lights")]
        if info.kind == "history":
            return [chosen(item) for item in items(options, "things")]
        device = self.devices.get(chosen(options, "device"))
        if device is None or (info.kind == "device" and not options.get("show_values")):
            return []
        own = [one.id for one in device.measurements]
        return [*own, chosen(device.options)] if info.kind == "pid" else own

    def show(self, info: WidgetInfo) -> ShownWidget:
        kind, options = WIDGETS.get(info.kind), info.options
        found = ShownWidget(info, kind, info.name if options.get("show_title", True) else "", options)
        draw = {
            "graph": self._graph,
            "measurement": self._measurement,
            "gauge": self._gauge,
            "indicator": self._indicator,
            "history": self._history,
            "output": self._output,
            "pid": self._pid,
            "device": self._device,
            **dict.fromkeys(OF_A_RUN, self._program),
        }.get(info.kind)
        if draw is not None:
            draw(found)
        return found

    def _state(self, device_id: str) -> str:
        return str((self.states.get(device_id) or {}).get("state", "unknown"))

    def _of(self, found: ShownWidget, item: Mapping[str, Any]) -> graphs.Measured | None:
        """The measurement an item shows, whose device's news the widget then waits for."""
        one = self.measured.get(chosen(item))
        if one is None:
            found.missing += 1
        elif one.device.id not in found.devices:
            found.devices.append(one.device.id)
        return one

    # By the kind of widget

    def _graph(self, found: ShownWidget) -> None:
        lines = items(found.options, "lines")
        found.empty = not lines
        for item in lines:
            self._of(found, item)

    def _measurement(self, found: ShownWidget) -> None:
        values = items(found.options, "values")
        found.empty = not values
        for item in values:
            one = self._of(found, item)
            if one is not None:
                found.values.append(self.value(item, found.options, one))

    def _gauge(self, found: ShownWidget) -> None:
        options = found.options
        one = self.measured.get(chosen(options))
        if one is None:
            found.empty = True
            return
        found.devices = [one.device.id]
        shown = self.value(options, options, one)
        found.values = [shown]
        unit, symbol, convert = graphs.shown_in(self.units, one.measurement)
        by_size = graphs.by_size(one.measurement)

        def end(value: Any) -> float | None:
            return convert(float(value)) if value is not None else None

        in_values = [item for item in items(options, "ranges") if item.get("counted") != "part"]
        fixed = [_range(end(item.get("from_value")), end(item.get("to_value"))) for item in in_values]
        at = shown.number if shown.text else None
        most = end(options.get("maximum"))
        if chosen(options, option="maximum_of"):
            most = self._most(found, unit)
        low, high = gauges.scale(end(options.get("minimum")), most, fixed, self._usual(one, unit, at), at)
        ranges = []
        for item in items(options, "ranges"):
            if item.get("counted") == "part" and most is None and chosen(options, option="maximum_of"):
                # How full it is can't be told
                continue
            color, name = str(item.get("color") or "green"), str(item.get("name") or "")
            ends = [end(item.get("from_value")), end(item.get("to_value"))]
            if item.get("counted") == "part":
                parts = (item.get("from_part"), item.get("to_part"))
                ends = [low + (high - low) * float(part) / 100 if part is not None else None for part in parts]
            ranges.append(_range(ends[0], ends[1], color, name))
        if options.get("show_maximum") and at is not None and most is not None:
            decimals = options.get("decimals")
            if by_size:
                shown.text, beside = written_of(at, most, by_size, decimals)
            else:
                beside = f"of {round_number(most)} {symbol if options.get('show_unit', True) else ''}".rstrip()
            shown.text, shown.symbol = unbroken(shown.text), unbroken(beside)
        if by_size == SECOND:
            # There's little room in the arc
            shown.text = _short(shown.text)
            shown.pairs = _paired(shown.text)
        setpoint = self._should_be(found, one, unit)
        if setpoint is not None:
            if by_size:
                found.setpoint = unbroken(said(setpoint, by_size))
            else:
                found.setpoint = unbroken(f"{round_number(setpoint)} {symbol}".rstrip())
        found.gauge = gauges.draw(
            options.get("style") != "arc",
            low,
            high,
            ranges,
            at,
            _as_wide(shown.pairs) if shown.pairs else shown.text or "–",
            shown.symbol,
            bool(options.get("show_scale", True)),
            float(options.get("value_size") or 1),
            float(options.get("unit_size") or 1),
            said=(lambda value: unbroken(said(value, by_size)) if value else "0") if by_size else "{:,.6g}".format,
            sizes=STEPS if by_size == SECOND else (),
            setpoint=setpoint,
        )

    def _should_be(self, found: ShownWidget, one: graphs.Measured, unit: str) -> float | None:
        """What a gauge's value should be, in its unit: what the Function that holds it goes by, or the program's
        value that's measured with the same measurement, or else the number that was set."""
        device = self.devices.get(chosen(found.options, "device", "setpoint_of"))
        try:
            if device is None:
                fixed = found.options.get("setpoint")
                _, _, convert = graphs.shown_in(self.units, one.measurement)
                return convert(float(fixed)) if fixed is not None else None
            if device.id not in found.devices:
                found.devices.append(device.id)
            if self._state(device.id) != "running":
                return None
            if self._is_run(device.id):
                program, its = self.programs.get(device.id), one.measurement.id
                measured = {str(item.get("value")): chosen(item) for item in items(device.options, "others")}
                which = next((id for id, by in measured.items() if by == its), None)
                which = "" if chosen(device.options) == its else which
                if program is None or which is None or which not in program.gives:
                    return None
                value, kind = program.gives[which]
                return self.units.convert(value, self.units.values_in(kind), unit)
            own = next((each for each in device.measurements if each.channel == 0), None)
            if own is None:
                return None
            shown = self.value({}, {}, graphs.Measured(device, own))
            if shown.number is None or not shown.text or shown.old:
                return None
            return self.units.convert(shown.number, graphs.shown_in(self.units, own)[0], unit)
        except (UnitError, ArithmeticError, ValueError):
            return None

    def _most(self, found: ShownWidget, unit: str) -> float | None:
        """The end of a gauge's scale that's measured: the newest value of the measurement it goes by. None without
        one, or when it measures something else than the gauge shows."""
        one = self._of(found, {"measurement": found.options.get("maximum_of")})
        point = self.latest.get(one.measurement.id) if one is not None else None
        if one is None or point is None:
            return None
        try:
            return self.units.convert(float(point["value"]), one.measurement.storage_unit, unit)
        except (UnitError, ArithmeticError, ValueError):
            return None

    def _usual(self, one: graphs.Measured, unit: str, at: float | None) -> tuple[float, float] | None:
        """:param at: the value that's shown, in that unit"""
        if graphs.by_size(one.measurement) == SECOND and at is not None and 0 <= at < STEPS[-1]:
            return 0.0, float(next(step for step in STEPS if step > at))
        if unit in ("percent", "bool"):
            return 0.0, 100.0 if unit == "percent" else 1.0
        stored, low, high = USUAL.get(one.measurement.kind, ("", 0.0, 0.0))
        try:
            convert = self.units.conversion(stored, unit)
        except UnitError:
            return None
        ends = sorted((convert(low), convert(high)))
        return ends[0], ends[1]

    def _indicator(self, found: ShownWidget) -> None:
        options = found.options
        lights = items(options, "lights")
        found.empty = not lights
        for item in lights:
            light = self._device_light(found, item) if item.get("shows") == "device" else self._light(found, item)
            if light is None:
                continue
            on, off = str(options.get("on_color") or "green"), str(options.get("off_color") or "red")
            if item.get("invert"):
                on, off = off, on
            light.color = {"on": on, "off": off, "wrong": "red"}.get(light.state, "yellow")
            found.lights.append(light)

    def _light(self, found: ShownWidget, item: Mapping[str, Any]) -> Light | None:
        one = self._of(found, item)
        if one is None:
            return None
        shown = self.value(item, {"show_unit": found.options.get("show_unit", True)}, one)
        if shown.number is None or shown.old:
            return Light(shown.of, "unknown", "", time=shown.time)
        _, _, convert = graphs.shown_in(self.units, one.measurement)
        on = _switched(item, convert)(shown.number)
        text = f"{shown.text} {shown.symbol}".strip()
        return Light(shown.of, "on" if on else "off", "", text, shown.time)

    async def look_back(
        self, info: WidgetInfo, store: MeasurementStore, kept: histories.Histories, now: datetime
    ) -> None:
        """Work out what an On/Off History shows. Raises StoreError."""
        found, span = {}, span_of(info.options)
        start = now - timedelta(seconds=span)
        for place, item in enumerate(items(info.options, "things")):
            one = self.measured.get(chosen(item))
            if one is not None:
                by = (item.get("on_from"), item.get("on_to"))
                is_on = _switched(item, lambda value: value)
                known = await kept.of(store, one, span, now, is_on, by)
                found[place] = histories.brought_up(known, one, self._newest(one), start, now, is_on)
        self.histories[info.id] = found

    def _newest(self, one: graphs.Measured) -> Point | None:
        """The newest value the daemon has of a measurement, as it's stored."""
        point = self.latest.get(one.measurement.id)
        try:
            if point is not None:
                return Point(one.measurement.id, datetime.fromisoformat(str(point["time"])), float(point["value"]))
        except (KeyError, ValueError, TypeError):
            pass
        return None

    def _history(self, found: ShownWidget) -> None:
        options = found.options
        things = items(options, "things")
        found.empty = not things
        found.span = unbroken(said(span_of(options), SECOND))
        known = self.histories.get(found.info.id)
        shown = []
        for place, item in enumerate(things):
            one = self._of(found, item)
            if one is not None and known is not None and place in known:
                name = str(item.get("name") or graphs.named(self.units, one))
                shown.append(_told(name, item, known[place], span_of(options)))
        found.histories = shown if known is not None else None

    def _device_light(self, found: ShownWidget, item: Mapping[str, Any]) -> Light | None:
        device = self.devices.get(chosen(item, "device"))
        if device is None:
            found.missing += 1
            return None
        if device.id not in found.devices:
            found.devices.append(device.id)
        row = self.row(device)
        states = {"running": "on", "inactive": "off", "stopped": "off", "error": "wrong"}
        name = str(item.get("name") or device.name)
        # The page writes what each state is called
        return Light(name, states.get(row.state, "unknown"), "", row.state, href=self.page(device))

    def _output(self, found: ShownWidget) -> None:
        device, channel = self.channels.get(chosen(found.options, "channel"), (None, None))
        if device is None or channel is None:
            found.empty = True
            return
        found.devices = [device.id]
        found.channel = ChannelView(channel, self.live.get(channel.id) if device.enabled else None)
        found.channel_name = channel_label(device.name, len(device.channels), channel.name, channel.number)
        found.row, found.href = self.row(device), self.page(device)

    def _device(self, found: ShownWidget) -> None:
        device = self.devices.get(chosen(found.options, "device"))
        if device is None:
            found.empty = True
            return
        found.devices = [device.id]
        found.row, found.href = self.row(device), self.page(device)

    def _program(self, found: ShownWidget) -> None:
        self._device(found)
        device = self.devices.get(chosen(found.options, "device"))
        if device is None:
            return
        found.program = self.programs.get(device.id)
        if found.info.kind != "program":
            return
        found.programs, found.program_id = self.pickable, chosen(device.options, "method", "program")
        # What's drawn over it has news of its own
        for item in (found.options, device.options):
            one = self.measured.get(chosen(item))
            if one is not None:
                found.devices = list(dict.fromkeys([*found.devices, one.device.id]))
                break

    def _pid(self, found: ShownWidget) -> None:
        options = found.options
        device = self.devices.get(chosen(options, "device"))
        if device is None:
            found.empty = True
            return
        found.devices, found.href = [device.id], self.page(device)
        row = self.row(device)
        shown = ShownPID(row)
        found.pid, found.row = shown, row
        by_channel = {one.measurement.channel: one for one in row.values if one.text and not one.old}
        if 0 in by_channel:
            shown.setpoint = self.value(options, {}, graphs.Measured(device, by_channel[0].measurement))
        shown.asks = [one for at, one in sorted(by_channel.items(), key=lambda two: two[0] or 0) if at in (1, 2)]
        shown.parts = [one for at, one in sorted(by_channel.items(), key=lambda two: two[0] or 0) if at in (3, 4, 5)]
        one = self.measured.get(chosen(device.options))
        if one is not None:
            if one.device.id not in found.devices:
                found.devices.append(one.device.id)
            shown.now = self.value(options, {}, one)
        command = next((one for one in offered(row.module, device.options) if one["id"] == "set_setpoint"), None)
        if command is not None:
            before = {"to": device.options.get("setpoint")}
            (shown.to,) = forms.fields(
                command["fields"], before, units=self.units, picks=self._picks(), around=device.options
            )
            unit = shown.to.in_unit
            shown.set_to = f"{shown.to.text} {unit.said}".strip() if unit is not None and shown.to.text else ""
            shown.step = _step_of(options, one)
        shown.source = self._sets_the_setpoint(device)
        self._as_it_says(shown, device)
        if one is not None and options.get("show_trend", True) and one.measurement.storage_unit != "bool":
            span = _trend_span(options)
            shown.trend_of = lasts(span)
            if (known := self.trends.get(found.info.id)) is not None:
                shown.trend = self._drawn(known, one, span)

    def _sets_the_setpoint(self, device: DeviceInfo) -> str:
        options, found = device.options, ""
        if options.get("setpoint_source") in BY_METHOD:
            picked = options.get(BY_METHOD[options["setpoint_source"]])
            wanted = str(picked.get("method") or "") if isinstance(picked, Mapping) else ""
            found = self.method_names.get(wanted, "")
        elif options.get("setpoint_source") == "measurement":
            follows = self.measured.get(chosen(options, "setpoint_measurement"))
            found = graphs.named(self.units, follows) if follows is not None else ""
        return found

    def _as_it_says(self, shown: ShownPID, device: DeviceInfo) -> None:
        """What the Function says of itself, in parts."""
        said = (self.states.get(device.id) or {}).get("details") or {}
        if self._state(device.id) != "running" or not isinstance(said, Mapping):
            return
        shown.mode, shown.direction = str(said.get("mode") or ""), str(device.options.get("direction") or "")
        gives = str(said.get("gives") or "")
        shown.gives = gives[:1].upper() + gives[1:]
        if shown.source and said.get("step"):
            shown.source = f"{shown.source}: {said['step']}"
        if said.get("power") is not None:
            shown.power = round_number(round(float(said["power"]), 1))
        if shown.mode == "by_hand":
            shown.percent = round_number(round(float(said.get("percent") or 0.0), 1))
            shown.only_on_off = bool(said.get("only_on_off"))
        if "time_left" in said:
            shown.left = words.time_left(float(said["time_left"]))
            shown.time = next(
                (
                    how
                    for how, is_so in (
                        ("over", said.get("time_over")),
                        ("stands", said.get("time_stands")),
                        ("begins", not said.get("time_reached")),
                        ("counts", said.get("time_counts")),
                    )
                    if is_so
                ),
                "away",
            )

    def _drawn(self, known: trends.Known, one: graphs.Measured, span: int) -> trends.Trend:
        _, _, convert = graphs.shown_in(self.units, one.measurement)
        point = self._newest(one)
        value = convert(point.value) if point is not None else None
        newest = (point.time, value) if point is not None and value is not None else None
        return trends.draw(known, span, datetime.now(UTC), newest)

    async def look_at_trend(self, info: WidgetInfo, store: MeasurementStore | None, kept: trends.Trends) -> None:
        """Read what the small drawing of a Control widget shows. Raises StoreError.

        :param store: None: what was read last will do
        """
        device = self.devices.get(chosen(info.options, "device"))
        one = self.measured.get(chosen(device.options)) if device is not None else None
        if device is None or one is None or not info.options.get("show_trend", True):
            return
        span, distance = _trend_span(info.options), _close_enough(device.options)
        setpoint = next((each for each in device.measurements if each.channel == 0), None)
        shows = one.measurement.display_unit, one.device.period, device.period
        key = (info.id, device.id, one.measurement.id, *shows, span, *distance)
        found = kept.last(key)
        if store is not None:
            of = graphs.Measured(device, setpoint) if setpoint is not None else None
            found = await kept.of(
                key, span, lambda: trends.read(store, self.units, one, of, distance, span, datetime.now(UTC))
            )
        if found is not None:
            self.trends[info.id] = found

    def _picks(self) -> forms.Picks:
        units = {
            one: (each.measurement.storage_unit, each.measurement.display_unit or each.measurement.storage_unit)
            for one, each in self.measured.items()
        }
        return forms.Picks(measured=units)

    # What they're put together from

    def page(self, device: DeviceInfo) -> str:
        return f"/{PATHS[device.kind]}/{device.id}" if device.kind in PATHS else ""

    def row(self, device: DeviceInfo) -> Row:
        """A device as its own page shows it."""
        module, status = self.registry.find(device.kind, device.module), self.states.get(device.id)
        values = shown_values(self.units, device, self.latest, status["state"] if status else "unknown")
        return row_of(device, module, status, values, [])

    def value(self, item: Mapping[str, Any], options: Mapping[str, Any], one: graphs.Measured) -> ShownValue:
        """The newest value of a measurement.

        :param item: the settings for this one: its name, decimal places and Max Age
        :param options: those for all of the widget: what's written beside a value
        """
        measurement, device = one.measurement, one.device
        _, symbol, convert = graphs.shown_in(self.units, measurement)
        parts = []
        if item.get("name"):
            parts.append(str(item["name"]))
        else:
            if options.get("show_name", True):
                parts.append(device.name)
            if options.get("show_measurement", True):
                parts.append(graphs.measures(self.units, device, measurement))
        if options.get("show_channel") and measurement.channel is not None:
            parts.append(f"CH{measurement.channel}")
        found = ShownValue(
            graphs.named(self.units, one), ", ".join(parts), symbol=symbol if options.get("show_unit", True) else ""
        )
        point = self.latest.get(measurement.id)
        if point is None or (measurement.on_change and float(point["value"]) < 0):
            # It has none since Mycodo's start, or it isn't known from then on
            return found
        value = convert(float(point["value"]))
        if value is None:
            return found
        found.number = value
        decimals = item.get("decimals")
        if by_size := graphs.by_size(measurement):
            found.text, unit = written(value, by_size, decimals)
            found.pairs = () if unit else _paired(found.text)
            found.text, found.symbol = unbroken(found.text), unit if options.get("show_unit", True) else ""
        elif decimals is not None:
            found.text = f"{value:,.{int(decimals)}f}"
        elif graphs.is_on_off(measurement):
            found.text = "On" if value else "Off"
        else:
            found.text = number(value)
        found.time = str(point.get("time", ""))
        try:
            age = age_of(found.time)
        except (ValueError, TypeError):
            return found
        most, state = item.get("max_age"), self._state(device.id)
        found.old = age > float(most) if most else is_old(age, state, device.period, measurement.on_change)
        return found
