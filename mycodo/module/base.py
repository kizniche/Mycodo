"""The classes a module subclasses, and what a running module can use.

A module gets everything through ``self``: its options, its saved state, a logger, other
devices' values, the store. It never opens the database or reaches into the daemon. What's
listed here is the whole API, so anything else in Mycodo can change without breaking a module.

A method that takes time can be a plain ``def`` (Mycodo runs it in a thread) or an ``async def``
(run on the daemon's event loop). A Function's methods are all plain ``def``.
"""

import logging
import re
from collections.abc import Awaitable, Mapping, MutableMapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, ClassVar, Protocol

from mycodo.methods import Answer as MethodAnswer
from mycodo.module import calc as calculations
from mycodo.module.program import Run
from mycodo.sun import HORIZON, Place, SunDay
from mycodo.sun import sun as sun_at

API_VERSION = 1
# A value's name in braces, in a text an Action fills in
_PLACE = re.compile(r"\{([a-z_][a-z0-9_]*)\}")


class ModuleError(Exception):
    """Something the module wants the user to read: shown as the device's error."""


class SetupError(ModuleError):
    """The device can't start, with the reason: ``SetupError("No BME280 at 0x76")``."""


@dataclass(frozen=True)
class Reading:
    """A measurement's newest value."""

    # In its storage unit
    value: float
    time: datetime
    # Seconds since it arrived, which setting the system's clock doesn't change
    age: float


@dataclass(frozen=True)
class Change:
    """A new value of a measurement, an output channel that was switched, or a device that's doing otherwise."""

    # "measurement", "channel" or "device"
    kind: str
    id: str
    # A measurement's value in its storage unit, or what a channel is at: "on", "off" or a duty cycle.
    # None from when it isn't known. Or a device's state, as ``self.devices.state()`` says it.
    value: str | float | None
    time: datetime

    def of(self, option: Any) -> bool:
        """Whether it's of what's chosen in an option of type ``measurement``, ``channel`` or ``device``."""
        return option is not None and self.id == str(getattr(option, self.kind, option))


@dataclass(frozen=True)
class Answer:
    """What became of something that was asked of an output channel."""

    # "done"; "waiting" for something to be over, and then it's done, if it's still asked for; "failed"; or
    # "taken_over": a user or another Action asked for something else meanwhile, or, for what was only to go
    # on, before
    state: str
    # What it waits for, or what went wrong
    why: str = ""
    # It's to be off, nothing else asks for it to be on, and only for a moment it isn't yet: its shortest time
    # on isn't over, or its Output is at it. What must not be on together with it waits for that
    going_off: bool = False

    @property
    def done(self) -> bool:
        return self.state == "done"


@dataclass(frozen=True)
class About:
    """What's set for an output channel, and whether a user has the say over it now."""

    # "on_off", "pwm", or "amount" for one that gives a volume or another amount
    type: str
    # The shortest time it's on and off, in seconds: an "on" that's shorter lasts so long all the same
    min_on: float = 0.0
    min_off: float = 0.0
    # Who switches it by a manual override. Empty: nobody
    override: str = ""
    # For an amount: it's a level that stays, such as a valve's position, and not a dose that's given once
    level: bool = False
    # Whether what this Function asked of it last still counts: its time isn't over, and no failure ended it
    asked: bool = False
    # For an amount that's given once: its Output says itself what it's at, so it's "off" once all of it was given
    reports: bool = False


