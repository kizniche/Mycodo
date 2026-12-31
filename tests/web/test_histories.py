"""How long and how often something was on: what an On/Off History says."""

import asyncio
import re
from datetime import UTC, datetime, timedelta

import pytest

from mycodo.measurements import MemoryStore, Point, StoreError
from mycodo.web import histories
from mycodo.web.graphs import Measured
from mycodo.web.histories import Histories, History, drawn
from mycodo.web.widget_views import _told

from .test_dashboards import board, chosen, client, daemon, store, tank, text  # noqa: F401
from .test_widgets import part, valves  # noqa: F401

NOON = datetime(2026, 12, 1, 12, tzinfo=UTC)
DAY = 86400


def at(seconds):
    """So many seconds before now."""
    return NOON - timedelta(seconds=seconds)


@pytest.fixture
def relay(valves):  # noqa: F811
    """Stored when it changes."""
    return Measured(valves, next(one for one in valves.measurements if one.storage_unit == "bool"))


@pytest.fixture
def warm(tank):  # noqa: F811
    """Stored every 15 seconds, say."""
    return Measured(tank, tank.measurements[0])


def look(one, points, span=DAY, is_on=bool, most=None, monkeypatch=None):
    kept = MemoryStore()
    asyncio.run(kept.write([Point(one.measurement.id, at(before), value) for before, value in points]))
    if most:
        monkeypatch.setattr(histories, "VALUES_MOST", most)
    return asyncio.run(histories.history(kept, one, at(span), NOON, is_on))


def test_a_value_that_holds_until_the_next(relay):
    found = look(relay, [(2 * DAY, 1), (80000, 0), (5000, 1), (4000, 0), (600, 1)])
    assert [(one.on, one.seconds) for one in found.stretches] == [
        (True, DAY - 80000), (False, 75000), (True, 1000), (False, 3400), (True, 600),
    ]  # fmt: skip
    assert (found.now, found.lasted, found.longer, len(found.times)) == (True, 600, False, 3)
    assert found.total == DAY - 80000 + 1600 and found.known == DAY and not found.about


def test_what_was_so_before_the_time_began(relay):
    found = look(relay, [(40 * DAY, 0)])
    assert (found.now, found.lasted, found.longer, found.times, found.total) == (False, DAY, True, [], 0)
    # Nothing is known of before the first value
    found = look(relay, [(1000, 0)])
    assert (found.lasted, found.longer, found.known) == (1000, False, 1000)
    empty = look(relay, [])
    assert empty.now is None and not empty.known and not empty.times


def test_a_short_time_that_isnt_known_ends_nothing(relay):
    """Mycodo was updated: the Output isn't known for a minute, and is as it was after that."""
    found = look(relay, [(2 * DAY, 1), (5000, -1), (4940, 1)])
    assert (found.now, found.lasted, found.longer, len(found.times)) == (True, DAY, True, 1)
    assert found.total == found.known == found.times[0].seconds == DAY - 60
    # An hour is long enough for anything to have happened
    found = look(relay, [(2 * DAY, 1), (5000, -1), (1400, 1)])
    assert (found.lasted, found.longer, len(found.times)) == (1400, False, 2)
    # And it's not one time when it was off before or after it
    assert len(look(relay, [(2 * DAY, 1), (5000, 0), (4900, -1), (4840, 1)]).times) == 2
    # Not known now
    assert look(relay, [(2 * DAY, 1), (300, -1)]).now is None


def test_a_value_thats_measured_every_so_often(warm):
    period = warm.device.period
    values = [(period * n, 25 if n < 10 else 20) for n in range(40, 0, -1)]
    found = look(warm, values, is_on=lambda value: value >= 23)
    assert found.now is True and found.lasted == 9 * period and len(found.times) == 1
    assert found.known == 40 * period
    # None came for a long while: from three missed ones on it isn't known
    found = look(warm, [(5000 + period, 25), (5000, 25)], is_on=lambda value: value >= 23)
    assert found.now is None and found.total == 4.5 * period


