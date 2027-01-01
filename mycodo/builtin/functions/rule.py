"""A rule: while something is so, it keeps outputs off or has them on, and runs Actions when that begins and ends.

Whether it's so has three answers, and a sensor that's gone is the third. What's kept off stays off then, since
nobody knows whether the tank has water. What's on, and the Actions, go by it as if it weren't so any more, but only
after a moment: an Input whose settings are saved is gone for a second, and that isn't a door that was closed.

It keeps what it's at over a restart of Mycodo, so a message isn't sent again for what was told of before.
"""

import contextlib
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from datetime import time as time_of_day
from typing import Any

from mycodo.control import conditions
from mycodo.control.conditions import ABOVE, BELOW, BETWEEN, OUTSIDE, Condition
from mycodo.control.driving import ON_OFF, PAUSE, PAUSED, PWM, RESUME
from mycodo.methods.schedule import moment
from mycodo.module import Change, Function, FunctionModule, ModuleError, SetupError, uptime
from mycodo.module.program import COUNTS_FOR
from mycodo.units import UnitError
from mycodo.zone import system_zone

DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
ALL, ANY = "all", "any"
# What a condition is about
MEASUREMENT, OUTPUT, DEVICE, TIME, DAY = "measurement", "output", "device", "time", "day"
ON, OFF, MISSING = "on", "off", "missing"
ACTIVE, NOT_ACTIVE, IN_ERROR = "active", "not_active", "error"
KEEP_OFF, DUTY = "keep_off", "duty"
BEGINS, ENDS = "begins", "ends"
ONCE, AGAIN = "once", "again"

OF_MEASUREMENT: dict[str, Any] = {"option": "about", "equals": MEASUREMENT}
OF_OUTPUT: dict[str, Any] = {"option": "about", "equals": OUTPUT}
OF_TIME: dict[str, Any] = {"option": "about", "equals": TIME}
ACTIONS = "Its Actions"

_LIMIT: Any = {"type": "measurement_value", "of": "measurement", "required": True}
_PERCENT: Any = {"type": "number", "min": 0, "max": 100, "unit": "%", "required": True}
_OF_TWO: dict[str, Any] = {"option": "measured", "in": [BETWEEN, OUTSIDE]}

