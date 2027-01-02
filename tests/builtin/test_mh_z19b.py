"""Winsen's MH-Z19B, with the commands of its datasheet (version 1.5)."""

import pytest

from mycodo.builtin.inputs import mh_z19b
from mycodo.module import ModuleError
from mycodo.module.testing import FakeContext, create

READ = bytes.fromhex("ff 01 86 00 00 00 00 00 79")
# 544 ppm
ANSWER = bytes.fromhex("ff 86 02 20 00 00 00 00 58")


def done(code):
    body = bytes([code, 1, 0, 0, 0, 0, 0])
    return b"\xff" + body + bytes([mh_z19b.checksum(body)])


SET = [done(0x79), done(0x99)]


def a_sensor(**options):
    context = FakeContext()
    port = context.bus.port()
    module = create(mh_z19b.MHZ19B, {"uart": {"device": "/dev/serial0"}, **options}, context)
    module.setup()
    return port, module


def test_it_is_set_once_and_then_read():
    port, module = a_sensor()
    assert port.baud == 9600
    port.replies = [*SET, ANSWER, ANSWER]
    assert module.measure() == {0: 544.0} and module.measure() == {0: 544.0}
    assert port.written == [
        bytes.fromhex("ff 01 79 00 00 00 00 00 86"),
        bytes.fromhex("ff 01 99 00 00 00 13 88 cb"),
        READ,
        READ,
    ]


@pytest.mark.parametrize(
    ("measure_range", "sent"),
    [("1000", "03 e8 7b"), ("2000", "07 d0 8f"), ("3000", "0b b8 a3"), ("10000", "27 10 2f")],
)
def test_the_settings_are_sent_as_mycodo_8_does(measure_range, sent):
    port, module = a_sensor(abc_enable=True, measure_range=measure_range)
    port.replies = [*SET, ANSWER]
    module.measure()
    assert port.written[0] == bytes.fromhex("ff 01 79 a0 00 00 00 00 e6")
    assert port.written[1] == bytes.fromhex("ff 01 99 00 00 00" + sent)


@pytest.mark.parametrize("answer", [b"", b"\xff\x79"])
def test_what_it_answers_to_its_settings_means_nothing(answer):
    port, module = a_sensor()
    port.replies = [answer, answer, ANSWER, ANSWER]
    assert module.measure() == {0: 544.0} and module.measure() == {0: 544.0}
    assert len(port.written) == 4


def test_without_an_answer_it_says_what_to_check_and_sends_the_settings_again():
    port, module = a_sensor()
    port.replies = [*SET, ANSWER, b"", *SET, ANSWER]
    module.measure()
    with pytest.raises(ModuleError, match=r"didn't answer\. Check that it has 5 volts"):
        module.measure()
    assert module.measure() == {0: 544.0}
    assert [sent[2] for sent in port.written] == [0x79, 0x99, 0x86, 0x86, 0x79, 0x99, 0x86]


@pytest.mark.parametrize(
    "answer",
    [ANSWER[:5], ANSWER[:-1] + b"\x10", b"\x00" + ANSWER[1:], done(0x99)],
    ids=["too short", "another checksum", "another beginning", "to another command"],
)
def test_an_answer_that_is_not_one_is_no_measurement(answer):
    port, module = a_sensor()
    port.replies = [*SET, answer]
    with pytest.raises(ModuleError, match="wasn't a valid one"):
        module.measure()


def test_the_calibrations():
    port, module = a_sensor()
    port.replies = [ANSWER, b"", ANSWER, done(0x88)]
    said = module.calibrate_zero_point()
    assert said.startswith("The sensor was told to calibrate to 400 ppm. It measured 544 ppm before")
    assert "to 2000 ppm" in module.calibrate_span_point(2000)
    assert port.written == [
        READ,
        bytes.fromhex("ff 01 87 00 00 00 00 00 78"),
        READ,
        bytes.fromhex("ff 01 88 07 d0 00 00 00 a0"),
    ]


def test_a_sensor_that_is_not_there_is_not_calibrated():
    port, module = a_sensor()
    with pytest.raises(ModuleError, match="didn't answer"):
        module.calibrate_zero_point()
    assert port.written == [READ]
