"""Runs a program: a grow, an incubation, a mash. Other Functions can read their own programs by it, so all of
them are at the same day of it.

Mycodo keeps where it is (``self.program()``), also over a restart. This shows that, records it, runs its
Actions as steps begin and end, and has the commands that change it.
"""

import time
from collections.abc import Iterable, Mapping
from datetime import date
from typing import Any

from mycodo.methods import ToDo
from mycodo.methods.words import beyond, says, switched, time_left
from mycodo.module import Function, FunctionModule, Is, MethodAnswer, ModuleError, Option, Passed
from mycodo.module.program import COUNTS_FOR, GOES_ON_WITHIN, KEEP_RUNS, Look, Missed

# For the commands that leave a step or change something in it: which one was meant
ONLY_IN: list[Option] = [
    {
        "id": "step",
        "type": "integer",
        "label": "Only in step",
        "min": 1,
        "advanced": True,
        "help": "Its number. In any other step nothing is done, so a button that's pressed twice doesn't skip one.",
    },
    {
        "id": "round",
        "type": "integer",
        "label": "Only in round",
        "min": 1,
        "advanced": True,
        "help": "For a program that repeats.",
    },
]

MODULE: FunctionModule = {
    "kind": "function",
    "id": "run_program",
    "name": "Run a Program",
    "manufacturer": "Mycodo",
    "description": "Starts a program and takes it through its steps: the phases of a grow, an incubation, a mash. "
    "It counts the days, and runs Actions as each step begins and ends.",
    "guide": [
        "A program is a list of steps that you make under Methods, such as 14 days at 24 °C and then 60 days at "
        "26 °C. It only says what should happen. This Function runs it: it starts it, knows which step and day it's "
        "at, and goes on to the next step when it's time.",
        "By itself this switches nothing. What the program does is up to you: add Actions that run when a step "
        "begins or ends, to switch the lights or write in the log.",
        "Other Functions can go by it, so all of them are at the same day of the grow: have a PID, a "
        'Bang-Bang Control or a Follow Function go by "A program", and choose this Function there under "Run by". '
        "Freeze it, or put it on another day, and they follow.",
        "A step can wait for a measurement: 60 minutes at 66 °C, counted from when it's 66 °C, however long the "
        'heating takes. You set that in the step, under "Its time counts". This Function then needs to know what '
        "measures it: choose it under Measurement. A program can have more values than one, and wait for any of them, "
        "such as a switch that says that a tank is full: those are measured by what you add under Measurements for "
        "more values.",
        "What you have to do yourself, such as adding the grain, can be part of a step too. It's shown here and on a "
        'dashboard when it comes, "Done" ticks it off, and Actions under "When there\'s something to do" can send you '
        "a message. A sensor can tick it off as well, if the step says so.",
        '"Stop" is for when something is wrong: all that goes by this is off at once, and so is what its Actions '
        'switched. It keeps its place, and "Resume" goes on from there. "Freeze" only stops the time: a temperature is '
        "held meanwhile.",
        "To set it up: make a program under Methods, pick it on this Function's page under Program, and save. Add the "
        "Actions you want and activate each of them. Activate this Function last: it begins at once, or on the date "
        "you set, and an Action for the first step's beginning that's added later has missed it.",
    ],
    # It runs at every change besides
    "period": 60,
    "on_change": True,
    "period_help": "How often it records the day, the step and the value. A step begins on time whatever this is, and "
    "it looks at each new value of its measurement at once.",
    "clock": "wait_for_clock",
    "actions": [
        {"id": "begins", "label": "When a step begins"},
        {
            "id": "reached",
            "label": "When it's reached",
            "help": "For a step whose time counts while the measurement is there: when it is, for the first time in "
            "this step. A step whose value goes in a line has none to be reached.",
        },
        {
            "id": "late",
            "label": "When a step isn't reached in time",
            "help": 'After the time that\'s set in the step under "Should be reached within", and it goes on waiting. '
            "Also when a step that went on to the next after its longest time wasn't through. Once each time the step "
            "begins.",
        },
        {
            "id": "soon",
            "label": "Some time before there's something to do",
            "help": 'For each thing to do in a program that has a time under "Tell me before". It looks ahead through '
            "the steps whose length is known, and not past one that waits for something. {message} says what comes, "
            "in which step and in how long, and {task} only what.",
        },
        {
            "id": "to_do",
            "label": "When there's something to do",
            "help": "Once for each thing to do in a step, when it comes, also when the step is over by then, and again "
            "until it's done if it has a time under \"Again until it's done\". Not for one that's done already. "
            "{message} says what and in which step, and {task} only what.",
        },
        {
            "id": "all_done",
            "label": "When nothing is left to do",
            "undoes": "to_do",
            "help": "Once all that there was to do is done, or the program is finished. For a lamp or a buzzer that's "
            "on until somebody has been there.",
        },
        {
            "id": "ends",
            "label": "When a step ends",
            "undoes": "begins",
            "help": 'By itself or with "Next step". Not when the run is put on another step or day, moved or started '
            "over, or when the step it's in is taken out of the program: what that step switched on stays on then, "
            "unless the Actions of the step it goes on with see to it.",
        },
        {"id": "finished", "label": "When it's finished"},
        {
            "id": "stands",
            "label": "When it stops and waits for you",
            "help": "After Mycodo was off, since a step lasted the longest it can, or since somebody pressed "
            '"Stop". It gives nothing then, so what goes by it is off, until you press "Resume". What its other '
            "Actions switched is off too. {message} says why.",
        },
        {
            "id": "goes_on",
            "label": "When it goes on after that",
            "help": 'In the step it stood in, once somebody pressed "Resume". The Actions for the step\'s beginning '
            "don't run again, so switch on here what they had switched on.",
        },
    ],
    "measurements": [
        {
            "channel": 0,
            "kind": "unitless",
            "unit": "none",
            "name": "Day",
            "help": "The day of the whole program, from 1. Not recorded for one of minutes and hours, such as a mash.",
        },
        {
            "channel": 1,
            "kind": "unitless",
            "unit": "none",
            "name": "Step",
            "help": "The number of the step it's in, from 1.",
        },
        {
            "channel": 2,
            "kind": "unitless",
            "unit": "none",
            "name": "Day of the step",
            "help": "The day of the step it's in, from 1. Not recorded for a step of less than a day.",
        },
        {
            "channel": 3,
            "kind": "setpoint",
            "unit": "none",
            "name": "Value",
            "values_of": "program",
            "help": "What the program says now, such as the temperature of this step.",
        },
        {
            "channel": 4,
            "kind": "unitless",
            "unit": "none",
            "name": "Its time counts",
            "help": "1 while the time of the step goes on, and 0 while it waits. Only recorded in a step that waits "
            "for the measurement.",
        },
    ],
    "options": [
        {
            "id": "program",
            "type": "method",
            "label": "Program",
            "kinds": ["program"],
            "required": True,
            "live": True,
            "day_begins": "day_begins",
            "starts_on": "starts_on",
            "keeps_place": True,
            "measured_by": "measurement",
            "others_by": "others",
            "goes_on_within": "goes_on_within",
            "help": "The one to run. You make programs under Methods. If you pick another while it runs, that one goes "
            'on in the step of the same number, at the same day of that step. "Start over" begins it from its start.',
        },
        {
            "id": "measurement",
            "type": "measurement",
            "label": "Measurement",
            "live": True,
            "help": "What the steps of the program wait for, such as the temperature of the kettle. Only needed for a "
            "program with a step whose time counts while the measurement is there. Choose the one that the PID holds "
            "too, if one goes by this.",
        },
        {
            "id": "others",
            "type": "group_list",
            "label": "Measurements for more values",
            "item_label": "Measurement",
            "live": True,
            "options": [
                {
                    "id": "value",
                    "type": "text",
                    "value_of": "program",
                    "label": "Value of the program",
                    "required": True,
                },
                {"id": "measurement", "type": "measurement", "label": "Measurement", "required": True},
            ],
            "help": "For a program with a step that waits for another value than its own, such as the hot water beside "
            "the mash, or a switch. One that only another program has can stay, for when you pick that again.",
        },
        {
            "id": "in_step",
            "type": "group_list",
            "label": "Programs in step with it",
            "item_label": "Program",
            "live": True,
            "advanced": True,
            "options": [
                {
                    "id": "program",
                    "type": "method",
                    "kinds": ["program"],
                    "in_step": True,
                    "label": "Program",
                    "required": True,
                },
            ],
            "help": "More programs that are always at the same step and day as this one, such as the humidity "
            "of a grow beside its temperature. What goes by this then asks which of them. They should have the same "
            "steps, each with values of its own, and are frozen and moved along with it.",
        },
        {
            "id": "max_age",
            "type": "duration",
            "label": "A measurement counts for",
            "min": 1,
            "default": COUNTS_FOR,
            "live": True,
            "help": "When the newest value is older than this, the step waits. Set it to more than twice the time "
            "between two values of the sensor.",
        },
        {
            "id": "starts_on",
            "type": "date",
            "label": "Starts on",
            "live": True,
            "help": "The date of day 1. A date that's past is fine: it goes on at the day it would be at by now. "
            "Without a date it starts when it's activated. Once it has begun, changing this does nothing: use "
            '"Start over" with a date.',
        },
        {
            "id": "day_begins",
            "type": "time_of_day",
            "label": "A new day begins at",
            "live": True,
            "help": "The time of day at which day 1 becomes day 2, for steps that are counted in days. Without a time, "
            "a day begins at the time of day it was "
            "started, or at midnight if it started on a date.",
        },
        {
            "id": "after_time_off",
            "type": "select",
            "label": "If several steps passed while Mycodo was off, run the Actions of",
            "live": True,
            "help": "After a power cut it goes on at the day and step it would be at by now. This says which "
            "of the Actions it missed on the way still run. If only one step ended meanwhile, the Actions for its end "
            "and for the next one's beginning run in any case. It counts too when it starts on a date that's past.",
            "choices": [
                {"value": "current", "label": "Only the step it's in now, late"},
                {"value": "every", "label": "Every step that passed, in order"},
                {"value": "none", "label": "None of them"},
            ],
            "default": "current",
        },
        {
            "id": "goes_on_within",
            "type": "duration",
            "label": "Goes on by itself if Mycodo was off for less than",
            "min": 0,
            "default": GOES_ON_WITHIN,
            "live": True,
            "help": "For a program with a step that waits for the measurement. After a short power cut a mash goes on "
            "with the time it had left. After a longer one it waits, and what goes by it is off, until you press "
            '"Resume": nobody may be there any more. 0 to always wait. In a step with "Somebody should be there" it '
            "always waits.",
        },
        {
            "id": "wait_for_clock",
            "type": "boolean",
            "label": "Wait until the clock is right",
            "live": True,
            "default": True,
            "help": "A computer without a clock of its own doesn't know the time until it has it from the network. "
            "What goes by this waits with it.",
        },
        {
            "id": KEEP_RUNS,
            "type": "integer",
            "label": "Runs kept in the log",
            "min": 0,
            "max": 1000,
            "default": 50,
            "live": True,
            "help": 'What happened in each run, step by step, is on this page under "Runs". With more than this the '
            "oldest goes. 0 to log none.",
        },
    ],
    "commands": [
        {
            "id": "freeze",
            "label": "Freeze",
            "help": "Stops its time. It stays at this step and day until it's resumed, and what goes by it goes on: a "
            "temperature is held. To switch it all off, use Stop. To take over a single heater, use "
            "Hold, Set by hand or Pause of the PID that drives it.",
        },
        {
            "id": "stop",
            "label": "Stop",
            "help": "Everything that goes by it is off at once, and so is what its Actions switched. It stays where it "
            "is until it's resumed.",
        },
        {
            "id": "resume",
            "label": "Resume",
            "help": "Lets it go on from where it stopped: after a freeze, after Stop, after Mycodo was off, or after a "
            "step lasted the longest it can. A value that goes in a line goes on from what's measured by then, if the "
            "step waits for the measurement.",
            "confirm": "What goes by it can come on again. Go on?",
        },
        {
            "id": "more_time",
            "label": "More time",
            "help": "Gives the step it's in more time, this time only: the program stays as it is.",
            "fields": [
                {
                    "id": "minutes",
                    "type": "number",
                    "label": "Minutes",
                    "default": 5,
                    "required": True,
                    "help": "Less time with a minus: -5.",
                }
            ],
        },
        {
            "id": "set_value",
            "label": "Set a value",
            "help": "Has one of the program's values be something else in this step, this time only. The program stays "
            "as it is, and the next step has its own values.",
            "advanced": True,
            "fields": [
                {
                    "id": "value",
                    "type": "text",
                    "label": "Value of the program",
                    "help": "Its name, for one under the program's More values. Without it, the program's own.",
                },
                {
                    "id": "how",
                    "type": "select",
                    "label": "What it's to be",
                    "choices": [
                        {"value": "number", "label": "A number"},
                        {"value": "on", "label": "On"},
                        {"value": "off", "label": "Off"},
                        {"value": "nothing", "label": "Nothing, so what goes by it is off"},
                        {"value": "program", "label": "What the program says"},
                    ],
                    "default": "number",
                    "required": True,
                },
                {
                    "id": "number",
                    "type": "number",
                    "label": "Number",
                    "show_if": {"option": "how", "equals": "number"},
                    "help": "In the unit that Mycodo stores it in, such as °C for a temperature.",
                },
                {
                    "id": "seconds",
                    "type": "duration",
                    "label": "For",
                    "min": 0,
                    "help": "Without a time, until the step is over.",
                },
                *ONLY_IN,
            ],
        },
        {
            "id": "done",
            "label": "Done",
            "help": "What was to do in the step is done. A step that waits for it goes on.",
            "fields": [
                {
                    "id": "task",
                    "type": "text",
                    "label": "What's done",
                    "help": "As it's written in the step. Without it, what has waited longest.",
                },
                {
                    "id": "round",
                    "type": "integer",
                    "label": "In round",
                    "min": 1,
                    "advanced": True,
                    "help": "For a program that repeats, where the same is to do in each round. Without it, what's "
                    "due now, or else what was missed.",
                },
            ],
        },
        {
            "id": "next_step",
            "label": "Next step",
            "help": "Ends the step it's in, also when its time isn't over, and begins the next one. A step that waits "
            "for you waits for this.",
            "confirm": "End this step now?",
            "fields": ONLY_IN,
        },
        {
            "id": "previous_step",
            "label": "Previous step",
            "help": "Goes back to the beginning of the step before this one. In the first step it begins that again.",
            "confirm": "Go back a step?",
            "fields": ONLY_IN,
        },
        {
            "id": "at_day",
            "label": "Put it on that day",
            "help": "Goes to a day of the program, forward or back: 15 is the first day after two weeks.",
            "fields": [{"id": "day", "type": "integer", "label": "Day of the program", "min": 1, "required": True}],
        },
        {
            "id": "move",
            "label": "Move it",
            "help": "Goes forward or back by so much, for one that was started late or is ahead.",
            "fields": [
                {
                    "id": "by",
                    "type": "number",
                    "label": "Move it by",
                    "required": True,
                    "help": "Further along, or back with a minus: -2.",
                },
                {
                    "id": "unit",
                    "type": "select",
                    "label": "Unit",
                    "choices": [
                        {"value": "days", "label": "Days"},
                        {"value": "hours", "label": "Hours"},
                        {"value": "minutes", "label": "Minutes"},
                    ],
                    "default": "days",
                    "required": True,
                },
            ],
        },
        {
            "id": "start_over",
            "label": "Start over",
            "help": "Begins the program again from its first step: on this date, or now without one.",
            "confirm": "Begin again from the first step?",
            "fields": [
                {
                    "id": "on",
                    "type": "date",
                    "label": "Begin on",
                    "help": "Without a date it begins now.",
                }
            ],
        },
        {
            "id": "begin",
            "label": "Begin a program",
            "help": "Picks another program and begins it now, at its first step. The one that runs ends, with what its "
            "Actions switched. What goes by this run with the same program gets the new one too.",
            "confirm": "End the one that runs, and begin this one?",
            "fields": [{"id": "program", "type": "method", "kinds": ["program"], "label": "Program", "required": True}],
        },
    ],
}