MODULE: FunctionModule = {
    "kind": "function",
    "id": "rule",
    "name": "Rule",
    "manufacturer": "Mycodo",
    "description": "While something is so, it keeps an output off or has it on, and it runs Actions when that begins "
    "and when it ends: no heat without water, a message when the freezer is too warm, a fan that's on with the light.",
    "guide": [
        "Add what has to be so under Conditions, and below it the outputs that are to be kept off or on for that time. "
        "The Actions are in two lists: those it runs when it begins, and those when it ends. You need one of the "
        "three, not all of them.",
        "An output that's kept off is off for everything that asks for it, and by hand you're told why before you can "
        "switch it on anyway. It's also off while the rule doesn't know: until it has looked for the first time, and "
        "while a sensor it goes by gives no values. To keep it off only while the sensor works, use an Action.",
        "An output that's on for as long as something is so doesn't need an Action that switches it off again. After "
        "a restart of Mycodo it's on again if it's still so. What an Action switched on isn't.",
        "A Rule doesn't replace a safety device. Something that can start a fire or a flood needs a cut-off that works "
        "without a computer.",
    ],
    # At each change besides, and for a sensor that has stopped
    "period": 60,
    "on_change": True,
    "period_help": "It looks at every change at once, whatever this is. This is how often it looks besides.",
    "actions": [
        {"id": BEGINS, "label": "When it begins", "help": "Once what the conditions say is so."},
        {
            "id": ENDS,
            "label": "When it ends",
            "help": "Once it isn't so any more. Not when the rule is deactivated or paused.",
            "undoes": BEGINS,
        },
    ],
    "options": [
        {
            "id": "which",
            "type": "select",
            "label": "While",
            "choices": [
                {"value": ALL, "label": "All of the conditions are met"},
                {"value": ANY, "label": "Any of the conditions is met"},
            ],
            "default": ALL,
            "required": True,
        },
        {
            "id": "conditions",
            "type": "group_list",
            "label": "Conditions",
            "item_label": "Condition",
            "min_items": 1,
            "max_items": 20,
            "options": [
                {
                    "id": "about",
                    "type": "select",
                    "label": "About",
                    "choices": [
                        {"value": MEASUREMENT, "label": "A measurement"},
                        {"value": OUTPUT, "label": "An output"},
                        {"value": DEVICE, "label": "A device"},
                        {"value": TIME, "label": "The time of day"},
                        {"value": DAY, "label": "The day of the week"},
                    ],
                    "default": MEASUREMENT,
                    "required": True,
                },
                {
                    "id": "measurement",
                    "type": "measurement",
                    "label": "Measurement",
                    "required": True,
                    "show_if": OF_MEASUREMENT,
                },
                {
                    "id": "measured",
                    "type": "select",
                    "label": "Is",
                    "choices": [
                        {"value": ABOVE, "label": "Above"},
                        {"value": BELOW, "label": "Below"},
                        {"value": BETWEEN, "label": "Between"},
                        {"value": OUTSIDE, "label": "Not between"},
                        {"value": ON, "label": "On"},
                        {"value": OFF, "label": "Off"},
                        {"value": MISSING, "label": "Missing"},
                    ],
                    "default": ABOVE,
                    "required": True,
                    "show_if": OF_MEASUREMENT,
                    "help": "On and Off are for a switch. Missing: there's no value that still counts.",
                },
                _LIMIT
                | {"id": "limit", "label": "This value", "show_if": {"option": "measured", "in": [ABOVE, BELOW]}},
                _LIMIT | {"id": "low", "label": "This value", "show_if": _OF_TWO},
                _LIMIT | {"id": "high", "label": "And this one", "show_if": _OF_TWO},
                {
                    "id": "back",
                    "type": "measurement_value",
                    "of": "measurement",
                    "difference": True,
                    "min": 0,
                    "label": "Is over again once it's back by",
                    "show_if": {"option": "measured", "in": [ABOVE, BELOW, BETWEEN, OUTSIDE]},
                    "help": "So a value that wavers around the limit doesn't begin and end it each time. Above 30 °C "
                    "with 2 °C here begins over 30 °C, and is over at 28 °C. Empty is 0.",
                },
                {
                    "id": "max_age",
                    "type": "duration",
                    "label": "A measurement counts for",
                    "min": 1,
                    "default": COUNTS_FOR,
                    "required": True,
                    "show_if": OF_MEASUREMENT,
                    "help": "When its newest value is older than this, it's missing. Set it to more than twice the "
                    "time between two values of the sensor. A switch that's only recorded when it changes counts for "
                    "as long as its Input works.",
                },
                {
                    "id": "output",
                    "type": "channel",
                    "types": [ON_OFF, PWM],
                    "reads": True,
                    "label": "Output",
                    "required": True,
                    "show_if": OF_OUTPUT,
                },
                {
                    "id": "switched",
                    "type": "select",
                    "label": "Is",
                    "choices": [
                        {"value": ON, "label": "On"},
                        {"value": OFF, "label": "Off"},
                        {"value": ABOVE, "label": "Above a duty cycle"},
                        {"value": BELOW, "label": "Below a duty cycle"},
                        {"value": BETWEEN, "label": "Between two duty cycles"},
                    ],
                    "default": ON,
                    "required": True,
                    "show_if": OF_OUTPUT,
                },
                _PERCENT
                | {"id": "duty", "label": "Duty cycle", "show_if": {"option": "switched", "in": [ABOVE, BELOW]}},
                _PERCENT | {"id": "duty_low", "label": "From", "show_if": {"option": "switched", "equals": BETWEEN}},
                _PERCENT | {"id": "duty_high", "label": "To", "show_if": {"option": "switched", "equals": BETWEEN}},
                {
                    "id": "device",
                    "type": "device",
                    "kinds": ["input", "output", "function"],
                    "reads": True,
                    "label": "Device",
                    "required": True,
                    "show_if": {"option": "about", "equals": DEVICE},
                },
                {
                    "id": "doing",
                    "type": "select",
                    "label": "Is",
                    "choices": [
                        {"value": IN_ERROR, "label": "In error"},
                        {"value": ACTIVE, "label": "Active"},
                        {"value": NOT_ACTIVE, "label": "Not active"},
                    ],
                    "default": IN_ERROR,
                    "required": True,
                    "show_if": {"option": "about", "equals": DEVICE},
                },
                {"id": "from_time", "type": "time_of_day", "label": "From", "required": True, "show_if": OF_TIME},
                {
                    "id": "to_time",
                    "type": "time_of_day",
                    "label": "To",
                    "required": True,
                    "show_if": OF_TIME,
                    "help": "A time before the first one is on the next day: from 22:00 to 06:00.",
                },
                {
                    "id": "days",
                    "type": "multi_select",
                    "label": "Is one of",
                    "choices": [{"value": number, "label": name} for number, name in enumerate(DAYS)],
                    "required": True,
                    "show_if": {"option": "about", "equals": DAY},
                    "help": "A day begins at midnight.",
                },
                {
                    "id": "for_at_least",
                    "type": "duration",
                    "label": "For at least",
                    "min": 0,
                    "max": 31622400,
                    "default": 0,
                    "required": True,
                    "help": "It only counts once it has been so for that long without a break.",
                },
            ],
        },
        {
            "id": "outputs",
            "type": "group_list",
            "label": "Outputs while it's so",
            "item_label": "Output",
            "max_items": 20,
            "options": [
                {
                    "id": "output",
                    "type": "channel",
                    "types": [ON_OFF, PWM],
                    "label": "Output",
                    "required": True,
                    "holds": True,
                    "keeps_off": {"option": "how", "equals": KEEP_OFF},
                },
                {
                    "id": "how",
                    "type": "select",
                    "label": "Is",
                    "choices": [
                        {"value": KEEP_OFF, "label": "Kept off"},
                        {"value": ON, "label": "On"},
                        {"value": DUTY, "label": "At a duty cycle"},
                    ],
                    "default": KEEP_OFF,
                    "required": True,
                    "help": "Kept off is off, whatever else asks for it, and also while it isn't known. On is on "
                    "together with what else asks for it.",
                },
                _PERCENT
                | {
                    "id": "percent",
                    "label": "Duty cycle",
                    "show_if": {"option": "how", "equals": DUTY},
                    "help": "Where something else asks for more, it gets that.",
                },
            ],
        },
        {
            "id": "again_every",
            "type": "duration",
            "label": "Again while it lasts, every",
            "min": 1,
            "max": 31622400,
            "section": ACTIONS,
            "help": "Runs the Actions of its beginning again and again until it's over, such as a message every 1800 "
            "seconds while the freezer is too warm. Empty: once.",
        },
        {
            "id": "at_most_every",
            "type": "duration",
            "label": "At most every",
            "min": 0,
            "max": 31622400,
            "default": 0,
            "required": True,
            "section": ACTIONS,
            "help": "When it begins again sooner than this after it last ran them, neither list of Actions is run for "
            "that time. For a switch that gives several signals for one press, or a door that's opened all the time. "
            "With \"Again while it lasts\", they're run once this time is over, if it's still so then.",
        },
        {
            "id": "at_start",
            "type": "select",
            "label": "When it was so before Mycodo was started again",
            "choices": [
                {"value": ONCE, "label": "Its Actions aren't run again"},
                {"value": AGAIN, "label": "Those of its beginning are run again"},
            ],
            "default": ONCE,
            "required": True,
            "section": ACTIONS,
            "help": "What began or ended while Mycodo was off is seen to in any case.",
        },
        {
            "id": "wait_for_clock",
            "type": "boolean",
            "label": "Wait until the clock is right",
            "default": True,
            "advanced": True,
            "help": "For a condition about the time of day or the day of the week. A computer without a clock of its "
            "own doesn't know the time until it has it from the network, and until then it isn't known whether that's "
            "met.",
        },
    ],
    "commands": [
        PAUSE
        | {
            "help": "Keeps nothing off and has nothing on, and what its Actions switched ends too. None of them is "
            "run. It stays paused, also after a restart, until it's resumed.",
        },
        RESUME | {"help": "Looks anew, as when it's activated."},
    ],
}

