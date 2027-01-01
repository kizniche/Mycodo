"""The DS18B20, against the files of Linux's 1-Wire driver (w1_therm)."""

import pytest

from mycodo.builtin.inputs import ds18b20
from mycodo.module import ModuleError, SetupError
from mycodo.module.testing import FakeContext, create

ONE, OTHER, OLD = "28-0316a2795aee", "28-000005e2fdc3", "10-000802824e58"


@pytest.fixture
def bus(tmp_path, monkeypatch):
    """Connects a sensor, or changes what it gives."""
    devices = tmp_path / "devices"
    monkeypatch.setattr(ds18b20, "DEVICES", devices)

    def connect(name, text, raw="00 00 4b 46 7f ff 0c 10 f0", checked="YES"):
        (devices / name).mkdir(parents=True, exist_ok=True)
        (devices / name / "temperature").write_text(text)
        (devices / name / "w1_slave").write_text(f"{raw} : crc=f0 {checked}\n{raw} t=0\n")

    return connect


def sensor(**options):
    module = create(ds18b20.DS18B20, options, FakeContext())
    module.setup()
    return module


@pytest.mark.parametrize(("text", "value"), [("23062\n", 23.062), ("-10125\n", -10.125), ("0\n", 0.0)])
def test_the_only_sensor_needs_no_number(bus, text, value):
    bus(ONE, text)
    # The bus itself is listed with the sensors, and so is what isn't one
    bus("w1_bus_master1", "")
    bus("01-00000a1b2c3d", "")
    assert sensor().measure() == {0: value}


def test_one_of_several(bus):
    for name, text in ((ONE, "21000"), (OTHER, "4500"), (OLD, "-500")):
        bus(name, text)
    assert ds18b20.DS18B20.find("sensor") == [
        (OLD, f"{OLD} (DS18S20)"),
        (OTHER, f"{OTHER} (DS18B20)"),
        (ONE, f"{ONE} (DS18B20)"),
    ]
    assert sensor(sensor=f" {OTHER.upper()} ").measure() == {0: 4.5}
    with pytest.raises(SetupError, match="several sensors"):
        sensor()
    with pytest.raises(SetupError, match=f"28-ffff doesn't answer. These do: {OLD}"):
        sensor(sensor="28-ffff")


def test_without_1_wire_or_a_sensor(bus):
    assert ds18b20.DS18B20.find("sensor") == []
    with pytest.raises(SetupError, match="1-Wire isn't turned on"):
        sensor()
    bus("w1_bus_master1", "")
    with pytest.raises(SetupError, match="No sensor answers"):
        sensor()


def test_a_damaged_answer_is_asked_for_again(bus, monkeypatch):
    bus(ONE, "")
    module = sensor()
    with pytest.raises(ModuleError, match="twice in a row"):
        module.measure()
    answers = iter([None, 19.5])
    monkeypatch.setattr(module, "_read", lambda: next(answers))
    assert module.measure() == {0: 19.5}


def test_nothing_but_zeros_isnt_0_degrees(bus):
    module = None
    for answer in ({"raw": "00 00 00 00 00 00 00 00 00"}, {"checked": "NO"}):
        bus(ONE, "0\n", **answer)
        module = module or sensor()
        with pytest.raises(ModuleError, match="twice in a row"):
            module.measure()
    bus(ONE, "0\n")
    assert module.measure() == {0: 0.0}


def test_a_sensor_thats_gone_and_back(bus):
    bus(ONE, "20000")
    module = sensor()
    file = module.folder / "temperature"
    file.unlink()
    with pytest.raises(ModuleError, match="no longer on the 1-Wire bus"):
        module.measure()
    file.write_text("20500")
    assert module.measure() == {0: 20.5}


def test_85_degrees_only_counts_when_it_was_about_that_warm(bus):
    bus(ONE, "85000")
    module = sensor()
    for before in (None, "22000"):
        if before:
            bus(ONE, before)
            module.measure()
            bus(ONE, "85000")
        with pytest.raises(ModuleError, match="lost its power"):
            module.measure()
    bus(ONE, "84937")
    module.measure()
    bus(ONE, "85000")
    assert module.measure() == {0: 85.0}
