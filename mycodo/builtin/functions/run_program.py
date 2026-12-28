"""Runs a program: a grow, an incubation, a mash. Other Functions can read their own programs by it, so all of
them are at the same day of it.

Mycodo keeps where it is (``self.program()``), also over a restart. This shows that, records it, runs its
Actions as steps begin and end, and has the commands that change it.
"""

from collections.abc import Mapping
from datetime import date
from typing import Any

from mycodo.methods.words import says
from mycodo.module import Function, FunctionModule, Is, MethodAnswer, ModuleError, Passed
from mycodo.module.program import Look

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
        "Other Functions can also go by it, where they have an option for that, so all of them are at the same day "
        "of the grow. Freeze it, or put it on another day, and they follow. None of the Functions that come with "
        "Mycodo has that option yet.",
        "To set it up: make a program under Methods, pick it on this Function's page under Program, and save. Add the "
        "Actions you want and activate each of them. Activate this Function last: it begins at once, or on the date "
        "you set, and an Action for the first step's beginning that's added later has missed it.",
    ],
    # It runs at every change besides
    "period": 60,
    "period_help": "How often it records the day, the step and the value. A step begins on time whatever this is.",
    "clock": "wait_for_clock",
    "actions": [
        {"id": "begins", "label": "When a step begins"},
        {
            "id": "ends",
            "label": "When a step ends",
            "undoes": "begins",
            "help": 'By itself or with "Next step". Not when the run is put on another step or day, moved or started '
            "over, or when the step it's in is taken out of the program: what that step switched on stays on then, "
            "unless the Actions of the step it goes on with see to it.",
        },
        {"id": "finished", "label": "When it's finished"},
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
            "help": "The one to run. You make programs under Methods. If you pick another while it runs, that one goes "
            'on in the step of the same number, at the same day of that step. "Start over" begins it from its start.',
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
            "id": "wait_for_clock",
            "type": "boolean",
            "label": "Wait until the clock is right",
            "live": True,
            "default": True,
            "help": "A computer without a clock of its own doesn't know the time until it has it from the network. "
            "What goes by this waits with it.",
        },
    ],
    "commands": [
        {
            "id": "freeze",
            "label": "Freeze",
            "help": "Stops its time. It stays at this step and day until it's resumed.",
        },
        {
            "id": "resume",
            "label": "Resume",
            "help": "Lets its time go on after a freeze, from where it stopped.",
        },
        {
            "id": "next_step",
            "label": "Next step",
            "help": "Ends the step it's in, also when its time isn't over, and begins the next one. A step that waits "
            "for you waits for this.",
            "confirm": "End this step now?",
        },
        {
            "id": "previous_step",
            "label": "Previous step",
            "help": "Goes back to the beginning of the step before this one. In the first step it begins that again.",
            "confirm": "Go back a step?",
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
    ],
}

DAY, STEP, STEP_DAY, VALUE = range(4)
SECONDS = {"hours": 3600.0, "minutes": 60.0}
# What it had seen to last, kept in run_state: the step and round whose beginning it was, or that it was over
AT, OVER = "at", "over"


class RunProgram(Function):
    def run(self) -> None:
        look = self.program(self.options.program).look()
        gives_nothing = look.answer.what is Is.NO_VALUE
        if gives_nothing and look.answer.stands is None:
            raise ModuleError(look.answer.why)
        self._follow(look)
        # It's known where it is, though not what it gives: a step that follows a schedule without points
        self.problem(look.answer.why if gives_nothing else "")

    # Its commands

    def freeze(self) -> str:
        return self._changed(lambda run: run.freeze())

    def resume(self) -> str:
        return self._changed(lambda run: run.resume())

    def next_step(self) -> str:
        return self._changed(lambda run: run.next_step())

    def previous_step(self) -> str:
        return self._changed(lambda run: run.previous_step(), again=True, elsewhere=True)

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

    def _changed(self, change: Any, again: bool = False, elsewhere: bool = False) -> str:
        """Change it, see to what follows from that at once, and say where it is now.

        :param again: the step it's in begins again, also when that's the one it was in
        :param elsewhere: it's put elsewhere, which doesn't end the step it was in. One that's resumed can be
            over at once, in the middle of its step: that one ends.
        """
        run = self.program(self.options.program)
        # What passed before that is seen to first
        self._follow(run.look())
        change(run)
        said, look = run.said, run.look()
        self._follow(look, again, elsewhere)
        return ". ".join(part for part in (says(look.answer), said) if part)

    # What it does as it goes

    def _follow(self, look: Look, again: bool = False, elsewhere: bool = False) -> None:
        lists = self._lists(look, again, elsewhere)
        self.show(says(look.answer))
        self._record(look.answer)
        if lists:
            self.run_actions_in_order(*lists)

    def _lists(self, look: Look, again: bool, elsewhere: bool) -> list[tuple[str, Mapping[str, Any]]]:
        """The lists of Actions that are due, in order, and note that they were seen to: each is run once, also
        when Mycodo stops before they're done."""
        answer, stands, was = look.answer, look.answer.stands, self.run_state.get(AT)
        if stands is None:
            if was is not None and answer.what is Is.NOT_STARTED:
                # It begins again on a date
                del self.run_state[AT]
            return []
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
                lists.append(("ends", self._values(answer, "ends", one)))
                was = None
        if now != was or again:
            if not late or wanted != "none":
                about = "finished" if stands.finished else "begins"
                lists.append((about, self._values(answer, about)))
            self.run_state[AT] = now
        return lists

    @staticmethod
    def _with_the_last(look: Look) -> tuple[Passed, ...]:
        """The steps it passed, with the one it was in when its time was up: a program that runs for so long or
        until a date is over in the middle of a step, which ends then too."""
        last = look.over_in
        if last is None or (look.passed and (look.passed[-1].step, look.passed[-1].round) == (last.step, last.round)):
            # It isn't over, or was as that step ended
            return look.passed
        return (*look.passed, last)

    def _values(self, answer: MethodAnswer, about: str, passed: Passed | None = None) -> dict[str, Any]:
        """What the Actions are given."""
        stands = answer.stands
        assert stands is not None
        number, name, round = (
            (stands.number, stands.name, stands.round)
            if passed is None
            else (passed.number + 1, passed.name, passed.round + 1)
        )
        step = f"step {number}{f', {name},' if name else ''}"
        values: dict[str, Any] = {
            "step": number,
            "step_name": name,
            "round": round,
            "run_day": stands.run_day,
            "message": "It's finished" if about == "finished" else f"{step[0].upper()}{step[1:]} {about}",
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
        if values:
            self.store(values)
