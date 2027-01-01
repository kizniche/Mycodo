"""Atlas Scientific's boards, with the questions and answers of their datasheets."""

from types import SimpleNamespace

import pytest

from mycodo.builtin.inputs import (
    _atlas,
    atlas_co2,
    atlas_do,
    atlas_ec,
    atlas_flow,
    atlas_humidity,
    atlas_o2,
    atlas_orp,
    atlas_ph,
    atlas_pressure,
    atlas_pt1000,
    atlas_rgb,
)
from mycodo.builtin.outputs import pump_atlas_ezo_pmp as pump
from mycodo.daemon.trying import same_hardware
from mycodo.module import ModuleError, NoAnswer, SetupError
from mycodo.module.testing import FakeContext, create

WATER = "0c9f0a6e-5b0d-4f57-8f65-0e6f0c6a2b11"
WORKING, NOTHING = bytes([254]) + bytes(39), bytes([255]) * 40


def says(text=""):
    """An answer as it's read: whether it worked, the text, and zeros up to the end."""
    return (b"\x01" + text.encode()).ljust(40, b"\x00")


@pytest.fixture(autouse=True)
def waited(monkeypatch):
    times = []
    monkeypatch.setattr(_atlas.time, "sleep", times.append)
    return times


def a_ph(context=None, **options):
    context = context or FakeContext()
    board = context.bus.device(0x63)
    board.replies = [says("?i,pH,1.98")]
    module = create(atlas_ph.AtlasPH, options, context)
    module.setup()
    board.written.clear()
    return board, module


def test_the_ph_is_read(waited):
    board, module = a_ph()
    waited.clear()
    board.replies = [says("9.560")]
    assert module.measure() == {0: 9.56}
    assert board.written == [b"R"] and waited == [0.9]
    # Still working after its time, and a Raspberry Pi's set highest bits
    waited.clear()
    board.replies = [WORKING, bytes([1, *(ord(one) | 0x80 for one in "4.01")]).ljust(40, b"\x00")]
    assert module.measure() == {0: 4.01} and waited == [0.9, 0.3]


def test_a_board_thats_another_or_none():
    for answer, error in ((says("?i,EC,2.10"), "isn't for pH"), (b"\x00" * 40, "isn't an answer")):
        context = FakeContext()
        context.bus.device(0x63).replies = [answer]
        with pytest.raises(ModuleError, match=error):
            create(atlas_ph.AtlasPH, {}, context).setup()
    assert issubclass(SetupError, ModuleError)


@pytest.mark.parametrize(
    ("answers", "error"),
    [
        ([WORKING] * 5, "gave no answer to R"),
        ([NOTHING], "gave no answer to R"),
        ([b"\x02" + bytes(39)], "doesn't take the command R"),
        ([says("check probe")], "'check probe', which isn't a value"),
    ],
)
def test_no_value(answers, error):
    board, module = a_ph()
    board.replies = list(answers)
    with pytest.raises(ModuleError, match=error):
        module.measure()


def test_the_temperature_compensation(monkeypatch):
    context = FakeContext(latest={WATER: 19.5})
    board, module = a_ph(context, temperature_comp_meas={"measurement": WATER})
    said = []
    monkeypatch.setattr(module, "problem", said.append)
    board.replies = [says(), says("8.91")]
    assert module.measure() == {0: 8.91}
    assert board.written == [b"T,19.50", b"R"] and said == [""]
    # Without a recent one it measures on, and says so
    board.written.clear()
    context.latest_values.clear()
    board.replies = [says("8.82")]
    assert module.measure() == {0: 8.82}
    assert board.written == [b"R"] and "no recent temperature" in said[-1]


def test_calibration():
    board, module = a_ph()
    board.replies = [says(), says("?T,24.00")]
    assert module.compensation_temp_set(24) == "The board goes by 24.00 °C"
    board.replies = [says(), says("?Cal,0"), says("?Slope,100.0,100.0")]
    assert module.clear_calibrate().startswith("Not calibrated")
    board.written.clear()
    for number, (command, ph) in enumerate(
        ((module.mid_calibrate, 7), (module.low_calibrate, 4), (module.high_calibrate, 10)), 1
    ):
        board.replies = [says(), says(f"?Cal,{number}"), says("?Slope,99.7,100.3,-0.89")]
        told = command(ph)
    assert [sent for sent in board.written if b"?" not in sent] == [b"Cal,mid,7.00", b"Cal,low,4.00", b"Cal,high,10.00"]
    assert told == (
        "Calibrated at 3 points. Slope compared to an ideal probe: acid 99.7 %, base 100.3 %, "
        "zero point off by -0.89 mV"
    )