def test_the_newest_value_is_there_before_it_is_stored(relay):
    """The store has a value some seconds later than the daemon, and an answer that's kept is older still."""
    asked = look(relay, [(2 * DAY, 0), (7200, 0)])
    later = NOON + timedelta(seconds=30)

    def newest(point, one=relay, found=asked):
        return histories.brought_up(found, one, point, later - timedelta(seconds=DAY), later, bool)

    found = newest(Point(relay.measurement.id, NOON + timedelta(seconds=10), 1))
    assert (found.now, found.lasted, len(found.times), found.known) == (True, 20, 1, DAY)
    # The same once it's stored too, and when nothing has changed
    found = newest(Point(relay.measurement.id, at(7200), 0))
    assert (found.now, found.longer, found.known, len(found.stretches)) == (False, True, DAY, 1)
    # Not known from then on, and nothing to be had of the daemon
    assert newest(Point(relay.measurement.id, NOON, -1)).now is None
    assert newest(None).now is False
    # Older than all that's looked at: it has been so all along
    old = look(relay, [])
    assert newest(Point(relay.measurement.id, at(9 * DAY), 1), found=old).total == DAY


def test_too_many_values_are_looked_at_from_time_to_time(relay, monkeypatch):
    points = [(n * 60, n % 2) for n in range(1440, 0, -1)]
    exact = look(relay, points)
    assert len(exact.times) == 720 and not exact.about
    found = look(relay, points, most=700, monkeypatch=monkeypatch)
    assert found.about and 100 < len(found.times) < 720
    assert abs(found.total - exact.total) < 0.1 * exact.total
    # What it says of now is right
    for last in (0, 1):
        assert look(relay, [*points[:-1], (20, last)], most=700, monkeypatch=monkeypatch).now is bool(last)


def test_the_strip_shows_what_was_only_short(relay):
    found = look(relay, [(2 * DAY, 0), (DAY / 2, 1), (DAY / 2 - 20, 0), (1, 1)])
    assert drawn(found, True) == "M500 0H503V10H500ZM997 0H1000V10H997Z" and drawn(found, None) == ""
    assert drawn(look(relay, [(DAY / 4, 1)]), None) == "M0 0H750V10H0Z"
    assert drawn(History([]), True) == ""


def test_an_answer_stands_for_a_while(relay):
    asked, moment = [], [100.0]

    class Slow(MemoryStore):
        async def range(self, *given, **more):
            asked.append(1)
            moment[0] += 0.5
            return await super().range(*given, **more)

    kept, slow = Histories(clock=lambda: moment[0]), Slow()

    def ask(*by):
        return asyncio.run(kept.of(slow, relay, DAY, NOON, bool, by))

    ask()
    ask()
    assert len(asked) == 1
    # What's on by other values is another answer
    ask(3, None)
    assert len(asked) == 2
    # It took half a second, so it stands for ten
    moment[0] += 10.1
    ask()
    assert len(asked) == 3
    # The one that had run out isn't kept
    assert len(kept._found) == 1


def test_those_who_ask_at_once_get_one_answer(relay):
    asked = []

    class Slow(MemoryStore):
        async def range(self, *given, **more):
            asked.append(1)
            await asyncio.sleep(0.02)
            if len(asked) > 1:
                raise StoreError("Not there")
            return await super().range(*given, **more)

    async def all_at_once():
        kept, slow = Histories(), Slow()

        def ask(span):
            return kept.of(slow, relay, span, NOON, bool, ())

        given_up = asyncio.create_task(ask(DAY))
        others = asyncio.gather(*(ask(DAY) for _ in range(8)))
        await asyncio.sleep(0)
        given_up.cancel()
        found = await others
        assert len(asked) == 1 and all(one is found[0] for one in found)
        failed = await asyncio.gather(*(ask(60) for _ in range(3)), return_exceptions=True)
        assert len(asked) == 2 and all(isinstance(one, StoreError) for one in failed) and not kept._reading

    asyncio.run(all_at_once())


def points_of(store, measurement, *values):  # noqa: F811
    now = datetime.now(UTC)
    asyncio.run(store.write([Point(measurement.id, now - timedelta(seconds=n), value) for n, value in values]))