class Outputs(Protocol):
    """Switching other devices' output channels. A channel is an option of type ``channel``.

    What a Function sets is its **request**: it counts until the Function asks for something else, or
    doesn't work any more. Several Functions can want something of one channel: it's on while any of
    them asks for on. When runs fail, its requests end, and what a run asks for counts once that run has
    worked: so ask in every run, or at least again after one that failed. An amount (a volume) isn't a
    request: it's given once. What an Input sets is
    switched once too, and it's told with a ModuleError when that isn't done.

    What an Action of a Function sets is that Function's request: it ends when the Function is deactivated
    or fails. Asked without a time, it counts until the next Action or a user switches the channel. An
    Action can't switch a channel its own Function controls, and "off" doesn't win over another Function
    that asks for on. An Action of an Input switches once, as an Input does.
    """

    def set(
        self,
        channel: Any,
        state: str | None = None,
        amount: float | None = None,
        duration: float | None = None,
        going_on: bool = False,
        lapses: float | None = None,
    ) -> Answer:
        """Turn a channel "on" or "off", or set an amount (a duty cycle, a volume), optionally for some seconds.

        ``going_on`` and ``lapses`` are for a Function or its Action that asks in steps, like a ramp. For an
        amount that's given once, and for an Input, they change nothing.

        :param going_on: ask only while what this last asked of the channel still counts. Otherwise nothing is
            asked, and the answer is "taken_over" with why: a user set a manual override or switched it, another
            Action of this Function asked for something else, or its time is over. So it doesn't go on against
            them. Another Function's Action only takes its place where both ask without a duration: the last one
            counts then.
        :param lapses: without a duration, the seconds after which it ends all the same unless it's asked again.
            It counts as asked for without an end, so another Action that asks so takes its place, and nothing
            is left on when the one that asks in steps ends in the middle.
        """

    def off(self, channel: Any) -> Answer: ...

    def release(self, channel: Any) -> None:
        """For a Function: ask for nothing of the channel any more."""

    def keep_off(self, channel: Any, why: str, wait: bool = True) -> Answer:
        """For a Function: keep the channel off whoever asks for it (a tank is empty), until ``free()``.
        It stays so when the Function fails: whether its reason is over isn't known then.

        :param wait: False to go on at once, and not when the Output has answered: the answer is "waiting" then.
            For several channels, where one that doesn't answer isn't to hold up the next.
        """

    def free(self, channel: Any) -> None:
        """For a Function: the reason to keep the channel off is over."""

    def state(self, channel: Any) -> str | float | None:
        """ "on", "off", an amount, or None when it isn't known."""

    def about(self, channel: Any) -> About:
        """For a Function or its Action: a channel's type and its shortest times, as they're set now, and
        whether a user has overridden it."""


class Devices(Protocol):
    """Other devices, each an option of type ``device`` of this one: only those chosen in its own options."""

    def state(self, device: Any) -> str:
        """How a device is doing: "inactive", "starting", "running" or "error". One that was in error stays so
        until it runs."""

    def activate(self, device: Any, active: bool = True) -> bool:
        """Activate a device, or deactivate it, as a user does on its page. False when it was that already:
        nothing is done then, so a device that runs isn't started again. Raises ModuleError with the reason
        when it can't be (an option it needs is missing)."""

    def command(self, device: Any, command: str, **fields: Any) -> str:
        """Run one of the commands a device's module declares, by its id, and return what it says. An
        Input also has ``measure``. Raises ModuleError when the device isn't running, has no such command,
        or the command fails. Not for the device's own commands: those are its methods."""


class Context(Protocol):
    """What Mycodo gives a running module. The daemon has one; mycodo.module.testing has one for tests."""

    # A Function's are others once it saved some
    options: Any

    @property
    def channels(self) -> Mapping[int, Any]: ...

    @property
    def measurements(self) -> Mapping[int, Any]: ...

    @property
    def log(self) -> logging.Logger | logging.LoggerAdapter[logging.Logger]: ...

    @property
    def state(self) -> MutableMapping[str, Any]: ...

    @property
    def outputs(self) -> Outputs: ...

    @property
    def devices(self) -> Devices: ...

    @property
    def clock_right(self) -> bool: ...

    @property
    def units(self) -> Any: ...

    @property
    def bus(self) -> Any: ...

    @property
    def stopping(self) -> bool: ...

    @property
    def run_state(self) -> MutableMapping[str, Any]: ...

    @property
    def on_time(self) -> bool: ...

    def stand_down(self, why: str) -> None: ...

    def save_options(self, values: Mapping[str, Any]) -> Any: ...

    def with_unit(self, measurement: Any, value: float, difference: bool = False, per: bool = False) -> str: ...

    def stored_in(self, measurement: Any) -> str | None: ...

    def name_of(self, chosen: Any) -> str: ...

    @property
    def period(self) -> float | None: ...

    def latest(self, measurement: Any, max_age: timedelta | float | None = None) -> float | None: ...

    def reading(self, measurement: Any, max_age: timedelta | float | None = None) -> Reading | None: ...

    def method(self, option: Any) -> MethodAnswer: ...

    def tracked(self, name: str) -> MethodAnswer: ...

    def program(self, option: Any) -> Run: ...

    def history(
        self, measurement: Any, since: datetime, until: datetime | None = None, every: timedelta | None = None
    ) -> list[tuple[datetime, float]]: ...

    def run_again(self, when: float | datetime) -> None: ...

    def show(self, text: str, details: Mapping[str, Any] | None = None) -> None: ...

    def waiting(self, why: str) -> None: ...

    def store(self, values: Mapping[int, float], time: datetime | None = None, late: bool = False) -> None: ...

    def sleep(self, seconds: float) -> None: ...

    def problem(self, message: str) -> None: ...

    def run_actions(self, which: str, values: Mapping[str, Any]) -> bool: ...

    def run_actions_in_order(self, lists: Sequence[tuple[str, Mapping[str, Any]]]) -> None: ...

    def end_actions(self) -> None: ...

    def send_message(
        self, text: str, title: str = "", by: Sequence[str] = (), to: Sequence[str] = (), needed: str = ""
    ) -> str: ...


