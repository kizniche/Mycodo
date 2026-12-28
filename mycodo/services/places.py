"""Where what uses a program stands in it: read from what the daemon keeps, for the pages and the daemon.

The daemon writes a place down whenever it moves on (``mycodo.daemon.methods``), so whoever has the database
can say where a run is, also while it isn't running. Nothing here writes.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime
from datetime import time as time_of_day
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from mycodo import methods as calc
from mycodo.db import Database, Device, DeviceState, Reference
from mycodo.methods import Answer, Is, Method, MethodError, Place, Program, Record
from mycodo.methods.program import MOST_WALKED, round_length
from mycodo.module.program import PROGRAM, RUN_MODULE
from mycodo.registry import Registry
from mycodo.registry import options as option_tools
from mycodo.registry.options import Chosen
from mycodo.services.devices import METHOD_KEY, ServiceError
from mycodo.services.methods import MethodService
from mycodo.zone import system_zone

NOT_BEGUN = "It hasn't started"

# What's kept of a place


def moment(text: Any) -> datetime | None:
    try:
        found = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return found if found.tzinfo is not None else None


def day(text: Any) -> date | None:
    try:
        return date.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def new_day(chosen: Chosen, kept: Mapping[str, Any]) -> time_of_day | None:
    """The time of day a new day begins at in a program: what's set, or midnight for one that began on a date.
    None: the time of day it began."""
    return chosen.day_begins or (time_of_day() if kept.get("starts") else None)


def record_of(kept: Mapping[str, Any], now: datetime) -> Record:
    record = kept.get("record")
    if isinstance(record, Mapping):
        return Record.from_plain(record)
    right = kept.get("clock_right") is not False
    return calc.begin(moment(kept.get("start")) or now, now=not kept.get("starts"), clock_right=right)


def gone_on(
    was: Method | None,
    was_chosen: Chosen,
    to: Method | None,
    chosen: Chosen,
    kept: Mapping[str, Any],
    now: datetime,
    most: int = MOST_WALKED,
) -> Record | None:
    """The record of a place whose program was changed, or for which another was picked, or whose days begin at
    another time: what it had until now by the one before is written down first, or a step that was made
    shorter would have been over before the change. None when nothing of that was changed. Raises MethodError
    when another program can't go on there."""
    if not isinstance(was, Program) or not isinstance(to, Program):
        return None
    if was == to and was_chosen.day_begins == chosen.day_begins:
        return None
    record, begins = record_of(kept, now), new_day(was_chosen, kept)
    if was_chosen.method != chosen.method:
        return calc.carried(was, record, to, now, begins)
    found = calc.place(was, record, now, begins, most=most)
    record = found.record if found.behind else calc.settled(was, found.record, now, begins)
    return calc.place(to, record, now, new_day(chosen, kept), most=most).record


# Where each stands


@dataclass(frozen=True, slots=True)
class Standing:
    """Where a device stands in a program that's picked in one of its options."""

    device_id: str
    device_name: str
    # The option, as ``methods_chosen()`` names it, and the program
    option: str
    method_id: str
    answer: Answer
    # The run it's read by, when it is by one
    run_id: str = ""
    run_name: str = ""
    # How far it is through a round of the program, in seconds as the program has them. None: it's nowhere in it
    along: float | None = None
    # It's read by a run, and in another step or on another day of it than the run is
    apart: bool = False


@dataclass(frozen=True, slots=True)
class _One:
    """A method that's picked in an option of an active device, and what's kept of its place."""

    device: Device
    option: str
    chosen: Chosen
    method: Method
    held: Mapping[str, Method]
    kept: Mapping[str, Any] | None