# Seconds something can be unknown before the Actions, and what's on, go by that. At the start it's as long as the
# values count at most, and at least this: a sensor has to give its first one
UNKNOWN_FOR, AT_START = 30.0, 60.0
# Seconds Mycodo can have been off for "for at least" to go on counting
COUNTS_ON_WITHIN = 600.0
# The longest it goes without a look where the time of day counts: the clock can be set
LOOKS_AT_THE_CLOCK = 60.0
WHY_MOST = 300
KEPT = "rule"
# Another one after each start of Mycodo
THIS_START = f"{time.time():.3f}"
CLOCK = "the clock isn't right yet"


@dataclass
class Look:
    """What one condition is now."""

    so: bool | None
    # In words, with the value, and without: the second doesn't change as long as it's so
    said: str
    plain: str = ""
    # Seconds until it can be something else without anything that's told of
    within: float | None = None
    # The measurement's value
    value: float | None = None


@dataclass
class One:
    """A condition of the rule: what's chosen, and how it has been."""

    options: Any
    id: str
    course: Condition
    look: Look
    # For a measurement that's to be missing: whether it had a value, and since when it has had none
    had: bool = False
    gone: float | None = None


class Rule(Function):
    @classmethod
    def validate(cls, options: Any) -> None:
        looked_at = set()
        for number, one in enumerate(options.conditions, 1):
            if wrong := _whats_wrong(one):
                raise ModuleError(f"Condition {number}: {wrong}")
            if one.about == OUTPUT and one.output is not None:
                looked_at.add(one.output.channel)
        given = [one.output.channel for one in options.outputs if one.output is not None]
        if len(given) != len(set(given)):
            raise ModuleError("An output is in the list twice")
        if looked_at.intersection(given):
            raise ModuleError(
                "An output that a condition is about can't be one that the rule switches: it would go by itself"
            )

    def setup(self) -> None:
        if not self.options.conditions:
            # All of none would be met for good
            raise SetupError("Add a condition")
        saved = self.run_state.get(KEPT)
        kept: Mapping[str, Any] = saved if isinstance(saved, Mapping) else {}
        now = time.monotonic()
        self._began_at = now
        self._ones = []
        for number, one in enumerate(self.options.conditions):
            course = Condition(float(one.for_at_least))
            id_ = str(one.id or number)
            _as_before(course, kept, id_, one, now)
            self._ones.append(One(one, id_, course, Look(None, "")))
        # Whether it's so, for the Actions and for what's on, since when, and whether its Actions were run for it
        self._so, self._ran = bool(kept.get("so")), bool(kept.get("ran"))
        self._since = _time(kept.get("since"))
        # When the Actions of its beginning were run for one, and when they were run last. None: not since the
        # computer was started
        self._first, self._last = _before(kept.get("first"), now), _before(kept.get("last"), now)
        self._another_start = self._so and kept.get("start") != THIS_START
        # Whether that's known since it was started, and since when it isn't
        self._known = False
        self._unknown_since: float | None = None
        # What it did about the outputs: why each is kept off, and what it asked for
        self._kept_off: dict[str, str] = {}
        self._given: dict[str, float | None] = {}
        self._saved = dict(kept)

    def teardown(self) -> None:
        if hasattr(self, "_ones") and not self._paused:
            self._save(ends=True)

    @property
    def _paused(self) -> bool:
        return bool(self.run_state.get(PAUSED))

    def changed(self, change: Change) -> None:
        if not self._paused:
            self._look(change)

    def run(self) -> None:
        if self._paused:
            self._give_back()
            return
        unsettled = self._look()
        # First, so an output that can't be switched doesn't keep it from being known after a restart
        self._save()
        off = self._keep_off()
        if unsettled and not self._known:
            # What it asked for before it was started again stays for a moment
            self.waiting(unsettled)
        else:
            self._have_on()
        self.show(self._in_words(unsettled, off), state=self._state(unsettled), since=_iso(self._since))
        self.run_again(self._within())

    # Whether it's so

    def _look(self, change: Change | None = None) -> str:
        """See whether it's so now, and run the Actions when that began or ended. Returns what isn't known, while it
        stays as it was for that.

        :param change: something that was so at some moment since, and may be over already
        """
        now = time.monotonic()
        for one in self._ones:
            one.look = self._look_at(one, change)
            one.course.look(one.look.so, now, self._unknown_for(one))
        every = self.options.which == ALL
        so = conditions.together((one.course.answer is True if one.course.known else None for one in self._ones), every)
        if so is None:
            if self._unknown_since is None:
                self._unknown_since = now
            clock = any(one.look.said == CLOCK for one in self._ones)
            if clock or now - self._unknown_since < max(map(self._unknown_for, self._ones)):
                return self._unknown()
        else:
            self._unknown_since = None
        first, self._known = not self._known, True
        if so and not self._so:
            self._begins()
        elif not so and self._so:
            self._ends(missing=so is None)
        elif so and first and self._another_start and self.options.at_start == AGAIN:
            # Also one whose beginning was left out as it came too soon: now it has an end too
            self._ran = True
            self._first = self._last = now
            self._save()
            self._run(BEGINS, self._said(True))
        elif so and self.options.again_every and self._due_again() <= 0:
            self._once_more()
        return ""

    def _unknown_for(self, one: One) -> float:
        """Seconds a condition can be unknown until that counts."""
        if self._known:
            return UNKNOWN_FOR
        longest = one.options.max_age if one.options.about == MEASUREMENT else 0.0
        return max(float(longest or 0.0), AT_START)

    def _look_at(self, one: One, change: Change | None) -> Look:
        about = one.options.about
        if about == MEASUREMENT:
            return self._measured(one, change)
        if about == OUTPUT:
            return self._switched(one, change)
        if about == DEVICE:
            return self._doing(one, change)
        return self._by_the_clock(one)

    def _measured(self, one: One, change: Change | None) -> Look:
        o, name = one.options, self.name_of(one.options.measurement) or "The measurement"
        within: float | None = None
        if change is not None and change.of(o.measurement):
            value = float(change.value) if change.value is not None else None
        else:
            reading = self.reading(o.measurement, float(o.max_age))
            value = reading.value if reading is not None else None
            if reading is not None and reading.age < o.max_age:
                within = o.max_age - reading.age
        none = f"{name} has no value that still counts"
        if o.measured == MISSING:
            if value is not None:
                one.had, one.gone = True, None
                return Look(False, f"{name} has a value", within=within, value=value)
            waited = time.monotonic() - self._began_at
            if waited < o.max_age and not one.course.was:
                # Nothing could come yet
                return Look(None, f"{name} has no value yet", within=o.max_age - waited)
            one.gone = one.gone if one.gone is not None else time.monotonic()
            left = one.gone + UNKNOWN_FOR - time.monotonic()
            if one.had and not one.course.was and left > 0:
                # Its Input can have been started again
                return Look(None, f"{name} has no value right now", within=left)
            return Look(True, none, none)
        if value is None:
            return Look(None, none)
        if o.measured in (ON, OFF):
            on = value > 0
            said = f"{name} is {ON if on else OFF}"
            return Look(on == (o.measured == ON), said, said, within, value)
        limits = (o.limit,) if o.measured in (ABOVE, BELOW) else (o.low, o.high)
        so = conditions.beyond(o.measured, value, limits, o.back or 0.0, one.course.was)
        said = f"{name} is {self._context.with_unit(o.measurement, value)}"
        how = _how(o.measured, [self._context.with_unit(o.measurement, limit) for limit in limits])
        # True in both cases below, so why an output is kept off isn't told anew at each value
        verb = "is" if not o.back else "went" if o.measured in (ABOVE, BELOW) else "was"
        if so:
            still = conditions.beyond(o.measured, value, limits)
            back = self._context.with_unit(o.measurement, o.back or 0.0, difference=True)
            said += f", {how}" if still else f", not back by {back} yet"
        return Look(so, said, f"{name} {verb} {how}", within, value)

    def _switched(self, one: One, change: Change | None) -> Look:
        o, name = one.options, self.name_of(one.options.output) or "The output"
        state = change.value if change is not None and change.of(o.output) else self.outputs.state(o.output)
        if state is None or state == "unknown":
            return Look(None, f"it isn't known whether {name} is on")
        percent = {ON: 100.0, OFF: 0.0}.get(state) if isinstance(state, str) else float(state)
        if percent is None:
            return Look(None, f"it isn't known whether {name} is on")
        if o.switched in (ON, OFF):
            said = f"{name} is {ON if percent > 0 else OFF}"
            return Look((percent > 0) == (o.switched == ON), said, said)
        limits = (o.duty,) if o.switched in (ABOVE, BELOW) else (o.duty_low, o.duty_high)
        so, how = conditions.beyond(o.switched, percent, limits), _how(o.switched, [f"{one:g} %" for one in limits])
        return Look(so, f"{name} is at {percent:g} %" + (f", {how}" if so else ""), f"{name} is {how}")

    def _doing(self, one: One, change: Change | None) -> Look:
        o, name = one.options, self.name_of(one.options.device) or "The device"
        state = change.value if change is not None and change.of(o.device) else self.devices.state(o.device)
        if state == "starting" and o.doing == IN_ERROR:
            return Look(None, f"{name} is starting")
        if o.doing == IN_ERROR:
            said = f"{name} is in error" if state == "error" else f"{name} isn't in error"
            return Look(state == "error", said, said)
        active = state != "inactive"
        said = f"{name} is active" if active else f"{name} isn't active"
        return Look(active == (o.doing == ACTIVE), said, said)

    def _by_the_clock(self, one: One) -> Look:
        o = one.options
        if self.options.wait_for_clock and not self.clock_right:
            return Look(None, CLOCK)
        now = datetime.now(system_zone())
        midnight = now.date() + timedelta(days=1)
        if o.about == DAY:
            said = f"it's {DAYS[now.weekday()]}"
            return Look(now.weekday() in o.days, said, said, _until(midnight, time_of_day()))
        so = _within(now.time(), o.from_time, o.to_time)
        said = f"between {o.from_time:%H:%M} and {o.to_time:%H:%M}"
        ends = o.to_time if so else o.from_time
        within = _until(now.date() if ends > now.time() else midnight, ends)
        said = f"it's {said}" if so else f"it isn't {said}"
        return Look(so, said, said, within)

    # Its Actions

    def _begins(self) -> None:
        self._so, self._since = True, datetime.now(UTC)
        now = time.monotonic()
        ago = now - self._first if self._first is not None else None
        # Neither the other list: what didn't begin doesn't end
        self._ran = ago is None or ago >= self.options.at_most_every
        if self._ran:
            self._first = self._last = now
        else:
            self.log.debug("It begins again after %.1f s: its Actions aren't run for it", ago)
        self._save()
        if self._ran:
            self._run(BEGINS, self._said(True))

    def _ends(self, missing: bool) -> None:
        ran, self._so, self._since, self._ran = self._ran, False, None, False
        self._save()
        if ran:
            over = f"Over, as it isn't known any more: {self._unknown()}" if missing else f"Over: {self._said(False)}"
            self._run(ENDS, over)

    def _once_more(self) -> None:
        if not self._ran:
            # It began too soon after the last time, and it still is so: told of after all
            self._ran, self._first = True, time.monotonic()
        self._last = time.monotonic()
        self._save()
        # Beside the line, so one that still runs isn't followed by another
        self.run_actions(BEGINS, **self._values(f"Still so{_since_when(self._since)}: {self._said(True)}"))

    def _run(self, which: str, message: str) -> None:
        self.run_actions_in_order((which, self._values(message)))

    def _values(self, message: str) -> dict[str, Any]:
        values: dict[str, Any] = {"message": _sentence(message)}
        measured = next((one for one in self._ones if one.look.value is not None), None)
        if measured is not None:
            stored = self._context.stored_in(measured.options.measurement)
            values |= {"value": measured.look.value, "unit": ""}
            with contextlib.suppress(UnitError):
                # One of the user's own can have been deleted
                values["unit"] = self.units.unit(stored).symbol if stored else ""
        return values

    def _due_again(self) -> float:
        """Seconds until the Actions of its beginning are run again."""
        now = time.monotonic()
        if self._last is None:
            # The computer was started since
            self._last = now
        at = self._last + float(self.options.again_every)
        if not self._ran and self._first is not None:
            at = self._first + float(self.options.at_most_every)
        return at - now

    # The outputs

    def _keep_off(self) -> bool | None:
        """Keep off what's to be, and see to it first: nothing that takes time comes before it. Returns whether it's
        so, where "not known" isn't "no"."""
        so = conditions.together((one.course.answer for one in self._ones), self.options.which == ALL)
        failed: ModuleError | None = None
        for one in self.options.outputs:
            channel = one.output.channel
            if one.how != KEEP_OFF:
                continue
            if so is False:
                if self._kept_off.pop(channel, None) is not None:
                    self.outputs.free(one.output)
                continue
            why = _sentence(self._plain(True) if so else self._unknown())[:WHY_MOST]
            if self._kept_off.get(channel) != why:
                try:
                    self.outputs.keep_off(one.output, why, wait=False)
                except ModuleError as error:
                    # Such as one that was deleted. It doesn't keep the next one on
                    failed = error
                else:
                    self._kept_off[channel] = why
        if failed is not None:
            raise failed
        return so

    def _have_on(self) -> None:
        for one in self.options.outputs:
            # Said at once, and not only when it's met
            if one.how == DUTY and self.outputs.about(one.output).type == ON_OFF:
                name = self.name_of(one.output) or "The output"
                raise ModuleError(f'{name} can only be on or off. Select "On" for it instead of a duty cycle')
        for one in self.options.outputs:
            channel = one.output.channel
            if one.how == KEEP_OFF:
                continue
            if self._so:
                percent = float(one.percent) if one.how == DUTY else None
                if channel not in self._given or not self.outputs.about(one.output).asked:
                    if percent is None:
                        self.outputs.set(one.output, ON)
                    else:
                        self.outputs.set(one.output, amount=percent)
                    self._given[channel] = percent
            elif channel in self._given:
                del self._given[channel]
                self.outputs.release(one.output)

    def _give_back(self) -> None:
        """It's paused."""
        for one in self.options.outputs:
            if self._kept_off.pop(one.output.channel, None) is not None:
                self.outputs.free(one.output)
        self._given.clear()
        self.stand_down("Paused")
        self.show("Paused", state="paused")

    # In words

    def _said(self, so: bool) -> str:
        """The conditions that make it so, or not so, with what each is at."""
        return " and ".join(_words(one) for one in self._that_count(so))

    def _plain(self, so: bool) -> str:
        return " and ".join(one.look.plain or one.look.said for one in self._that_count(so))

    def _that_count(self, so: bool) -> list[One]:
        found = [one for one in self._ones if (one.course.answer is True) == so and one.course.known]
        return found or self._ones

    def _unknown(self) -> str:
        found = [one.look.said for one in self._ones if not one.course.known]
        return " and ".join(found or [_words(one) for one in self._yet_to_count()])

    def _yet_to_count(self) -> list[One]:
        return [one for one in self._ones if one.course.counts_at is not None]

    def _would_be_so_at(self) -> str | None:
        """When it's so if nothing changes until then, as it's read. None when something else is missing for it."""
        times = [one.course.counts_at for one in self._ones if one.course.counts_at is not None]
        every = self.options.which == ALL
        if not times or (every and any(one.look.so is not True for one in self._ones)):
            return None
        left = (max(times) if every else min(times)) - time.monotonic()
        now = datetime.now(system_zone())
        at = now + timedelta(seconds=left)
        return f"{at:%H:%M:%S}" if at.date() == now.date() else f"{at:%Y-%m-%d %H:%M}"

    def _state(self, unsettled: str) -> str:
        return "not_known" if unsettled else "so" if self._so else "not_so"

    def _in_words(self, unsettled: str, off: bool | None) -> str:
        if unsettled:
            said = _sentence(unsettled)
        elif self._so:
            said = f"Met{_since_when(self._since)}: {self._said(True)}"
        else:
            unknown = [one.look.said for one in self._ones if not one.course.known]
            said = f"Not met: {' and '.join(unknown) if unknown and off is None else self._said(False)}"
            if (at := self._would_be_so_at()) is not None:
                yet = " and ".join(one.look.said for one in self._yet_to_count())
                said = f"Not met yet: {yet}, which counts from {at}"
        done = [
            f"{self._name(one)} is kept off" for one in self.options.outputs if one.output.channel in self._kept_off
        ]
        for one in self.options.outputs:
            if one.output.channel in self._given:
                percent = self._given[one.output.channel]
                # Not what it's at: another can keep it off, or want more
                done.append(f"It wants {self._name(one)} {ON if percent is None else f'at {percent:g} %'}")
        return ". ".join([said, *done])

    def _name(self, one: Any) -> str:
        return self.name_of(one.output) or "An output"

    # When it looks again, and what it keeps

    def _within(self) -> float:
        """Seconds until something can be so, or over, that nobody tells of."""
        now = time.monotonic()
        times = [one.look.within for one in self._ones]
        times += [at - now for one in self._ones if (at := one.course.counts_at) is not None]
        if self._unknown_since is not None:
            times.append(self._unknown_since + max(map(self._unknown_for, self._ones)) - now)
        if self._so and self.options.again_every:
            times.append(self._due_again())
        if any(one.options.about in (TIME, DAY) for one in self._ones):
            times.append(LOOKS_AT_THE_CLOCK)
        # Just after it, not just before
        return min((max(one, 0.0) + 0.05 for one in times if one is not None), default=LOOKS_AT_THE_CLOCK)

    def _save(self, ends: bool = False) -> None:
        """
        :param ends: it's about to be stopped
        """
        now = time.monotonic()
        here = uptime.now()
        before = self._saved.get("conditions", {})
        courses = {}
        for one in self._ones:
            course, kept = one.course, before.get(one.id, {})
            courses[one.id] = {
                "of": _as_set(one.options),
                "was": course.was,
                "met": course.answer is True or (course.answer is None and bool(kept.get("met")) and course.was),
                "since": _to_keep(course.since, kept.get("since"), here, now),
            }
        wanted: dict[str, Any] = {
            "so": self._so,
            "ran": self._ran,
            "since": _iso(self._since),
            "first": _to_keep(self._first, self._saved.get("first"), here, now),
            "last": _to_keep(self._last, self._saved.get("last"), here, now),
            "start": THIS_START,
            "conditions": courses,
        }
        if ends:
            wanted["ended"] = here.plain()
        if wanted != self._saved:
            self._saved = wanted
            self.run_state[KEPT] = wanted

    # Its commands

    def pause(self) -> str:
        self.run_state[PAUSED] = True
        # It begins anew when it's resumed
        self.run_state.pop(KEPT, None)
        self.end_actions()
        self.run_again(0)
        return "Paused"

    def resume(self) -> str:
        if not self._paused:
            return "It wasn't paused"
        self.run_state.pop(PAUSED, None)
        self.setup()
        # It has a say again from now on, also when its first run fails
        self.waiting("It hasn't looked yet")
        self.run_again(0)
        return "It goes on"