class Module:
    """What every kind of module has."""

    # The module's declaration, set when Mycodo loads the file
    declaration: ClassVar[Mapping[str, Any]]

    def __init__(self, context: Context) -> None:
        self._context = context

    @property
    def period(self) -> float | None:
        """The device's period in seconds, as its user set it. None for a module without one."""
        return self._context.period

    @property
    def options(self) -> Any:
        """The device's options, checked against the declaration: ``self.options.i2c.address``."""
        return self._context.options

    @property
    def channels(self) -> Mapping[int, Any]:
        """The device's channels by number, each with its ``name`` and ``options`` (checked like the device's own)."""
        return self._context.channels

    @property
    def measurements(self) -> Mapping[int, Any]:
        """The device's measurements that are recorded, by channel number."""
        return self._context.measurements

    @property
    def log(self) -> logging.Logger | logging.LoggerAdapter[logging.Logger]:
        """The device's logger: every line names the device. ``self.log.debug()`` shows when the
        device's log level is set to debug."""
        return self._context.log

    @property
    def state(self) -> MutableMapping[str, Any]:
        """What the module saves for itself (calibration points, counters, totals), kept between restarts.

        A value is saved when it's assigned: ``self.state["points"] = points``. Changing a list
        or dict that's in it (``self.state["points"].append(x)``) saves nothing. Saving writes to
        the database, which takes a moment: in an ``async def`` method, do it sparingly.
        """
        return self._context.state

    @property
    def outputs(self) -> Outputs:
        return self._context.outputs

    @property
    def devices(self) -> Devices:
        """Activating other devices and running their commands: ``self.devices.command(self.options.pump,
        "calibrate")``."""
        return self._context.devices

    def send_message(
        self, text: str, title: str = "", by: Sequence[str] = (), to: Sequence[str] = (), needed: str = ""
    ) -> str:
        """Send the user a message, by every way that's set up on Mycodo's Notifications page. ``by`` can name
        some of them: ``["ntfy"]``, ``["email"]``. Without a title it has the device's name.

        It's queued, so this returns at once with a line for the log, and a server that can't be reached is
        tried again later. When nothing is set up the line begins with "Not sent:". Raises ModuleError for a way
        in ``by`` that isn't set up, or when more messages were sent in the last hour than the user has set.
        That's for all devices together: send one when something changes, not at every run. A device with a
        problem doesn't need this, since Mycodo tells of that itself.

        ``to`` is for Mycodo's own modules: other addresses than those that are set up.

        ``needed`` is for when somebody has something to do: ``"now"``, ``"still"`` when that's told of again, or
        ``"soon"`` for a word some time before. Those don't count toward the user's limit, but are 60 in an hour at
        most, and ``"still"`` isn't sent after 40. With ``"now"`` and ``"still"`` ntfy also wakes up a phone that only
        shows what's important.
        """
        return self._context.send_message(text, title, by, to, needed)

    @property
    def units(self) -> Any:
        """Converting between units: ``self.units.convert(value, "fahrenheit", "celsius")``."""
        return self._context.units

    @property
    def bus(self) -> Any:
        """The device's hardware: ``self.bus.i2c()`` is the I2C device its options name (mycodo.module.hardware)."""
        return self._context.bus

    @property
    def calc(self) -> Any:
        """Shared calculations: ``self.calc.dewpoint(temperature, humidity)``."""
        return calculations

    @property
    def stopping(self) -> bool:
        """True once the device is asked to stop: a method that loops returns when it is."""
        return self._context.stopping

    def name_of(self, chosen: Any) -> str:
        """What a measurement, a channel or a device is called, for a line someone reads: "Tent: Temperature".

        :param chosen: what's chosen in an option of that type. Empty when it isn't there any more.
        """
        return self._context.name_of(chosen)

    def latest(self, measurement: Any, max_age: timedelta | float | None = None) -> float | None:
        """Another measurement's newest value, in its storage unit, or None when there is none that new.

        ``measurement`` is an option of type ``measurement``. ``max_age`` is in seconds.
        """
        return self._context.latest(measurement, max_age)

    def reading(self, measurement: Any, max_age: timedelta | float | None = None) -> Reading | None:
        """As ``latest()``, with the value's time and its age in seconds."""
        return self._context.reading(measurement, max_age)

    def method(self, option: Any) -> MethodAnswer:
        """What the method that's picked in an option of type ``method`` gives now: a schedule's value at this
        time, or a program's at the step it's in::

            answer = self.method(self.options.brightness)
            if answer.what == "value":
                self.outputs.set(self.options.lamp, amount=answer.value)

        ``what`` says what the answer is. ``value`` is a number in the storage unit of the method's kind of
        measurement, or on or off as True or False. ``nothing`` says "nothing from here", ``not_started``
        and ``finished`` that there's no value yet or any more, and ``no_value`` that it can't say, with
        ``why``. A program also says where it stands (``answer.stands``).

        Mycodo keeps the place: a program begins when the device is activated with it, goes on after a
        restart, and has "Start over" on the device's page. A Function that asks is run again when the value
        next changes, and every 15 seconds along a line if it has no period.

        Where the same method can be picked in two options, name the option: ``self.method("brightness")``.
        """
        return self._context.method(option)

    def tracked(self, name: str) -> MethodAnswer:
        """The value of options declared with ``tracking.options(name, of=...)``: the number, what the method
        gives now, or the latest value of the measurement that's followed, whichever the user chose. It's an
        answer as ``method()`` gives one, with its value in the storage unit of the measurement it's for."""
        return self._context.tracked(name)

    def program(self, option: Any) -> Run:
        """The program that's picked in an option of type ``method``, at the place it's at: where it stands,
        which steps it passed, and to freeze it, go to another step or day, or begin again."""
        return self._context.program(option)

    def sun(self, day: date, latitude: float, longitude: float, zenith: float = HORIZON) -> SunDay:
        """The sun at a place on a day of the calendar: ``rise``, ``noon`` and ``set``, each a time in UTC. The
        place is the user's to choose: declare options for its latitude and longitude.

        Near the poles there are days without a sunrise and a sunset: they're None then, and ``up`` says whether
        the sun is up all day.

        :param latitude: in degrees, north is above 0
        :param longitude: in degrees, east is above 0
        :param zenith: how far from straight above the sun is at the moment that counts, in degrees. 96 gives
            civil dawn and dusk, 102 nautical and 108 astronomical ones.
        """
        if not isinstance(day, date):
            raise ModuleError("sun() takes a day: a date")
        if any(isinstance(one, bool) or not isinstance(one, int | float) for one in (latitude, longitude, zenith)):
            raise ModuleError("sun() takes a latitude, a longitude and a zenith: numbers, in degrees")
        # Only here: each process of a user's module begins with what this file loads, and few ask for the sun
        from mycodo.zone import system_zone

        try:
            return sun_at(Place(latitude, longitude), day, system_zone(), zenith)
        except OverflowError:
            raise ModuleError("sun() can't work out a day that far away") from None
        except ValueError as error:
            raise ModuleError(str(error)) from None

    def stored_in(self, measurement: Any) -> str | None:
        """The unit a measurement's values are in, by its key: ``"celsius"``. For ``self.units.convert()``. None
        when the measurement isn't there any more."""
        return self._context.stored_in(measurement)

    def with_unit(self, measurement: Any, value: float, difference: bool = False, per: bool = False) -> str:
        """A value of a measurement as its user reads it: in the unit it's shown in, such as "72.5 °F". For a
        line the module shows or logs.

        :param measurement: an option of type ``measurement``
        :param value: in the measurement's storage unit, as ``latest()`` and ``tracked()`` give it
        :param difference: it's one ("2 above"), which is converted without an offset
        :param per: it's something per unit of the measurement, such as a gain: "5.56 per °F"
        """
        return self._context.with_unit(measurement, value, difference, per)

    def history(
        self, measurement: Any, since: datetime, until: datetime | None = None, every: timedelta | None = None
    ) -> list[tuple[datetime, float]]:
        """Past values of a measurement as (time, value), averaged over windows of ``every`` when given."""
        return self._context.history(measurement, since, until, every)

    def store(self, values: Mapping[int, float], time: datetime | None = None, late: bool = False) -> None:
        """Record values by channel, in the units the declaration states, now or at ``time``.

        A time needs its time zone: ``datetime.now(UTC)``, not ``datetime.now()``.

        :param late: for values that aren't the newest there are, such as those a logger kept while Mycodo was off,
            and for ones that are recorded once more: they're only recorded. No Action and no Function is run
            because of them. Of several that come at once, all are late but the last.
        """
        self._context.store(values, time, late)

    def problem(self, message: str = "") -> None:
        """Say what's wrong while the device keeps running (no message for a while, a sensor that
        answers nonsense): the device is shown in error with it. An empty message when it's right
        again. For something it can't go on with, raise ModuleError instead.
        """
        self._context.problem(message)

    def sleep(self, seconds: float) -> None:
        """Wait, but return at once when the device is asked to stop.

        For a plain ``def`` method. In an ``async def`` one, use ``await asyncio.sleep(seconds)``.
        """
        self._context.sleep(seconds)

    # Each method a module writes returns an awaitable when it's an async def: the types say so
    def setup(self) -> Awaitable[None] | None:
        """Open the hardware. Import the module's libraries here, not at the top of the file."""

    def teardown(self) -> Awaitable[None] | None:
        """Release what setup() opened."""

    @classmethod
    def validate(cls, options: Any) -> None:
        """Check options against each other. Raise ModuleError with what to change.

        An option that has no value yet is None, also a required one: this runs when a device
        is added with the defaults, before the user has set anything.
        """

    @classmethod
    def find(cls, option: str) -> Sequence[tuple[str, str]]:
        """What's there to choose from for a text option declared with ``"finds": True``: the fans of the computer,
        the plugs in the network. Each is the value the option gets, and how a page describes it. There's no
        device yet, so nothing of ``self`` is there. Raise ModuleError when it can't be looked for."""
        return []

    @classmethod
    def upgrade_options(cls, version: int, options: dict[str, Any]) -> dict[str, Any]:
        """Convert options saved by ``options_version`` ``version`` of this module to the current ones."""
        return options


