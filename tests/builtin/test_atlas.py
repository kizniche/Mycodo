"""Atlas Scientific's boards, with the questions and answers of their datasheets."""

import pytest

from mycodo.builtin.inputs import _atlas, atlas_ph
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