def _words(one: One) -> str:
    return one.look.said + (", but not for long enough yet" if one.course.counts_at is not None else "")


def _whats_wrong(one: Any) -> str:
    """What's wrong with a condition, or nothing. What's left out is said by Mycodo."""
    if one.about == TIME and one.from_time is not None and one.from_time == one.to_time:
        return "From and To are the same time. For the whole day, leave it out"
    if one.about == MEASUREMENT and one.measured in (BETWEEN, OUTSIDE) and None not in (one.low, one.high):
        if one.low >= one.high:
            return "The first value has to be the lower one"
        if one.measured == OUTSIDE and 2 * (one.back or 0.0) > one.high - one.low:
            return (
                "It could never be back that far on both sides: make it less than half of the distance between the two"
            )
    between = one.about == OUTPUT and one.switched == BETWEEN and None not in (one.duty_low, one.duty_high)
    return "The first duty cycle has to be the lower one" if between and one.duty_low > one.duty_high else ""


def _as_set(one: Any) -> str:
    """What's chosen in a condition: another one begins anew. Not how long it has to be so."""
    names = ("about", "measurement", "measured", "limit", "low", "high", "output", "switched", "duty", "duty_low")
    more = ("duty_high", "device", "doing", "from_time", "to_time", "days")
    chosen = [getattr(one, name) for name in (*names, *more)]
    for index, value in enumerate(chosen):
        for kind in ("measurement", "channel", "device"):
            value = getattr(value, kind, value)
        chosen[index] = value
    return " ".join(str(value) for value in chosen)


