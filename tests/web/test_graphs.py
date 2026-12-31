"""What a graph draws: which values, in which unit, by which axis."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mycodo.builtin.inputs import system_uptime
from mycodo.measurements import MemoryStore, Point
from mycodo.services import DeviceService
from mycodo.web import graphs

NOON = datetime(2026, 12, 1, 12, tzinfo=UTC)


@pytest.fixture
def devices(database, registry, tmp_path):
    return DeviceService(database, registry, sys=tmp_path / "sys")


@pytest.fixture
def sensor(devices):
    """Every 15 seconds, a temperature and a humidity."""
    return devices.add("input", "test_sensor", name="Climate")


@pytest.fixture
def relays(devices):
    return devices.add("output", "test_relays", name="Relays")


@pytest.fixture
def store():
    return MemoryStore()


def write(store, measurement, values, every=15, end=NOON):
    """Values up to ``end``, this many seconds apart."""
    first = end - timedelta(seconds=every * len(values))
    points = [Point(measurement.id, first + timedelta(seconds=every * n), value) for n, value in enumerate(values)]
    asyncio.run(store.write([point for point in points if point.value is not None]))


@pytest.fixture
def draw(devices, registry, store):
    def drawn(options, seconds=3600, width=1000, end=NOON, now=NOON):
        known = graphs.measured_by_id(devices.all())
        start = end - timedelta(seconds=seconds)
        return asyncio.run(graphs.graph(store, registry.units, known, options, start, end, width, now))

    return drawn


def line(measurement, **more):
    return {"id": more.pop("id", measurement.id), "measurement": {"measurement": measurement.id}, **more}


def ms(time):
    return round(time.timestamp() * 1000)


def state_of(relays):
    """The measurement that says whether the first relay is on."""
    return next(one for one in relays.measurements if one.storage_unit == "bool")


def test_few_values_are_drawn_as_they_were_stored(draw, store, sensor):
    temperature = sensor.measurements[0]
    write(store, temperature, [20.0, 21.0, 22.0])
    found = draw({"lines": [line(temperature)]})
    (one,) = found["lines"]
    assert (one["name"], one["drawn"], one["axis"], one["band"]) == ("Climate: Temperature", "line", 0, None)
    assert one["points"] == [[ms(NOON - timedelta(seconds=15 * n)), 23.0 - n] for n in (3, 2, 1)]
    assert (found["from"], found["to"]) == (ms(NOON - timedelta(hours=1)), ms(NOON))
    assert found["axes"] == [
        {
            "unit": "celsius",
            "symbol": "°C",
            "own": False,
            "min": None,
            "max": None,
            "of": ["Temperature"],
            "by_size": "",
        }
    ]


def test_an_axis_of_time_or_data_goes_by_how_large_the_values_are(draw, devices, registry):
    registry.add_file(Path(system_uptime.__file__))
    uptime = devices.add("input", "system_uptime").measurements[0]
    found = draw({"lines": [line(uptime)]})
    assert found["axes"][0]["by_size"] == found["lines"][0]["by_size"] == "second"
    # Not when its user chose a unit
    devices.update_measurement(uptime.id, display_unit="hour")
    found = draw({"lines": [line(uptime)]})
    assert found["axes"][0]["by_size"] == found["lines"][0]["by_size"] == "" and found["axes"][0]["symbol"] == "h"


def test_many_values_become_averages_with_the_lowest_and_highest(draw, store, sensor):
    temperature = sensor.measurements[0]
    # Two days, with one short peak
    values = [20.0] * (2 * 5760)
    values[6000] = 50.0
    write(store, temperature, values)
    (one,) = draw({"lines": [line(temperature)]}, seconds=2 * 86400)["lines"]
    assert 250 < len(one["points"]) < 600 and len(one["band"]) == len(one["points"])
    assert max(value for _, value in one["points"]) < 25
    assert max(high for _, _, high in one["band"]) == 50.0 and min(low for _, low, _ in one["band"]) == 20.0
    # Without the band only the averages are asked for
    (bare,) = draw({"lines": [line(temperature)], "band": False}, seconds=2 * 86400)["lines"]
    assert bare["band"] is None and bare["points"] == one["points"]
    # And every value, when that's asked for
    (every,) = draw({"lines": [line(temperature, every_value=True)]}, seconds=2 * 86400)["lines"]
    assert len(every["points"]) == len(values) and every["band"] is None


def test_a_line_is_broken_where_measurements_were_missed(draw, store, sensor):
    temperature = sensor.measurements[0]
    write(store, temperature, [20.0] * 10 + [None, None] + [20.0] * 10 + [None] * 4 + [20.0] * 10)
    (one,) = draw({"lines": [line(temperature)]})["lines"]
    assert [value for _, value in one["points"]].count(None) == 1
    assert one["points"][20][1] is None
    (whole,) = draw({"lines": [line(temperature)], "gaps": False})["lines"]
    assert len(whole["points"]) == 30
    # In averages too, on the line and on its band
    write(store, temperature, [20.0] * 5000 + [None] * 500 + [20.0] * 5000)
    (long,) = draw({"lines": [line(temperature)]}, seconds=2 * 86400)["lines"]
    for name in ("points", "band"):
        assert sum(point[1] is None for point in long[name]) == 1, name


def test_one_that_measured_less_often_before_isnt_all_gaps(draw, store, sensor):
    """The period was changed from a minute to 15 seconds: what came before wasn't missed."""
    write(store, sensor.measurements[0], [20.0] * 20, every=60)
    (one,) = draw({"lines": [line(sensor.measurements[0])]})["lines"]
    assert None not in [value for _, value in one["points"]]