def test_the_widget_asks_for_itself_and_says_what_there_is(client, board, valves, store):  # noqa: F811
    state = next(one for one in valves.measurements if one.storage_unit == "bool")
    thing = {**chosen(state), "name": "Pump <1>", "on_text": "Running", "color": "blue"}
    widget = client.boards.add_widget(board.id, "history", "", {"things": [thing]})
    page = client.get(f"/dashboards/{board.id}").text
    assert 'hx-trigger="load, refresh"' in page and "Reading the past values" in page and "h-strip" not in page
    points_of(store, state, (9 * DAY, 0), (7200, 1), (3600, 0))
    found = part(client, widget)
    said = " ".join(said_by(found).split())
    assert "Pump &lt;1&gt; Off for 1 h" in said and "1 time in 7 d" in said and "1 h in total" in said
    assert "last" in said and "h-on c-blue" in found


def said_by(page):
    return re.sub(r"<[^>]+>", " ", page).replace("\u00a0", " ")


def test_a_switch_is_seen_at_once(client, board, valves, store, daemon):  # noqa: F811
    state = next(one for one in valves.measurements if one.storage_unit == "bool")
    thing = {**chosen(state), "off_color": "yellow"}
    widget = client.boards.add_widget(board.id, "history", "", {"things": [thing]})
    points_of(store, state, (9 * DAY, 0))
    page = part(client, widget)
    assert "Off for more than 7 d" in " ".join(said_by(page).split()) and "dot c-yellow" in page
    daemon.values = {state.id: {"time": (datetime.now(UTC) - timedelta(seconds=5)).isoformat(), "value": 1.0}}
    page = part(client, widget)
    found = " ".join(said_by(page).split())
    assert "On for less than a minute" in found and "1 time in 7 d" in found and "dot c-green" in page


def test_how_much_of_the_time_is_known(client, board, valves, store):  # noqa: F811
    state = next(one for one in valves.measurements if one.storage_unit == "bool")
    widget = client.boards.add_widget(board.id, "history", "", {"things": [chosen(state)], "length": 30})
    points_of(store, state, (7200, 0))
    found = " ".join(said_by(part(client, widget)).split())
    assert "Off for 2 h" in found and "Never in the last 2 h" in found
    client.boards.update_widget(widget.id, options={"things": [{**chosen(state), "on_text": "Open"}], "length": 30})
    assert "Open: never in the last 2 h" in " ".join(said_by(part(client, widget)).split())


def test_a_time_with_much_missing_isnt_the_last(relay):
    """However little is known: a sensor that was added an hour ago, and has said nothing for half of it."""
    minute = timedelta(minutes=1)

    def told(*parts):
        found, at_ = [], NOON
        for minutes, on in reversed(parts):
            found.insert(0, histories.Stretch(at_ - minutes * minute, at_, on))
            at_ -= minutes * minute
        return _told("", {}, histories.History(found), 30 * DAY)

    before = 30 * 24 * 60 - 60
    assert not told((before, None), (30, False), (30, None)).known_since
    assert told((before, None), (60, False)).known_since
    assert not told((before, False), (60, None)).known


def test_what_isnt_there_is_said(client, board, valves, store):  # noqa: F811
    empty = client.boards.add_widget(board.id, "history", "", {})
    assert "Nothing to look back on is chosen yet" in part(client, empty)
    state = next(one for one in valves.measurements if one.storage_unit == "bool")
    widget = client.boards.add_widget(board.id, "history", "", {"things": [chosen(state)]})
    assert "No values in the last 7 d" in said_by(part(client, widget))

    async def down(*given, **more):
        raise StoreError("Not there")

    store.range = store.before = down
    other = client.boards.add_widget(board.id, "history", "", {"things": [chosen(state)], "length": 3})
    page = part(client, other)
    assert "InfluxDB didn" in page and "Reading the past" not in page
    client.devices.delete(valves.id, clear_uses=True)
    assert "1 measurement isn" in part(client, widget)