def _as_before(course: Condition, kept: Mapping[str, Any], id_: str, one: Any, now: float) -> None:
    """Take up how a condition was when it was stopped, if it's the same one."""
    saved = kept.get("conditions")
    found = saved.get(id_) if isinstance(saved, Mapping) else None
    if not isinstance(found, Mapping) or found.get("of") != _as_set(one) or not found.get("was"):
        return
    course.was = True
    since, off = uptime.since(found.get("since")), uptime.since(kept.get("ended"))
    if since is not None and off is not None and off <= COUNTS_ON_WITHIN:
        course.since = now - since
    elif found.get("met"):
        # It was so for long enough before: that isn't to be waited for again
        course.since = now - course.for_at_least


def _before(saved: Any, now: float) -> float | None:
    """A moment that was kept, on the clock that only counts."""
    ago = uptime.since(saved)
    return now - ago if ago is not None else None


def _to_keep(moment: float | None, saved: Any, here: uptime.Moment, now: float) -> Any:
    """A moment as it's kept: as it was saved, when it's the same one worked out again."""
    if moment is None:
        return None
    found = uptime.Moment(here.boot, here.seconds - (now - moment)).plain()
    same = isinstance(saved, list | tuple) and len(saved) == 2 and saved[0] == found[0]
    return saved if same and abs(saved[1] - found[1]) < 1 else found


def _how(how: str, limits: list[str]) -> str:
    if how in (ABOVE, BELOW):
        return f"{how} {limits[0]}"
    return f"{'not ' if how == OUTSIDE else ''}between {limits[0]} and {limits[1]}"


def _within(now: time_of_day, first: time_of_day, last: time_of_day) -> bool:
    return first <= now < last if first <= last else now >= first or now < last


def _until(day: date, at: time_of_day) -> float:
    """Seconds until a time of day."""
    return max((moment(system_zone(), day, at) - datetime.now(UTC)).total_seconds(), 0.0)


def _sentence(text: str) -> str:
    return text[:1].upper() + text[1:]


def _time(saved: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(saved) if isinstance(saved, str) else None
    except ValueError:
        return None


def _iso(at: datetime | None) -> str | None:
    return at.isoformat(timespec="seconds") if at is not None else None


def _since_when(at: datetime | None) -> str:
    """ " since 14:32", with the date where it's another day's."""
    if at is None:
        return ""
    here = at.astimezone(system_zone())
    today = here.date() == datetime.now(system_zone()).date()
    return f" since {here:%H:%M}" if today else f" since {here:%Y-%m-%d %H:%M}"