def test_values_are_in_the_unit_theyre_shown_in(draw, store, sensor, devices):
    temperature = sensor.measurements[0]
    devices.update_measurement(temperature.id, display_unit="fahrenheit")
    write(store, temperature, [20.0])
    options = {
        "lines": [line(temperature, axis_min=0, axis_max=100)],
        "marks": [line(temperature, from_value=30, to_value=20, name="Wanted"), line(temperature, from_value=25)],
    }
    found = draw(options)
    assert found["lines"][0]["points"][0][1] == 68.0 and found["lines"][0]["symbol"] == "°F"
    assert (found["axes"][0]["min"], found["axes"][0]["max"]) == (32.0, 212.0)
    # A range the wrong way round is a range, and one value is a line
    assert [(mark["from"], mark["to"], mark["name"]) for mark in found["marks"]] == [
        (68.0, 86.0, "Wanted"),
        (77.0, 77.0, ""),
    ]


def test_axes_are_shared_by_unit(draw, sensor):
    temperature, humidity, dewpoint = sensor.measurements
    found = draw({"lines": [line(temperature, axis_min=5), line(humidity), line(dewpoint, axis_min=-5)]})
    assert [one["axis"] for one in found["lines"]] == [0, 1, 0]
    assert [axis["min"] for axis in found["axes"]] == [-5.0, None]
    own = draw({"lines": [line(temperature), line(dewpoint, own_axis=True)], "marks": [line(dewpoint, from_value=3)]})
    assert [one["axis"] for one in own["lines"]] == [0, 1] and own["marks"][0]["axis"] == 1
    # A mark of something that isn't drawn has no axis to be on, unless one is in its unit
    alone = {"marks": [line(humidity, from_value=3)]}
    assert draw({"lines": [line(temperature)], **alone})["marks"] == []


def test_lines_get_colors_that_arent_taken(draw, sensor):
    temperature, humidity, dewpoint = sensor.measurements
    lines = [
        line(temperature, id="a", color="auto"),
        line(humidity, id="b", color="blue"),
        line(dewpoint, id="c", color="own", own_color="#123456"),
        *(line(temperature, id=f"more {n}") for n in range(6)),
    ]
    found = [(one["color"], one["dashed"]) for one in draw({"lines": lines})["lines"]]
    assert found[:3] == [("orange", False), ("blue", False), ("#123456", False)]
    # Once they're all used they come again, dashed
    assert [color for color, dashed in found if dashed] == ["blue", "orange"]
    assert len(set(found)) == len(found)