def test_a_calibration_is_exported_and_imported():
    board, module = a_ph()
    parts = ["59 6F 75", "65 20 61", "6F 6C 20"]
    board.replies = [*map(says, parts), says("*DONE")]
    exported = module.calibration_export()
    assert exported == ",".join(parts)
    board.written.clear()
    # It restarts with the last one, and may be gone already when it's read
    for last in (says("*Pending"), NoAnswer("restarting")):
        board.replies = [says(), says(), last, says("?Cal,3"), says("?Slope,99.7,100.3")]
        assert module.calibration_import(exported).startswith("Imported. Calibrated at 3 points")
    assert board.written[:3] == [f"Import,{part}".encode() for part in parts]
    with pytest.raises(ModuleError, match="isn't an exported calibration"):
        module.calibration_import("596F75")


def test_another_address():
    offered = next(option for option in atlas_ph.MODULE["options"] if option["id"] == "i2c")["addresses"]
    assert "0x63" in offered and "0x64" in offered
    board, module = a_ph()
    assert "0x64 now" in module.set_i2c_address("0x64")
    assert board.written == [b"I2C,100"]
    with pytest.raises(ModuleError, match="from 0x08 to 0x77"):
        module.set_i2c_address("0x7F")


def an_ec(recorded, on):
    context = FakeContext(measurements=dict.fromkeys(recorded))
    board = context.bus.device(0x64)
    changes = len(set(recorded) ^ {atlas_ec.AtlasEC.gives[name] for name in on})
    board.replies = [says("?i,EC,2.16"), says(",".join(["?,O", *on])), *[says()] * changes]
    module = create(atlas_ec.AtlasEC, {}, context)
    module.setup()
    return board, module


def test_the_ec_board_gives_the_recorded_values():
    board, module = an_ec([0, 1, 2, 3], ["EC"])
    assert board.written == [b"i", b"O,?", b"O,TDS,1", b"O,S,1", b"O,SG,1"]
    board.replies = [says("1413,763,0.70,1.000")]
    assert module.measure() == {0: 1413.0, 1: 763.0, 2: 0.7, 3: 1.0}
    # One that isn't recorded is turned off, so that each value is taken for what it is
    board, module = an_ec([0, 2], ["EC", "TDS", "S"])
    assert board.written[2:] == [b"O,TDS,0"]
    board.replies = [says("1413,0.70")]
    assert module.measure() == {0: 1413.0, 2: 0.7}
    for answer in ("no output", "1413", "1413,763,0.70"):
        board.replies = [says(answer)]
        with pytest.raises(ModuleError, match="not with 2 values"):
            module.measure()


def test_the_ec_board_is_calibrated():
    board, module = an_ec([0], ["EC"])
    board.written.clear()
    for command, values in (("dry", []), ("single", [84]), ("low", [12880]), ("high", [1234567.5])):
        board.replies = [says(), says("?CAL,2")]
        assert getattr(module, f"{command}_calibrate")(*values) == "Calibrated at 2 points"
    assert [sent for sent in board.written if sent != b"Cal,?"] == [
        *[b"Cal,dry", b"Cal,84"],
        *[b"Cal,low,12880", b"Cal,high,1234567.5"],
    ]


def test_the_pt1000():
    context = FakeContext()
    board = context.bus.device(0x66)
    board.replies = [says("?i,RTD,2.01"), says()]
    module = create(atlas_pt1000.AtlasPT1000, {}, context)
    module.setup()
    assert board.written == [b"i", b"S,c"]
    board.replies = [says("25.104"), says("-1023.000")]
    assert module.measure() == {0: 25.104}
    with pytest.raises(ModuleError, match="no probe"):
        module.measure()
    board.replies = [says(), says("?Cal,1"), says(), says("?Cal,0")]
    assert module.calibrate_temp(99.5) == "Calibrated" and module.calibrate_temp_clear() == "Not calibrated"
    assert board.written[-4:] == [b"Cal,99.50", b"Cal,?", b"Cal,clear", b"Cal,?"]