class Input(Module):
    """Measures something.

    Mycodo calls ``measure()`` every period. An Input declared with ``listens`` has ``listen()``
    called once instead: it records with ``self.store()`` and returns when ``self.stopping`` is set.
    """

    def measure(self) -> Mapping[int, float] | Awaitable[Mapping[int, float]]:
        """The values by channel, in the units the declaration states."""
        raise NotImplementedError

    def listen(self) -> Awaitable[None] | None:
        raise NotImplementedError


class Output(Module):
    """Switches something. Mycodo does the timing (on for a duration, startup and shutdown states).

    A plain ``def set`` is called for one channel at a time. An ``async def`` one is called for a
    channel while it's still busy with another, so one that doesn't answer doesn't hold up the
    rest: only calls for the same channel wait for each other. A ``set`` that fails raises: an off
    whose time has come is then tried again until it works.
    """

    def set(
        self, channel: int, state: str | None = None, amount: float | None = None, duration: float | None = None
    ) -> Awaitable[None] | None:
        raise NotImplementedError

    def get(self, channel: int) -> str | float | None | Awaitable[str | float | None]:
        """The channel's state as the hardware reports it, or None when it can't be read."""
        return None


class Function(Module):
    """Works with other devices: a PID, a Conditional, a Trigger.

    ``run()`` is called every period, at a time it asked for with ``run_again()``, and, when it's
    declared with ``on_change``, whenever a measurement or a channel in its options has a new value.
    Its methods are plain ``def``, on a thread of its own: it can wait without holding anything up.

    An option of type ``channel`` declared with ``controls`` is one it controls for as long as it's
    active: off while it doesn't ask for it.
    """

    def run(self) -> None:
        """Do what the Function is for, as things are now."""
        raise NotImplementedError

    def changed(self, change: Change) -> None:
        """Called before ``run()`` for each change since the last time, in order: for a Function that
        mustn't miss one, such as a short press of a button."""

    @property
    def run_state(self) -> MutableMapping[str, Any]:
        """What the Function was in the middle of (the step of a method, the time that's left). As
        ``state``, but emptied when a user deactivates it, so it begins anew when it's activated again.
        What ``teardown()`` writes to it then isn't kept."""
        return self._context.run_state

    def run_again(self, when: float | datetime) -> None:
        """Run again in some seconds, or at a time (with its time zone), besides every period. It counts
        for the next run only: each says again when it wants the one after it."""
        self._context.run_again(when)

    def show(self, text: str, **details: Any) -> None:
        """Say what it's doing, in one line for its page and the list: "22.3 °C, setpoint 24, heating
        at 37 %". Shown until it says something else.

        :param details: the same for a program that asks Mycodo's API, by names of your own: numbers, texts, yes or no
            (``mode="hold"``). They're in the device's status under ``details``, 20 at most.
        """
        self._context.show(text, details)

    def waiting(self, why: str) -> None:
        """Say, in a run, that it can't know yet what it wants of the channels it controls: "No
        measurement yet". They stay as they are, for as long as they would have, instead of going off. One
        that was set "on" without a time stays on for as long as this waits, so give a time.

        In a command, it says that one that stood down has a say again: what it can keep off is then kept off
        even if its next run fails."""
        self._context.waiting(why)

    def stand_down(self, why: str) -> None:
        """Say, in a run, that it wants no say over the channels it controls: "Paused". They go to their
        default state, or to the next Function that controls them, and a user can switch them. Until a run
        that doesn't say it: also after a restart, where one that's paused takes nothing over first."""
        self._context.stand_down(why)

    @property
    def on_time(self) -> bool:
        """In a run: whether it's one of those its period is for. False for one between them, since something
        changed, a setting was saved, or it asked for it."""
        return self._context.on_time

    def save_options(self, **values: Any) -> None:
        """Change some of its own options, as a user does on its page: a command that sets the setpoint. Only
        ones declared ``live``, and none that choose a device or a measurement, or hold a password or code.
        ``self.options`` has them when this returns, unless a user has just saved something else too that the
        Function is started again for: then it has them after that. Raises ModuleError with what's wrong with a
        value.

        It writes the settings, and is for what a user asked for, not for each run: what the module keeps for
        itself goes in ``self.state``."""
        self._context.options = self._context.save_options(values)

    @property
    def clock_right(self) -> bool:
        """Whether the system's clock is known to be right. On a computer without a clock of its own it
        isn't, from when it starts until the time has come from the network or a user says it's right."""
        return self._context.clock_right

    def run_actions(self, which: str = "", /, **values: Any) -> bool:
        """Start this Function's Actions, passing them the values, and return at once: they run in order
        beside the Function, so one that waits doesn't hold it up. What each did is in the Function's log.

        Returns False when they were left out because the ones started before still run (the Function
        can be set to start them over instead). ``which`` names the list, for a Function that declares
        several. An Action's text can hold any of the values by its name, as ``{value}``: ``name``,
        ``value``, ``unit`` and ``message`` are the usual ones, and Mycodo adds ``time``, and ``name``
        when none is given.
        """
        return self._context.run_actions(which, values)

    def run_actions_in_order(self, *lists: tuple[str, Mapping[str, Any]]) -> None:
        """Start several lists of Actions one after the other, each with its values, and return at once: the
        next begins when the one before it is done. One that still runs from before is waited for, or started
        over where the Function is set to that. What's asked for while these go on comes after them."""
        self._context.run_actions_in_order(lists)

    def end_actions(self) -> None:
        """End this Function's Actions, for one that a user stops: those that still run, and what they asked of
        outputs, which then go off, or to what another Function wants of them. What the Function itself asks for
        stays. Lists started after this wait until each Action has ended."""
        self._context.end_actions()


class Action(Module):
    """Does one thing when its Function or Input says so: switch an output, send an email."""

    def run(self, values: Mapping[str, Any]) -> str:
        """Do it, and return a line for the log. ``values`` is what its Function or Input passes.

        It has a time limit: what the module declares, or 60 seconds. ``self.stopping`` is true, and
        ``self.sleep()`` returns, when this run is to end: its Function was deactivated, or its Actions
        are started over. It's false again at the next run.
        """
        raise NotImplementedError

    @staticmethod
    def fill(text: str, values: Mapping[str, Any]) -> str:
        """Put the values into a text, each where its name is in braces: "{name} is at {value} {unit}".
        Braces around anything else stay as they are."""

        def put(found: re.Match[str]) -> str:
            if found[1] not in values:
                return found[0]
            value = values[found[1]]
            if value is None:
                return ""
            if isinstance(value, datetime):
                return value.astimezone().strftime("%Y-%m-%d %H:%M:%S")
            if isinstance(value, float):
                return f"{value:.6g}"
            return str(value)

        return _PLACE.sub(put, str(text))