def test_what_is_on_or_off_holds_until_it_changes(draw, store, relays):
    state = state_of(relays)
    hours = lambda n: NOON - timedelta(hours=n)  # noqa: E731
    asyncio.run(
        store.write([Point(state.id, hours(30), 1.0), Point(state.id, hours(6), 0.0), Point(state.id, hours(2), 1.0)])
    )
    (one,) = draw({"lines": [line(state)]}, seconds=86400)["lines"]
    assert (one["drawn"], one["axis"], one["on_off"], one["full"]) == ("strip", None, True, 1)
    # It was on before the graph begins, and is up to now
    assert one["points"][0] == [ms(hours(24)), 1.0] and one["points"][-1] == [ms(NOON), 1.0]
    assert [ms(hours(6)), 0.0] in one["points"] and [ms(hours(2)), 1.0] in one["points"]
    # A graph that goes on beyond now doesn't say what it will be
    late = draw({"lines": [line(state)]}, seconds=86400, end=NOON + timedelta(hours=1))["lines"][0]
    assert late["points"][-1][0] == ms(NOON)


def test_where_a_state_isnt_known_nothing_is_drawn(draw, store, relays):
    state = state_of(relays)
    at = lambda n: NOON - timedelta(minutes=n)  # noqa: E731
    asyncio.run(
        store.write([Point(state.id, at(50), 1.0), Point(state.id, at(40), -1.0), Point(state.id, at(10), 0.0)])
    )
    (one,) = draw({"lines": [line(state)]})["lines"]
    assert one["points"] == [
        [ms(at(50)), 1.0],
        [ms(at(40)), 1.0],
        [ms(at(40)), None],
        [ms(at(10)), 0.0],
        [ms(NOON), 0.0],
    ]


def test_an_unknown_time_stays_open_among_averages(draw, store, relays):
    """A relay that switches every five minutes, and of which nothing is known for ten days."""
    state = state_of(relays)
    start = NOON - timedelta(days=30)
    known = [n for n in range(30 * 288) if not 10 * 288 < n < 20 * 288]
    points = [Point(state.id, start + timedelta(minutes=5 * n), float(n % 2)) for n in known]
    points.append(Point(state.id, start + timedelta(days=10, minutes=1), -1.0))
    asyncio.run(store.write(points))
    # Also with "Leave gaps" off, which is about measurements that were missed
    for options in ({}, {"gaps": False}):
        (one,) = draw({"lines": [line(state)]} | options, seconds=30 * 86400)["lines"]
        nothing = [time for time, value in one["points"] if value is None]
        assert len(nothing) == 1 and ms(start + timedelta(days=10)) < nothing[0] < ms(start + timedelta(days=20))
        assert [time for time, low, _ in one["band"] if low is None] == nothing


def test_very_many_changes_are_not_read_one_by_one(draw, store, relays, monkeypatch):
    """What it was at moments stands for them, with the lowest and highest of all."""
    state = state_of(relays)
    start = NOON - timedelta(days=60)
    # On for two of every ten minutes
    points = [
        Point(state.id, start + timedelta(minutes=10 * n + later), value)
        for n in range(60 * 144)
        for later, value in ((0, 1.0), (2, 0.0))
    ]
    asyncio.run(store.write(points))
    (exact,) = draw({"lines": [line(state)]}, seconds=60 * 86400)["lines"]
    asked = []
    whole = store.aggregate

    async def aggregate(measurement_id, start, end, every, function):
        asked.append(str(function))
        return await whole(measurement_id, start, end, every, function)

    monkeypatch.setattr(store, "aggregate", aggregate)
    monkeypatch.setattr(graphs, "CHANGES_MOST", 8000)
    (one,) = draw({"lines": [line(state)]}, seconds=60 * 86400)["lines"]
    assert asked == ["count", "last", "min", "max"]
    assert [time for time, _ in one["points"]] == [time for time, _ in exact["points"]]
    assert all(abs(value - 0.2) < 0.001 for _, value in exact["points"])
    # A window has only 17 moments here
    assert max(abs(value - 0.2) for _, value in one["points"]) < 0.15
    assert abs(sum(value for _, value in one["points"]) / len(one["points"]) - 0.2) < 0.005
    assert one["band"] == exact["band"] and one["band"][5][1:] == [0.0, 1.0]