def over_serial(module):
    """A board on the serial port of a USB adapter."""
    context = FakeContext(measurements={0: None})
    port = context.bus.port("/dev/ttyUSB0")
    options = {"connection": "uart", "uart": {"device": "/dev/ttyUSB0"}}
    return port, create(module, options, context)


@pytest.fixture
def clock(monkeypatch):
    """Time that only goes on by what's waited for: half a second with each look at it."""
    now = iter(range(100_000))
    monkeypatch.setattr(_atlas.time, "monotonic", lambda: float(next(now)) / 2)


def test_a_board_over_serial(clock):
    port, module = over_serial(atlas_ph.AtlasPH)
    # Woken by the first command, which it doesn't carry out. It still measures by itself then
    port.replies = [b"*WA\r", *[b""] * 5, b"*OK\r", b"7.001\r", b"*OK\r", b"?i,pH,1.98\r", b"*OK\r"]
    module.setup()
    assert port.baud == 9600
    assert port.written == [b"C,0\r", b"*OK,1\r", b"C,0\r", b"i\r"] and port.cleared == 4
    port.replies = [b"9.560\r", b"*OK\r"]
    assert module.measure() == {0: 9.56} and port.written[-1] == b"R\r"
    port.replies = [b"*ER\r"]
    with pytest.raises(ModuleError, match="doesn't take the command R"):
        module.measure()
    port.replies = []
    with pytest.raises(ModuleError, match="gave no answer to R. Check the port"):
        module.measure()


def test_a_calibration_over_serial(clock):
    port, module = over_serial(atlas_ph.AtlasPH)
    port.replies = [b"*OK\r"] * 3 + [b"?i,pH,1.98\r", b"*OK\r"]
    module.setup()
    port.replies = [b"59 6F\r", b"*OK\r", b"6F 6C\r", b"*OK\r", b"*DONE\r", b"*OK\r"]
    assert module.calibration_export() == "59 6F,6F 6C" and not port.replies
    # It restarts with the last part, and doesn't say that it took it
    port.replies = [b"*OK\r", b"*RE\r", *[b""] * 5, b"?Cal,2\r", b"*OK\r", b"?Slope,99.7,100.3\r", b"*OK\r"]
    assert module.calibration_import("59 6F,6F 6C").startswith("Imported. Calibrated at 2 points")
    # Switched to I2C: it restarts, and nothing is waited for
    assert "Select I2C" in module.set_i2c_address("0x64")
    assert port.written[-1] == b"I2C,100\r"


def test_two_boards_on_usb_dont_share_an_i2c_address():
    module = SimpleNamespace(options=atlas_ph.MODULE["options"])

    def device(connection, port):
        i2c = {"bus": 1, "address": "0x63"}
        return SimpleNamespace(options={"connection": connection, "i2c": i2c, "uart": {"device": port, "baud": 9600}})

    first, second = device("uart", "/dev/ttyUSB0"), device("uart", "/dev/ttyUSB1")
    assert not same_hardware(module, first, module, second) and same_hardware(module, first, module, first)
    assert same_hardware(module, device("i2c", "/dev/ttyUSB0"), module, device("i2c", "/dev/ttyUSB1"))


def set_up(module, address, answers, recorded=(0,), **options):
    """A board that answered its questions of the setup, and the input."""
    context = FakeContext(measurements=dict.fromkeys(recorded), latest=options.pop("latest", {}))
    board = context.bus.device(address)
    board.replies = [says(answer) for answer in answers]
    made = create(module, options, context)
    made.setup()
    assert not board.replies
    return board, made


def test_the_co2_waits_until_its_warm(waited):
    board, module = set_up(atlas_co2.AtlasCO2, 0x69, ["?i,CO2,1.0", ""])
    assert board.written == [b"i", b"O,t,0"]
    waited.clear()
    board.replies = [says("*warm"), says("604")]
    assert module.measure() == {0: 604.0} and atlas_co2.WARM_UP in waited
    board.replies = [says(), says("?Cal,3"), says(), says("?Cal,0")]
    assert module.calibrate_high(3000) == "Your calibration of the zero and the high point is used"
    assert module.clear_calibrate() == "The factory's calibration is used" and b"Cal,3000" in board.written