class Places:
    def __init__(
        self,
        database: Database,
        registry: Registry,
        methods: MethodService,
        now: Callable[[], datetime] = lambda: datetime.now(system_zone()),
    ) -> None:
        self._database, self._registry, self._methods, self._now = database, registry, methods, now

    def of_method(self, method_id: str) -> list[Standing]:
        """Where each active device stands that has this program picked."""
        now = self._now()
        with self._database.read() as session:
            return [self._stands(session, one, now) for one in self._that_pick(session, method_id)]

    def after(self, method_id: str, changed: Method, held: Mapping[str, Method]) -> list[tuple[Standing, Standing]]:
        """Where each of those stands now, and where it would once the program is changed to that.

        :param changed: the program as it would be, and in ``held`` every method it would hold
        """
        now, found = self._now(), []
        with self._database.read() as session:
            for one in self._that_pick(session, method_id):
                then = replace(one, method=changed, held=held)
                if not one.chosen.by and one.kept is not None:
                    record = gone_on(one.method, one.chosen, changed, one.chosen, one.kept, now)
                    if record is not None:
                        then = replace(then, kept={**one.kept, "record": record.plain()})
                by = changed if one.chosen.by else None
                found.append((self._stands(session, one, now), self._stands(session, then, now, by)))
        return found

    def of_run(self, run_id: str) -> Standing | None:
        """Where a run stands. None for one that isn't active, or isn't one."""
        now = self._now()
        with self._database.read() as session:
            run = self._run(session, run_id)
            return self._stands(session, run, now) if run is not None else None

    def readers(self, run_id: str) -> list[Standing]:
        """Where each active device stands that reads a method by this run. One that reads a schedule by it
        stands nowhere: that has no steps."""
        now, found = self._now(), []
        with self._database.read() as session:
            for device in self._owners(session, Reference.to_device_id == run_id):
                for option, chosen in self._chosen(device).items():
                    one = self._one(session, device, option, chosen) if chosen.by == run_id else None
                    if one is not None:
                        found.append(self._stands(session, one, now))
        return found

    # How

    @staticmethod
    def _owners(session: Session, points_there: Any) -> list[Device]:
        picks = select(Reference.from_device_id).where(points_there, Reference.from_device_id.is_not(None))
        wanted = select(Device).where(Device.id.in_(picks), Device.enabled).order_by(Device.position, Device.name)
        return list(session.scalars(wanted))

    def _chosen(self, device: Device) -> dict[str, Chosen]:
        module = self._registry.find(device.kind, device.module)
        return option_tools.methods_chosen(module.options, device.options) if module is not None else {}

    def _one(self, session: Session, device: Device, option: str, chosen: Chosen) -> _One | None:
        try:
            method, held = self._methods.built(chosen.method)
        except ServiceError:
            return None
        row = session.get(DeviceState, (device.id, METHOD_KEY + option))
        kept = row.value if row is not None and isinstance(row.value, dict) else None
        # Another was picked since: the daemon begins with it, or carries its place over
        kept = kept if kept is not None and kept.get("method") == chosen.method else None
        return _One(device, option, chosen, method, held, kept)

    def _that_pick(self, session: Session, method_id: str) -> list[_One]:
        found = []
        for device in self._owners(session, Reference.to_method_id == method_id):
            for option, chosen in self._chosen(device).items():
                one = self._one(session, device, option, chosen) if chosen.method == method_id else None
                if one is not None and isinstance(one.method, Program):
                    found.append(one)
        return found

    def _run(self, session: Session, run_id: str) -> _One | None:
        device = session.get(Device, run_id)
        if device is None or not device.enabled or device.module != RUN_MODULE:
            return None
        chosen = self._chosen(device).get(PROGRAM)
        return self._one(session, device, PROGRAM, chosen) if chosen is not None else None

    @staticmethod
    def _place(one: _One, now: datetime) -> Place | None:
        if one.kept is None or not isinstance(one.method, Program):
            return None
        return calc.place(one.method, record_of(one.kept, now), now, new_day(one.chosen, one.kept))

    def _stands(self, session: Session, one: _One, now: datetime, changed: Method | None = None) -> Standing:
        """
        :param changed: the program a run would have, when it's that which is changed and read by the same run
        """
        by, name, apart, place = one.chosen.by, "", False, None
        if by:
            row, run = session.get(Device, by), self._run(session, by)
            name = row.name if row is not None else ""
            if run is not None and changed is not None and run.chosen.method == changed.id and run.kept is not None:
                record = gone_on(run.method, run.chosen, changed, run.chosen, run.kept, now)
                kept = run.kept if record is None else {**run.kept, "record": record.plain()}
                run = replace(run, method=changed, kept=kept)
            place = self._place(run, now) if run is not None else None
            if place is None or place.what is Is.NOT_STARTED:
                answer = Answer(Is.NOT_STARTED, why=f"Waiting for {name}")
            else:
                answer = calc.value(one.method, now, by=place, methods=one.held)
                its = calc.value(run.method, now, place=place, methods=run.held).stands if run is not None else None
                stands = answer.stands
                if stands is not None and its is not None:
                    where = [(at.number, at.round, at.day, at.finished) for at in (stands, its)]
                    apart = where[0] != where[1]
        else:
            place = self._place(one, now)
            answer = Answer(Is.NOT_STARTED, why=NOT_BEGUN)
            if place is not None:
                answer = calc.value(one.method, now, place=place, methods=one.held)
        along, length = None, round_length(one.method) if isinstance(one.method, Program) else 0.0
        if place is not None and answer.stands is not None and not answer.stands.finished and length > 0:
            along = max(place.time - (answer.stands.round - 1) * length, 0.0)
        return Standing(one.device.id, one.device.name, one.option, one.chosen.method, answer, by, name, along, apart)


__all__ = ["MethodError", "Places", "Standing", "day", "gone_on", "moment", "new_day", "record_of"]