@pytest.mark.parametrize("drawn", ["columns", "points"])
def test_columns_are_only_of_the_changes(draw, store, relays, drawn):
    state = state_of(relays)
    hours = lambda n: NOON - timedelta(hours=n)  # noqa: E731
    values = ((30, 1.0), (6, 0.0), (4, -1.0), (2, 1.0))
    asyncio.run(store.write([Point(state.id, hours(at), value) for at, value in values]))
    (one,) = draw({"lines": [line(state, drawn=drawn)]}, seconds=86400)["lines"]
    assert one["points"] == [[ms(hours(6)), 0.0], [ms(hours(2)), 1.0]]


def test_an_axis_says_what_its_lines_measure(draw, sensor, devices):
    other = devices.add("input", "test_sensor", name="Other")
    temperature, humidity = sensor.measurements[:2]
    lines = [line(temperature), line(other.measurements[0]), line(humidity)]
    assert [axis["of"] for axis in draw({"lines": lines})["axes"]] == [["Temperature"], ["Humidity"]]


def test_a_measurement_that_is_gone_is_counted(draw, sensor):
    gone = {"id": "x", "measurement": {"measurement": "gone"}}
    found = draw({"lines": [gone, line(sensor.measurements[0]), {"id": "y"}], "marks": [gone]})
    assert found["missing"] == 2 and len(found["lines"]) == 1 and found["marks"] == []


@pytest.mark.parametrize("seconds", [0, -5, 11 * 366 * 86400])
def test_a_time_that_cant_be_drawn_is_refused(draw, sensor, seconds):
    with pytest.raises(graphs.NotATime):
        draw({"lines": [line(sensor.measurements[0])]}, seconds=seconds)


@pytest.mark.parametrize(
    ("seconds", "width"), [(60, 50), (3600, 1000), (86400, 1000), (7 * 86400, 400), (3650 * 86400, 8000)]
)
def test_there_are_never_more_windows_than_the_graph_has_room_for(seconds, width):
    every = graphs.window(seconds, width)
    assert seconds / every <= max(graphs.WINDOWS[0], min(graphs.WINDOWS[1], width // 2))


def test_measurements_alike_are_told_apart_by_their_channel(registry, relays, sensor):
    units = registry.units
    named = [graphs.measures(units, relays, one) for one in relays.measurements]
    assert len(set(named)) == len(named)
    assert [graphs.measures(units, sensor, one) for one in sensor.measurements] == [
        "Temperature",
        "Air humidity",
        "Dew point",
    ]


@pytest.mark.parametrize("days", [30, 210, 365, 3650])
@pytest.mark.parametrize("cycle", [300, 600, 900, 3600])
def test_moments_dont_go_along_with_what_is_switched(days, cycle):
    """On for a fifth of each cycle: a few percent off, and no slow wave from always on to always off."""
    apart = graphs.moments_apart(days * 86400 // graphs.CHANGES_MOST)
    on = [(n * apart) % cycle < cycle / 5 for n in range(graphs.CHANGES_MOST)]
    parts = [sum(on[at : at + 50]) / 50 for at in range(0, len(on) - 50, 50)]
    assert all(abs(part - 0.2) < 0.08 for part in parts)