DAY, STEP, STEP_DAY, VALUE, COUNTING = range(5)
SECONDS = {"hours": 3600.0, "minutes": 60.0}
# What it had seen to last, kept in run_state: the step and round whose beginning it was, or that it was over
AT, OVER = "at", "over"
# And whether it had run the Actions for these: a step that's reached and one that's late, by step and round, and that
# it stands since Mycodo was off
REACHED, LATE, STANDS = "reached", "late", "stands"
# What it has told of that's to do: the step and round, and the IDs
TOLD = "told"
# What it has told of before its time: the same for each. And of what's still to do, when it told of that last and how
# often, by the task and its round
SOON, ASKED = "soon", "asked"
# What it told of can be further away again, which is seen to once its time goes on
AWAY = "away"
# How often it tells of something again at most, as nobody is there then, and how many of those that it told of before
# their time it knows
AGAIN_MOST, SOON_MOST = 30, 50
NOTHING_LEFT = "Nothing is left to do"
# Seconds it waits with those when it isn't known yet how long Mycodo was off: once the clock is right, it can go on
# by itself
CLOCK_COMES_WITHIN = 300.0


class RunProgram(Function):
    # Since when it stands without knowing for how long Mycodo was off
    _unknown_since: float | None = None
    # Since when it waits for its first measurement. None: it doesn't yet, or it had one
    _first_since: float | None = None
    _had_one = False
    # In how many seconds it wants to be run again, the soonest
    _again: float | None = None

    def run(self) -> None:
        look = self._look()
        gives_nothing = look.answer.what is Is.NO_VALUE
        if gives_nothing and look.answer.stands is None:
            raise ModuleError(look.answer.why)
        self._follow(look)
        if look.measured and look.answer.stands is not None and look.answer.stands.near:
            # A sensor that says nothing any more doesn't have this run
            self._run_again(self.options.max_age)
        # It's known where it is, though not what it gives: a step that follows a schedule without points
        self.problem(look.answer.why if gives_nothing else self._unmeasured(look))

    def _look(self) -> Look:
        others = {one.value: one.measurement for one in self.options.others or () if one.value}
        return self.program(self.options.program).look(self.options.measurement, self.options.max_age, others)

    def _unmeasured(self, look: Look) -> str:
        """What's wrong when a step waits for a measurement that doesn't come, or nothing."""
        self._had_one = self._had_one or look.measured
        stands = look.answer.stands
        if stands is None or not stands.near or stands.frozen or stands.waiting or stands.cut or look.measured:
            return ""
        if self._measured_by(stands.by) is None:
            if any(one.ends for one in stands.to_do):
                # Somebody says when it's there
                return ""
            if stands.by:
                return f'The step waits for "{stands.by_name}", and no measurement is chosen for that'
            return "The step waits for a measurement, and none is chosen"
        if not self._had_one:
            # As it starts, its sensor may not have measured yet
            now = time.monotonic()
            self._first_since = self._first_since if self._first_since is not None else now
            left = self._first_since + self.options.max_age - now
            if left > 0:
                self._run_again(left)
                return ""
        return "The step waits: its measurement has no value that's new enough"

    # Its commands

    def freeze(self) -> str:
        return self._changed(lambda run: run.freeze())

    def stop(self) -> str:
        # What its Actions are at, now and not once a list has had its turn
        self.end_actions()
        look = self._look()
        self._follow(look)
        if look.answer.stands is not None and look.answer.stands.finished:
            # Also those that ran because it's finished
            self.end_actions()
            return "It's finished already, and what its Actions were at was ended"
        return self._changed(lambda run: run.stop())

    def resume(self) -> str:
        return self._changed(lambda run: run.resume())

    def set_value(
        self,
        value: str = "",
        how: str = "number",
        number: Any = None,
        seconds: Any = None,
        step: int | None = None,
        round: int | None = None,
    ) -> str:
        named = (value or "").strip()
        if how == "program":
            return self._changed(lambda run: run.as_it_says(named, step, round))
        if how == "number" and number is None:
            raise ModuleError("Say which number it's to be")
        to = {"on": True, "off": False, "nothing": None}.get(how, number)
        return self._changed(lambda run: run.set_value(named, to, seconds or None, step, round))

    def begin(self, program: Any) -> str:
        look = self._look()
        stands = look.answer.stands
        # What goes by it gets the other program a moment later: until then it gives nothing
        leaves = stands is not None and not stands.finished
        stops = stands is not None and leaves and not (stands.frozen or stands.cut)
        if leaves:
            self.program(self.options.program).leave()
        try:
            self.save_options(program=program)
        except ModuleError:
            if leaves:
                self.program(self.options.program).stay(goes_on=stops)
            # It goes on as if nothing was: with what a step that ended just now has to run
            self._follow(look)
            raise
        self.end_actions()
        self.program(self.options.program).start_over()
        look = self._look()
        self._follow(look, again=True, elsewhere=True)
        return says(look.answer, self._goal(look))

    def more_time(self, minutes: float) -> str:
        return self._changed(lambda run: run.more_time(minutes * 60), later=True)

    def done(self, task: str = "", round: int | None = None) -> str:
        look = self._look()
        stands, wanted = look.answer.stands, (task or "").strip()
        here = [(one, stands.round) for one in stands.to_do if round in (None, stands.round)] if stands else []
        # Those that have come are first, and then those that were missed
        every = [(one.task, one.text, now) for one, now in here if one.due and not one.done]
        every += [(one.task, one.text, one.round) for one in look.missed if round in (None, one.round)]
        if not wanted:
            if not every:
                raise ModuleError("There's nothing to do now")
            found = every[0]
        else:
            every += [(one.task, one.text, now) for one, now in here if not one.due and not one.done]
            same = [one for one in every if wanted == one[0] or wanted.casefold() == one[1].casefold()]
            if not same:
                for one, _ in here:
                    if one.done and wanted.casefold() in (one.task.casefold(), one.text.casefold()):
                        raise ModuleError(f'"{one.text}" is done already')
                # With a round it's a button that was pressed, for something that was ticked off since
                raise ModuleError(f'There\'s no "{wanted}" to do now' if round is None else "That's done already")
            found = same[0]
        return f'"{found[1]}" is done. {self._changed(lambda run: run.done(found[0], found[2]))}'

    def next_step(self, step: int | None = None, round: int | None = None) -> str:
        return self._changed(lambda run: run.next_step(step, round))

    def previous_step(self, step: int | None = None, round: int | None = None) -> str:
        return self._changed(lambda run: run.previous_step(step, round), again=True, elsewhere=True)

    def at_day(self, day: int) -> str:
        return self._changed(lambda run: run.at_day(day), elsewhere=True)

    def move(self, by: float, unit: str) -> str:
        if unit == "days":
            if by != int(by):
                raise ModuleError("Days are whole ones: 1, 2 or -1. A part of a day is moved by hours")
            return self._changed(lambda run: run.moved(days=int(by)), elsewhere=True)
        return self._changed(lambda run: run.moved(seconds=by * SECONDS[unit]), elsewhere=True)

    def start_over(self, on: date | None = None) -> str:
        return self._changed(lambda run: run.start_over(on), again=True, elsewhere=True)

    def _changed(self, change: Any, again: bool = False, elsewhere: bool = False, later: bool = False) -> str:
        """Change it, see to what follows from that at once, and say where it is now.

        :param again: the step it's in begins again, also when that's the one it was in
        :param elsewhere: it's put elsewhere, which doesn't end the step it was in. One that's resumed can be
            over at once, in the middle of its step: that one ends.
        :param later: what's to do can come later than it would have
        """
        run = self.program(self.options.program)
        # What passed before that is seen to first
        self._follow(self._look())
        change(run)
        said, look = run.said, self._look()
        if later or elsewhere:
            self._comes_again(look)
        self._follow(look, again, elsewhere)
        return ". ".join(part for part in (says(look.answer, self._goal(look)), said) if part)

    def _comes_again(self, look: Look) -> None:
        """What it told of can be further away now than it was: it's told of once more when it comes."""
        stands = look.answer.stands
        if stands is None or stands.finished:
            return
        if self.run_state.get(SOON):
            self._seen_to(AWAY, True)
        was, here = self.run_state.get(TOLD), [stands.step, stands.round]
        if isinstance(was, list) and was[0] == here:
            there = {one.task for one in stands.to_do if one.due or one.done}
            self._seen_to(TOLD, [here, [one for one in was[1] if one in there]])

    def _measured_by(self, value: str) -> Any:
        """The measurement for one of the program's values, by its ID."""
        if not value:
            return self.options.measurement
        return next((one.measurement for one in self.options.others or () if one.value == value), None)

    def _goal(self, look: Look) -> str:
        """The value the step waits for, with its unit. Nothing for one that's on or off."""
        stands = look.answer.stands
        if stands is None or look.goal is None:
            return ""
        return str(self.with_unit(self._measured_by(stands.by), look.goal))

    # What it does as it goes

    def _run_again(self, seconds: float) -> None:
        self._again = seconds if self._again is None else min(seconds, self._again)
        self.run_again(self._again)

    def _follow(self, look: Look, again: bool = False, elsewhere: bool = False) -> None:
        self._again = None
        stood = self.run_state.get(STANDS)
        lists = self._lists(look, again, elsewhere)
        if self.run_state.get(STANDS) and not stood:
            self.end_actions()
        self.show(says(look.answer, self._goal(look)))
        self._record(look.answer)
        if lists:
            self.run_actions_in_order(*lists)

    def _lists(self, look: Look, again: bool, elsewhere: bool) -> list[tuple[str, Mapping[str, Any]]]:
        """The lists of Actions that are due, in order, and note that they were seen to: each is run once, also
        when Mycodo stops before they're done."""
        answer, stands, was = look.answer, look.answer.stands, self.run_state.get(AT)
        if stands is None:
            if answer.what is not Is.NOT_STARTED:
                return []
            # It begins again on a date
            asked = self.run_state.get(ASKED)
            for each in (AT, SOON, ASKED):
                self._seen_to(each, None)
            nothing = {"step": 0, "step_name": "", "round": 0, "run_day": 0, "message": NOTHING_LEFT}
            return [("all_done", nothing)] if asked else []
        if isinstance(was, list) and was[0] in look.carried:
            # Another program was picked, and goes on in the step of its number: that one has begun
            was = self.run_state[AT] = [look.carried[was[0]], was[1]]
        passed = look.passed if elsewhere or was == OVER else self._with_the_last(look)
        now: Any = OVER if stands.finished else [stands.step, stands.round]
        # One that never began here is late too: it was activated after the date it starts on
        late, wanted = len(passed) > (0 if was is None else 1), self.options.after_time_off
        lists: list[tuple[str, Mapping[str, Any]]] = []
        if not late or wanted == "every":
            for one in passed:
                if was != [one.step, one.round + 1]:
                    lists.append(("begins", self._values(answer, "begins", one)))
                    self._seen_to(REACHED, None)
                    self._seen_to(TOLD, None)
                if one.reached and self._seen_to(REACHED, [one.step, one.round + 1]):
                    lists.append(("reached", self._values(answer, "reached", one)))
                # What came as it ended, or while Mycodo was off
                lists += self._tell_of(answer, one.undone, one)
                if one.overdue and self._seen_to(LATE, [one.step, one.round + 1]):
                    lists.append(("late", self._values(answer, "late", one)))
                lists.append(("ends", self._values(answer, "ends", one)))
                was = None
        if stands.cut and now != was:
            # It came to this step while Mycodo was off, or stands before it began: it begins once it goes on. An Action
            # would switch something on with nobody there.
            return [*lists, *self._of_the_measurement(look)]
        if now != was or again:
            if not late or wanted != "none":
                about = "finished" if stands.finished else "begins"
                lists.append((about, self._values(answer, about)))
            self.run_state[AT] = now
            for each in (REACHED, LATE, TOLD):
                self._seen_to(each, None)
            if again:
                self._seen_to(SOON, None)
        elif self.run_state.get(STANDS) and not stands.cut:
            lists.append(("goes_on", self._values(answer, "goes_on")))
        due = [(one.task, one.text) for one in stands.to_do if one.due and not one.done]
        lists += [*self._of_the_measurement(look), *self._tell_of(answer, due)]
        return [*lists, *self._tell_before(answer), *self._tell_again(look)]

    def _tell_of(
        self, answer: MethodAnswer, due: Iterable[tuple[str, str]], passed: Passed | None = None
    ) -> list[tuple[str, Mapping[str, Any]]]:
        """The list for each thing to do that has come, once each time its step begins.

        :param due: the ID and the text of each
        :param passed: the step it was in, when that's over
        """
        stands, was = answer.stands, self.run_state.get(TOLD)
        assert stands is not None
        here = [stands.step, stands.round] if passed is None else [passed.step, passed.round + 1]
        told = was[1] if isinstance(was, list) and was[0] == here else []
        new = [(task, text) for task, text in due if task not in told]
        if new:
            self.run_state[TOLD] = [here, [*told, *(task for task, _ in new)]]
        values = self._values(answer, "to_do", passed)
        step = f"step {values['step']}" + (f", {values['step_name']}" if values["step_name"] else "")
        values["needed"] = "now"
        return [("to_do", values | {"task": text, "message": f"To do in {step}: {text}"}) for _, text in new]

    def _tell_before(self, answer: MethodAnswer) -> list[tuple[str, Mapping[str, Any]]]:
        """The list for each thing to do that comes soon, once for each time it comes."""
        stands = answer.stands
        assert stands is not None
        if stands.soon_in is not None:
            self._run_again(stands.soon_in)
        # One that stood meanwhile isn't told of twice. One that's further away since is
        told = [str(one) for one in self.run_state.get(SOON) or ()]
        if stands.counting and self._seen_to(AWAY, None):
            comes = {f"{one.task}:{one.round}" for one in stands.soon}
            told = [one for one in told if one in comes]
            self._seen_to(SOON, told or None)
        new = {f"{one.task}:{one.round}": one for one in stands.soon if f"{one.task}:{one.round}" not in told}
        if new:
            self.run_state[SOON] = [*told, *new][-SOON_MOST:]
        lists: list[tuple[str, Mapping[str, Any]]] = []
        for one in new.values():
            step = f"step {one.number}" + (f", {one.name}" if one.name else "")
            message = f"In {time_left(one.left)}, in {step}: {one.text}"
            values = {"step": one.number, "step_name": one.name, "round": one.round, "run_day": stands.run_day}
            lists.append(("soon", values | {"task": one.text, "message": message, "needed": "soon"}))
        return lists

    def _tell_again(self, look: Look) -> list[tuple[str, Mapping[str, Any]]]:
        """The list for each thing that's still to do and is told of again until it's done, also when its step is over,
        and the one for when nothing is left to do."""
        stands, now = look.answer.stands, time.time()
        assert stands is not None
        if stands.cut:
            # Somebody has to be there for more than that
            return []
        still: dict[str, ToDo | Missed] = {}
        if not stands.finished:
            still |= {f"{one.task}:{one.round}": one for one in look.missed}
            still |= {f"{one.task}:{stands.round}": one for one in stands.to_do if one.due and not one.done}
        before = self.run_state.get(ASKED)
        asked = before if isinstance(before, dict) else {}
        found: dict[str, list[float]] = {}
        lists: list[tuple[str, Mapping[str, Any]]] = []
        for key, one in still.items():
            last, often = asked.get(key) or (now, 0)
            if one.again > 0 and often < AGAIN_MOST:
                # One from later than now is from before the clock was set
                last = min(last, now)
                if now - last >= one.again:
                    last, often = now, often + 1
                    lists.append(("to_do", self._still_to_do(look.answer, one)))
                self._run_again(last + one.again - now)
            found[key] = [last, often]
        if found != asked:
            self._seen_to(ASKED, found or None)
        if asked and not found:
            values = self._values(look.answer, "all_done") | {"message": NOTHING_LEFT}
            lists.append(("all_done", values))
        return lists

    def _still_to_do(self, answer: MethodAnswer, one: ToDo | Missed) -> dict[str, Any]:
        stands = answer.stands
        assert stands is not None
        number, name = (one.number, one.name) if isinstance(one, Missed) else (stands.number, stands.name)
        step = f"step {number}" + (f", {name}" if name else "")
        said = {"step": number, "step_name": name, "task": one.text, "message": f"Still to do in {step}: {one.text}"}
        return self._values(answer, "to_do") | said | {"needed": "still"}

    def _of_the_measurement(self, look: Look) -> list[tuple[str, Mapping[str, Any]]]:
        """The lists that are due in the step it's in, for one that waits for a measurement: each once."""
        answer, stands = look.answer, look.answer.stands
        assert stands is not None
        here = [stands.step, stands.round]
        lists: list[tuple[str, Mapping[str, Any]]] = []
        if stands.reached and not stands.finished and self._seen_to(REACHED, here):
            lists.append(("reached", self._values(answer, "reached", goal=self._goal(look))))
        if stands.late and not stands.finished and self._seen_to(LATE, here):
            lists.append(("late", self._values(answer, "late", goal=self._goal(look))))
        if not stands.cut:
            self._unknown_since = None
            self._seen_to(STANDS, None)
            return lists
        # Since Mycodo was off, and it isn't known for how long
        unknown = stands.off is None and not (stands.too_long or stands.stopped)
        if unknown and self._unknown_since is None:
            self._unknown_since = time.monotonic()
        waits = unknown and time.monotonic() - (self._unknown_since or 0.0) < CLOCK_COMES_WITHIN
        if not waits and self._seen_to(STANDS, True):
            lists.append(("stands", self._values(answer, "stands")))
        return lists

    def _seen_to(self, what: str, now: Any) -> bool:
        """Note that the Actions for something run now, or with None that they're to run again. Returns whether
        they hadn't."""
        if self.run_state.get(what) == now:
            return False
        if now is None:
            del self.run_state[what]
        else:
            self.run_state[what] = now
        return True

    @staticmethod
    def _with_the_last(look: Look) -> tuple[Passed, ...]:
        """The steps it passed, with the one it was in when its time was up: a program that runs for so long or
        until a date is over in the middle of a step, which ends then too."""
        last = look.over_in
        if last is None or (look.passed and (look.passed[-1].step, look.passed[-1].round) == (last.step, last.round)):
            # It isn't over, or was as that step ended
            return look.passed
        return (*look.passed, last)

    def _values(self, answer: MethodAnswer, about: str, passed: Passed | None = None, goal: str = "") -> dict[str, Any]:
        """What the Actions are given.

        :param goal: the value the step waits for, with its unit
        """
        stands = answer.stands
        assert stands is not None
        number, name, round = (
            (stands.number, stands.name, stands.round)
            if passed is None
            else (passed.number + 1, passed.name, passed.round + 1)
        )
        step = f"step {number}{f', {name},' if name else ''}"
        what = f'{step.rstrip(",")}: "{stands.by_name}"' if stands.by_name and passed is None else step
        state = (
            switched(stands.to) if isinstance(stands.to, bool) else f"at {beyond(goal, stands.side)}" if goal else ""
        )
        said = {
            "reached": f"{what} is {state or 'at its value'}" if passed is None else f"{step} got what it waited for",
            "late": f"{what} isn't {state} yet" if state and not stands.line else f"{step} takes too long",
            "goes_on": f"{step} goes on",
        }.get(about, f"{step} {about}")
        if passed is not None and about == "late":
            said = f"{step} took too long, and the next one begins"
        if about == "stands" and stands.too_long:
            said = f'{step} took longer than it can. "Resume" gives it that time once more'
        elif about == "stands" and stands.stopped:
            said = f'it was stopped. "Resume" goes on with step {number}{f", {name}" if name else ""}'
        elif about == "stands":
            off = f" for {time_left(stands.off)}" if stands.off else ""
            said = f'mycodo was off{off}. "Resume" goes on with step {number}{f", {name}" if name else ""}'
        values: dict[str, Any] = {
            "step": number,
            "step_name": name,
            "round": round,
            "run_day": stands.run_day,
            "message": "It's finished" if about == "finished" else f"{said[0].upper()}{said[1:]}",
        }
        if passed is None:
            values |= {"day": stands.day, "value": answer.value}
        return values

    def _record(self, answer: MethodAnswer) -> None:
        """Record where it is. What there isn't isn't: a program of minutes has no days, one that's finished no
        step."""
        stands = answer.stands
        if stands is None:
            return
        values: dict[int, float] = {}
        if not stands.finished:
            values[STEP] = stands.number
            if stands.run_days:
                values[DAY] = stands.run_day
            if stands.days:
                values[STEP_DAY] = stands.day
        if answer.what is Is.VALUE and answer.value is not None:
            values[VALUE] = float(answer.value)
        if stands.near and not stands.finished:
            values[COUNTING] = 1.0 if stands.counting else 0.0
        if values:
            self.store(values)
