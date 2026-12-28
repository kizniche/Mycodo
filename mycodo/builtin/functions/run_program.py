"""Runs a program: a grow, an incubation, a mash. Other Functions can read their own programs by it, so all of
them are at the same day of it.

Mycodo keeps where it is (``self.program()``), also over a restart. This shows that, records it, runs its
Actions as steps begin and end, and has the commands that change it.
"""

from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any

from mycodo.methods.words import says
from mycodo.module import Function, FunctionModule, Is, MethodAnswer, ModuleError, Passed
from mycodo.module.program import Look

MODULE: FunctionModule = {
    "kind": "function",
    "id": "run_program",
    "name": "Run a Program",
    "manufacturer": "Mycodo",
    "description": "Runs a program through its steps, such as the phases of a grow, and runs Actions as each step "
    "begins and ends. It can be frozen, put on another step or day, and other Functions can go by it.",
    # How often it records where it is. It runs at every change besides.
    "period": 60,
    "clock": "wait_for_clock",
    "actions": [
        {"id": "begins", "label": "When a step begins"},
        {
            "id": "ends",
            "label": "When a step ends",
            "undoes": "begins",
            "help": 'By itself or with "Next step". Not when the run is put on another step or day, moved or started '
            "over: what a step switched on stays on then, unless the Actions of the step it's put on see to it.",
        },
        {"id": "finished", "label": "When it's finished"},
    ],
    "measurements": [
        {"channel": 0, "kind": "unitless", "unit": "none", "name": "Day"},
        {"channel": 1, "kind": "unitless", "unit": "none", "name": "Step"},
        {"channel": 2, "kind": "unitless", "unit": "none", "name": "Day of the step"},
        {"channel": 3, "kind": "setpoint", "unit": "none", "name": "Value", "values_of": "program"},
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
            "help": "Another one that's picked while it runs goes on at the same step and the same day of it. "
            '"Start over" begins it from its start.',
        },
        {
            "id": "starts_on",
            "type": "date",
            "label": "Starts on",
            "live": True,
            "help": "Without a date it starts when it's activated.",
        },
        {
            "id": "day_begins",
            "type": "time_of_day",
            "label": "A new day begins at",
            "live": True,
            "help": "For steps that are counted in days. Without a time, a day begins at the time of day it was "
            "started, or at midnight if it started on a date.",
        },
        {
            "id": "after_time_off",
            "type": "select",
            "label": "Actions, when several steps passed while Mycodo was off",
            "live": True,
            "help": "Also when it starts on a date that's past.",
            "choices": [
                {"value": "current", "label": "Those of the step it's in now, late"},
                {"value": "every", "label": "Those of every step that passed, in order"},
                {"value": "none", "label": "None"},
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
        {"id": "freeze", "label": "Freeze"},
        {"id": "resume", "label": "Resume"},
        {"id": "next_step", "label": "Next step", "confirm": "It goes to the next step now. Go on?"},
        {
            "id": "previous_step",
            "label": "Previous step",
            "confirm": "It goes back to the beginning of the step before, or of the first. Go on?",
        },
        {
            "id": "at_day",
            "label": "Put it on that day",
            "fields": [{"id": "day", "type": "integer", "label": "Day of the program", "min": 1, "required": True}],
        },
        {
            "id": "move",
            "label": "Move it",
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
            "confirm": "It begins again from its first step. Go on?",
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
        return self._changed(lambda run: run.previous_step(), again=True)

    def at_day(self, day: int) -> str:
        return self._changed(lambda run: run.at_day(day))

    def move(self, by: float, unit: str) -> str:
        if unit == "days":
            if by != int(by):
                raise ModuleError("Days are whole ones: 1, 2 or -1. A part of a day is moved by hours")
            return self._changed(lambda run: run.moved(days=int(by)))
        return self._changed(lambda run: run.moved(seconds=by * SECONDS[unit]))

    def start_over(self, on: date | None = None) -> str:
        return self._changed(lambda run: run.start_over(on), again=True)

    def _changed(self, change: Any, again: bool = False) -> str:
        """Change it, see to what follows from that at once, and say where it is now.

        :param again: the step it's in begins again, also when that's the one it was in
        """
        run = self.program(self.options.program)
        # What passed before that is seen to first
        self._follow(run.look())
        change(run)
        said, look = run.said, run.look()
        self._follow(look, again, by_a_command=True)
        return ". ".join(part for part in (says(look.answer), said) if part)

    # What it does as it goes

    def _follow(self, look: Look, again: bool = False, by_a_command: bool = False) -> None:
        lists = self._lists(look, again, by_a_command)
        self.show(says(look.answer))
        self._record(look.answer)
        if lists:
            self.run_actions_in_order(*lists)

    def _lists(self, look: Look, again: bool, by_a_command: bool) -> list[tuple[str, Mapping[str, Any]]]:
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
        passed = look.passed if by_a_command else self._with_the_last(look, was)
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
    def _with_the_last(look: Look, was: Any) -> tuple[Passed, ...]:
        """The steps it passed, with the one it was in when its time was up: a program that runs for so long or
        until a date is over in the middle of a step, which ends then too."""
        stands, over = look.answer.stands, look.answer.finishes
        if stands is None or not stands.finished or was == OVER:
            return look.passed
        if look.passed and over is not None and look.passed[-1].left >= over:
            # It was over as that step ended
            return look.passed
        if not look.passed and isinstance(was, list) and was[0] != stands.step:
            # The step it was in was taken out, and there's none in its place
            return look.passed
        left = over or datetime.now(UTC)
        return (*look.passed, Passed(stands.step, stands.number - 1, stands.round - 1, None, left, stands.name))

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
