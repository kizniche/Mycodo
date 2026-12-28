"""Where what uses a program stands, worked out from what the daemon keeps."""

from datetime import UTC, datetime, timedelta

import pytest

from mycodo import methods as calc
from mycodo.db import DeviceState
from mycodo.methods.words import says
from mycodo.registry import Registry
from mycodo.services import DeviceService, MethodService, Places
from mycodo.services.devices import METHOD_KEY
from mycodo.services.methods import all_held

BEGAN = datetime(2026, 3, 1, 8, tzinfo=UTC)
STEPS = [("Seedling", 14, 24), ("Vegetative", 28, 25), ("Flowering", 49, 22)]


@pytest.fixture
def registry():
    return Registry.with_builtin()


@pytest.fixture
def methods(database, registry):
    return MethodService(database, registry)


@pytest.fixture
def grow(methods):
    made = methods.add("program", "Grow", {"kind": "temperature"})
    return methods.set_rows(made.id, rows(STEPS))


def rows(steps, ids=()):
    made = [{"name": name, "length": days, "counted": "days", "value": value} for name, days, value in steps]
    return [row | ({"id": ids[index]} if index < len(ids) else {}) for index, row in enumerate(made)]


@pytest.fixture
def run(database, registry, grow):
    devices = DeviceService(database, registry)
    made = devices.add("function", "run_program", name="Grow run")
    devices.update(made.id, options={"program": {"method": grow.id}}, enabled=True)
    keep(database, made, {"method": grow.id, "start": BEGAN.isoformat()})
    return made


def keep(database, run, kept):
    with database.write() as session:
        session.merge(DeviceState(device_id=run.id, key=METHOD_KEY + "program", value=kept))


def places(database, registry, methods, days):
    return Places(database, registry, methods, now=lambda: BEGAN + timedelta(days=days, hours=1))


@pytest.mark.parametrize("days", [0, 13, 14, 41, 42, 90, 91])
def test_a_run_stands_where_its_record_says(database, registry, methods, grow, run, days):
    [found] = places(database, registry, methods, days).of_method(grow.id)
    method, _ = methods.built(grow.id)
    now = BEGAN + timedelta(days=days, hours=1)
    assert found.answer == calc.value(method, now, place=calc.place(method, calc.begin(BEGAN), now), methods={})
    assert found == places(database, registry, methods, days).of_run(run.id)
    # Its place on the drawing is in the step it's in, and there is none once it's over
    if days == 91:
        assert found.along is None and says(found.answer).startswith("Finished")
    else:
        assert found.along == pytest.approx((days + 1 / 24) * 86400)


@pytest.mark.parametrize(
    ("days", "steps", "kept", "then"),
    [
        (11, [("Seedling", 5, 24), *STEPS[1:]], 3, "Vegetative, day 1 of 28"),
        (11, [("Seedling", 30, 24), *STEPS[1:]], 3, "Seedling, day 12 of 30"),
        # The step it was in is gone: it goes on at the beginning of the one in its place
        (20, [STEPS[0], STEPS[2]], (0, 2), "Flowering, day 1 of 49"),
        (90, [*STEPS[:2], ("Flowering", 40, 22)], 3, "Finished"),
    ],
)
def test_where_it_would_stand_is_where_it_stands_after(database, registry, methods, grow, run, days, steps, kept, then):
    ids = [row.id for row in grow.rows]
    ids = [ids[index] for index in kept] if isinstance(kept, tuple) else ids[:kept]
    looked = places(database, registry, methods, days)
    method, _, wrong = methods.tried(grow.id, rows(steps, ids))
    assert wrong is None
    [(was, would)] = looked.after(grow.id, method, all_held(method, methods.every()))
    assert was == looked.of_run(run.id) and then in says(would.answer)

    # What the daemon does once it's saved: what it had until now by the one before is written down first
    before, _ = methods.built(grow.id)
    now = BEGAN + timedelta(days=days, hours=1)
    record = calc.place(before, calc.begin(BEGAN), now).record
    methods.set_rows(grow.id, rows(steps, ids))
    keep(database, run, {"method": grow.id, "record": calc.settled(before, record, now).plain()})
    assert looked.of_run(run.id).answer == would.answer


def test_what_was_kept_for_another_program_says_nothing(database, registry, methods, grow, run):
    keep(database, run, {"method": "another", "start": BEGAN.isoformat()})
    found = places(database, registry, methods, 3).of_run(run.id)
    assert found.along is None and says(found.answer) == "It hasn't started"


def test_only_an_active_run_is_one(database, registry, methods, grow, run):
    looked = places(database, registry, methods, 3)
    assert looked.of_run("nothing") is None
    DeviceService(database, registry).update(run.id, enabled=False)
    assert looked.of_run(run.id) is None and looked.of_method(grow.id) == []