def test_the_humidity_with_what_comes_with_it():
    # It gives the humidity first, and names the dew point
    answers = ["?i,HUM,1.0", "?,O,HUM", "", "", ""]
    board, module = set_up(atlas_humidity.AtlasHumidity, 0x6F, answers, (0, 1, 2), led="measure")
    assert board.written == [b"i", b"O,?", b"O,T,1", b"O,Dew,1", b"L,0"]
    board.written.clear()
    board.replies = [says(), says("43.70,24.57,Dew,11.60"), says()]
    assert module.measure() == {0: 24.57, 1: 43.7, 2: 11.6} and board.written == [b"L,1", b"R", b"L,0"]
    # What's needed is turned on before the rest is turned off
    board, module = set_up(atlas_humidity.AtlasHumidity, 0x6F, ["?i,HUM,1.0", "?,O,HUM,Dew", "", "", "", ""], (0,))
    assert board.written == [b"i", b"O,?", b"O,T,1", b"O,HUM,0", b"O,Dew,0", b"L,1"]
    board.replies = [says("24.57")]
    assert module.measure() == {0: 24.57}


def test_dissolved_oxygen():
    options = {"temperature_comp_meas": {"measurement": WATER}, "latest": {WATER: 18.5}}
    board, module = set_up(atlas_do.AtlasDO, 0x61, ["?i,D.O.,1.98", "?,O,%,mg", ""], **options)
    assert board.written[2:] == [b"O,%,0"]
    board.replies = [says(), says("7.82")]
    assert module.measure() == {0: 7.82} and board.written[-2:] == [b"T,18.50", b"R"]
    board.replies = [says(), says("?Cal,1"), says(), says("?Cal,2")]
    assert module.calibrate_air() == "Calibrated at 1 point" and module.calibrate_0mg() == "Calibrated at 2 points"
    assert board.written[-4:] == [b"Cal", b"Cal,?", b"Cal,0", b"Cal,?"]


def test_oxygen_gas():
    answers = ["?i,O2,1.0", "?,O,%", "", "", "", ""]
    board, module = set_up(atlas_o2.AtlasO2, 0x6C, answers, temp_comp_c=22)
    assert board.written == [b"i", b"O,?", b"O,PPT,1", b"O,%,0", b"L,1", b"T,22.00"]
    board.replies = [says("209.5"), says(), says("?Cal,1")]
    assert module.measure() == {0: 209.5}
    assert module.calibrate_high(20.95) == "Calibrated at 1 point" and board.written[-2] == b"Cal,20.95"


def test_orp_and_pressure():
    board, module = set_up(atlas_orp.AtlasORP, 0x62, ["?i,ORP,1.97"])
    board.replies = [says("-209.6"), says(), says("?Cal,1")]
    assert module.measure() == {0: -209.6} and module.calibrate_mv(225) == "Calibrated"
    assert board.written == [b"i", b"R", b"Cal,225", b"Cal,?"]
    board, module = set_up(atlas_pressure.AtlasPressure, 0x6A, ["?i,PRS,1.0", "", ""], led="off")
    assert board.written == [b"i", b"L,0", b"U,psi"]
    board.replies = [says("12.345")]
    assert module.measure() == {0: 12.345}


def test_the_flow_of_atlas_own_meter():
    answers = ["?i,FLO,2.00", "?O,TV", "", "", "", ""]
    board, module = set_up(atlas_flow.AtlasFlow, 0x68, answers, (0, 1), flow_rate_unit="h")
    assert board.written == [b"i", b"O,?", b"O,FR,1", b"Set,3/8", b"Frp,h", b"CF,1"]
    board.replies = [says("101.34,90"), says()]
    # Recorded in liters per minute
    assert module.measure() == {0: 101.34, 1: 1.5}
    assert "is 0" in module.clear_total_volume() and board.written[-1] == b"Clear"


def test_the_flow_of_another_meter():
    options = {"flow_meter_type": "non-atlas", "custom_k_values": "0.1,13; 0.25,41;", "internal_resistor": "-10"}
    answers = ["?i,FLO,2.00", "?O,TV,FR", "", *[""] * 7]
    board, module = set_up(atlas_flow.AtlasFlow, 0x68, answers, (1,), **options)
    sent = [b"K,clear", b"K,0.1,13", b"K,0.25,41", b"Vp,m", b"Frp,m", b"CF,1", b"P,-10"]
    assert board.written[2:] == [b"O,TV,0", *sent]
    for wrong in ("", "5", "a,1", "1,0", ";".join(["1,1"] * 17)):
        with pytest.raises(SetupError):
            atlas_flow._pairs(wrong)


def test_the_color():
    answers = ["?i,RGB,2.1", "?,O,RGB", "", "", "", ""]
    board, module = set_up(atlas_rgb.AtlasColor, 0x70, answers, range(7))
    assert board.written[2:] == [b"O,LUX,1", b"O,CIE,1", b"L,30,T", b"G,1.00"]
    board.replies = [says("0,104,255,Lux,800,xyY,0.373,0.463,414"), says()]
    assert module.measure() == {0: 0, 1: 104, 2: 255, 6: 800, 3: 0.373, 4: 0.463, 5: 414}
    assert module.calibrate() == "Calibrated"
    # Only the light, and then only one of the colors
    answers = ["?i,RGB,2.1", "?,O,RGB,LUX", "", "", ""]
    board, module = set_up(atlas_rgb.AtlasColor, 0x70, answers, (6,), led_only_while_reading=False)
    assert board.written[2:4] == [b"O,RGB,0", b"L,30"]
    board.replies = [says("Lux,200"), says("1,2")]
    assert module.measure() == {6: 200}
    with pytest.raises(ModuleError, match="isn't a color"):
        module.measure()


def test_the_pump_gives_a_volume():
    board, module = set_up(pump.AtlasPump, 0x67, ["?i,PMP,1.1"])
    board.written.clear()
    # Given, and how far it is: at it, done, running without an end
    board.replies = [says(), says("?D,10.00,1"), says("?D,10.00,0"), says(), says("?D,*,1"), says("*DONE,10.15")]
    module.set(0, "on", 10)
    assert module.get(0) == 10 and module.get(0) is False
    module.set(0, "on", None, 5)
    assert module.get(0) is True
    module.set(0, "off", 0)
    assert board.written == [b"D,10.00", b"D,?", b"D,?", b"D,*", b"D,?", b"X"]
    with pytest.raises(ModuleError, match="less than 0.5 mL"):
        module.set(0, "on", 0.2)


def test_the_pump_at_a_rate_and_its_calibration():
    board, module = set_up(pump.AtlasPump, 0x67, ["?i,PMP,1.1"], flow_mode="specify_flow_rate", flow_rate=20)
    board.replies = [says()] * 3 + [says(), says("?Cal,1"), says(), says("?Cal,0")]
    module.set(0, "on", 50)
    # The other way
    module.set(0, "on", -5)
    assert board.written[1:] == [b"D,50.00,2.50", b"D,-5.00,0.25"]
    assert "gives 10 mL" in module.dispense_ml(10) and module.calibrate_ml(9.6) == "Calibrated for a volume"
    assert module.clear_calibrate() == "Not calibrated" and b"Cal,9.60" in board.written


def test_the_pump_over_serial_says_when_its_done(clock):
    context = FakeContext()
    port = context.bus.port("/dev/ttyUSB0")
    port.replies = [b"*OK\r"] * 3 + [b"?i,PMP,1.1\r", b"*OK\r"]
    options = {"connection": "uart", "uart": {"device": "/dev/ttyUSB0"}}
    module = create(pump.AtlasPump, options, context)
    module.setup()
    # By itself while it's asked something else, which isn't the answer to that
    port.replies = [b"*DONE,10.00\r", b"?D,10.00,0\r", b"*OK\r", b"*DONE,4.10\r"]
    assert module.get(0) is False
    module.set(0, "off")
    assert port.written[-1] == b"X\r" and not port.replies


def test_the_co2_waits_until_its_warm_over_serial(clock, waited):
    context = FakeContext()
    port = context.bus.port("/dev/ttyUSB0")
    port.replies = [b"*OK\r"] * 3 + [b"?i,CO2,1.0\r", b"*OK\r", b"*OK\r"]
    options = {"connection": "uart", "uart": {"device": "/dev/ttyUSB0"}}
    module = create(atlas_co2.AtlasCO2, options, context)
    module.setup()
    port.replies = [b"*warm\r", b"*OK\r", b"604\r", b"*OK\r"]
    assert module.measure() == {0: 604.0} and atlas_co2.WARM_UP in waited
