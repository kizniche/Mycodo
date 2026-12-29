"""The fan Input, against the files Linux has for a fan."""

import pytest

from mycodo.builtin.inputs import fan_speed
from mycodo.module import ModuleError, SetupError
from mycodo.module.testing import FakeContext, create


@pytest.fixture
def sensors(tmp_path, monkeypatch):
    monkeypatch.setattr(fan_speed, "SENSORS", tmp_path)
    monkeypatch.setattr(fan_speed, "SETTLED", 0)
    return tmp_path


def chip(sensors, place, name, **files):
    folder = sensors / f"hwmon{place}"
    folder.mkdir()
    for file, value in {"name": name, **files}.items():
        (folder / file).write_text(f"{value}\n")
    return folder


def pis_fan(sensors, rpm=3560, pwm=125):
    chip(sensors, 0, "cpu_thermal", temp1_input=65000)
    return chip(sensors, 2, "pwmfan", fan1_input=rpm, pwm1=pwm, pwm1_enable=1)


class Fan:
    def __init__(self, folder, state=None, **options):
        self.folder, self.context = folder, FakeContext(state=state)
        self.module = create(fan_speed.FanSpeed, options, self.context)
        self.module.setup()

    def at(self, rpm, pwm=None, times=1):
        """What's recorded and said once it was read this many times."""
        (self.folder / "fan1_input").write_text(f"{rpm}\n")
        if pwm is not None:
            (self.folder / "pwm1").write_text(f"{pwm}\n")
        for _ in range(times):
            values = self.module.measure()
        return values, self.context.problems[-1]


def test_what_a_fan_should_turn_at_is_learned_for_each_power(sensors):
    fan = Fan(pis_fan(sensors))
    # Nothing is known of it yet
    assert fan.at(3560, 125, times=4) == ({0: 3560, 2: 49.0}, "")
    assert fan.at(3560) == ({0: 3560, 1: 3560, 2: 49.0}, "")
    assert fan.at(5300, 175) == ({0: 5300, 2: 68.6}, "")
    assert fan.at(5300, times=4) == ({0: 5300, 1: 5300, 2: 68.6}, "")
    # Back at the other power, what was learned for it holds
    assert fan.at(3500, 125) == ({0: 3500, 1: 3560, 2: 49.0}, "")
    # And after a restart
    again = Fan(fan.folder, state=fan.context.state)
    assert again.at(3500) == ({0: 3500, 1: 3560, 2: 49.0}, "")


def test_a_fan_that_stands_still_is_an_error_until_it_turns(sensors):
    fan = Fan(pis_fan(sensors))
    values, said = fan.at(0, 255)
    assert values == {0: 0, 2: 100.0} and said == "The fan stands still, although it's told to run at 100 %"
    # It had a moment to begin turning first
    assert fan.context.slept == [1] * fan_speed.STARTS_WITHIN
    assert fan.at(6000) == ({0: 6000, 2: 100.0}, "")


def test_a_fan_thats_just_starting_isnt_one_that_stands_still(sensors, monkeypatch):
    fan = Fan(pis_fan(sensors, rpm=0, pwm=75))
    monkeypatch.setattr(fan.context, "sleep", lambda seconds: (fan.folder / "fan1_input").write_text("1900\n"))
    assert fan.at(0, 75) == ({0: 1900, 2: 29.4}, "")
    # Told to stop while it's looked at: right too
    monkeypatch.setattr(fan.context, "sleep", lambda seconds: (fan.folder / "pwm1").write_text("0\n"))
    assert fan.at(0, 75) == ({0: 0, 1: 0, 2: 0}, "")


def test_a_fan_thats_off_or_told_too_little_to_start_is_right(sensors):
    fan = Fan(pis_fan(sensors))
    assert fan.at(0, 0) == ({0: 0, 1: 0, 2: 0}, "")
    assert fan.at(0, 40) == ({0: 0, 2: 15.7}, "")
    assert fan.context.slept == []


def test_a_fan_that_became_slow_is_an_error_until_its_as_fast_again(sensors):
    fan = Fan(pis_fan(sensors))
    fan.at(3560, 125, times=5)
    # A little slower is no error, and isn't taken for how it should be
    assert fan.at(3000, times=10) == ({0: 3000, 1: 3560, 2: 49.0}, "")
    # One odd reading or two neither
    assert fan.at(1000, times=2)[1] == ""
    values, said = fan.at(2000, times=5)
    assert values[1] == 3560 and said == "The fan is too slow: 2000 rpm, and it should be about 3560"
    # At another power, where nothing says otherwise yet, it still is
    assert "too slow" in fan.at(3000, 175)[1]
    assert "too slow" in fan.at(0, 0)[1]
    assert fan.at(3500, 125, times=5)[1] == ""


def test_a_faster_speed_takes_the_place_of_the_one_that_was_learned(sensors):
    fan = Fan(pis_fan(sensors))
    # Learned while something was in its way
    fan.at(2000, 125, times=5)
    assert fan.at(3560, times=5)[0][1] == 3560
    assert "too slow" in fan.at(2000, times=5)[1]
    assert "learns" in fan.module.learn_again()
    assert fan.context.problems[-1] == "" and fan.context.state["learned"]["speeds"] == {}
    assert fan.at(2000, times=5) == ({0: 2000, 1: 2000, 2: 49.0}, "")


def test_a_slow_fan_isnt_learned_as_right_at_a_power_it_hasnt_had(sensors):
    fan = Fan(pis_fan(sensors))
    fan.at(3560, 125, times=5)
    assert "too slow" in fan.at(2000, times=5)[1]
    values, said = fan.at(3000, 175, times=9)
    assert "too slow" in said and 1 not in values
    # Nor after it stood still, or after a restart, where what was said holds until it's seen to be right
    assert "stands still" in fan.at(0)[1]
    again = Fan(fan.folder, state=fan.context.state)
    values, said = again.at(3000, times=9)
    assert "too slow" in said and 1 not in values
    assert again.at(3560, 125, times=5)[1] == ""
    assert again.at(5300, 175, times=5) == ({0: 5300, 1: 5300, 2: 68.6}, "")
    assert Fan(fan.folder, state=again.context.state).at(5300)[1] == ""


def test_a_slow_fan_is_right_again_at_any_power_thats_known(sensors):
    fan = Fan(pis_fan(sensors))
    fan.at(1500, 51, times=5)
    fan.at(3560, 125, times=5)
    assert "too slow" in fan.at(2000, times=5)[1]
    # Cleaned, and idling at 20 % since
    assert fan.at(1500, 51, times=5)[1] == ""


def test_what_was_said_of_a_slow_fan_doesnt_come_back_with_the_option(sensors):
    fan = Fan(pis_fan(sensors))
    fan.at(3560, 125, times=5)
    assert "too slow" in fan.at(2000, times=5)[1]
    off = Fan(fan.folder, state=fan.context.state, slow=0)
    assert off.at(2000)[1] == ""
    assert Fan(fan.folder, state=off.context.state).at(3560)[1] == ""


def test_a_speed_that_belongs_to_another_power_isnt_learned(sensors):
    fan = Fan(pis_fan(sensors))
    # Every second reading comes right after it ran at a higher power
    for rpm in (5300, 3560) * 6:
        assert 1 not in fan.at(rpm, 125)[0]
    assert fan.at(3560, times=4)[0][1] == 3560
    for rpm in (5300, 3560) * 6:
        assert fan.at(rpm)[0][1] == 3560
    # And one that was just told to run faster isn't a fan that's too slow
    for rpm in (2000, 3560) * 6:
        assert fan.at(rpm)[1] == ""


def test_a_speed_counts_once_the_fan_had_the_time_to_reach_it(sensors, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(fan_speed, "SETTLED", 20)
    monkeypatch.setattr(fan_speed.time, "monotonic", lambda: now[0])
    fan = Fan(pis_fan(sensors))

    def read(rpm, pwm, times=1, every=30):
        for _ in range(times):
            now[0] += every
            values = fan.at(rpm, pwm)[0]
        return 1 in values

    # The first tells when it began
    assert not read(3560, 125, times=5)
    assert read(3560, 125)
    assert not read(5300, 175, times=5) and read(5300, 175)
    # Off, and on at the same power again: from the beginning
    assert not read(1900, 75, times=5)
    fan.at(0, 0)
    assert not read(1900, 75) and read(1900, 75)
    # A power that moves a little each time is the same for that: 40.8 and 41.6 %, on two sides of an edge
    for pwm in (104, 106) * 6:
        read(3000, pwm)
    assert "40" in fan.module.learned and "42" in fan.module.learned


def test_a_little_less_of_a_low_power_is_no_fault(sensors):
    fan = Fan(chip(sensors, 0, "nct6775", fan1_input=300, pwm1=28))
    fan.at(330, 28, times=5)
    assert fan.at(240, 23, times=9)[1] == ""
    # One that turns at a low power has to, once that's known
    assert fan.at(0, 28)[1] == "The fan stands still, although it's told to run at 11 %"
    # At none, a mainboard can have it turn at its lowest: nothing is learned of that
    assert fan.at(200, 0, times=9) == ({0: 200, 1: 0, 2: 0}, "")
    assert fan.at(0, 0)[1] == ""


def test_only_a_fan_that_stands_still_when_its_set_so(sensors):
    fan = Fan(pis_fan(sensors), slow=0)
    fan.at(3560, 125, times=5)
    assert fan.at(300, times=5)[1] == ""
    assert "stands still" in fan.at(0)[1]


def test_a_reading_while_its_speed_still_changes_doesnt_count(sensors, monkeypatch):
    monkeypatch.setattr(fan_speed, "SETTLED", 1000)
    fan = Fan(pis_fan(sensors))
    assert 1 not in fan.at(3560, 125, times=10)[0]


def test_a_computer_with_several_fans(sensors):
    board = chip(
        sensors, 1, "nct6775", fan1_input=1180, fan2_input=0, fan3_input=900, pwm1=200, pwm2=128, fan3_label="Case"
    )
    with pytest.raises(SetupError) as asked:
        Fan(board)
    assert str(asked.value).endswith("nct6775 fan1 (1180 rpm), nct6775 fan2 (0 rpm), nct6775 fan3 (Case, 900 rpm)")
    with pytest.raises(SetupError, match="No fan called 'fan9'. There are: nct6775 fan1"):
        Fan(board, fan="fan9")
    assert Fan(board, fan="nct6775 fan1").module.measure() == {0: 1180, 2: 78.4}
    # Another control drives it than the one with its number
    assert Fan(board, fan="nct6775 fan1", power="pwm2").module.measure() == {0: 1180, 2: 50.2}
    with pytest.raises(SetupError, match="There's no pwm7 beside this fan. There are: pwm1, pwm2"):
        Fan(board, fan="nct6775 fan1", power="pwm7")


def test_two_chips_of_one_kind_are_told_apart_by_where_they_are(sensors, monkeypatch):
    chip(sensors, 0, "amdgpu", fan1_input=700)
    assert [fan.name for fan in fan_speed._fans()] == ["amdgpu fan1"]
    chip(sensors, 1, "amdgpu", fan1_input=900)
    # Both, since which of them is found first can be another at the next start
    assert [fan.name for fan in fan_speed._fans()] == ["amdgpu hwmon0 fan1", "amdgpu hwmon1 fan1"]
    where = type(sensors)
    resolves = where.resolve
    for place, card in ((0, "0000:03:00.0"), (1, "0000:0a:00.0")):
        (sensors / f"hwmon{place}" / "device").mkdir()
        (sensors / f"hwmon{place}" / "device" / "card").write_text(card)
    monkeypatch.setattr(
        where,
        "resolve",
        lambda path, *given: where((path / "card").read_text()) if (path / "card").exists() else resolves(path, *given),
    )
    assert {fan.name for fan in fan_speed._fans()} == {"amdgpu 0000:03:00.0 fan1", "amdgpu 0000:0a:00.0 fan1"}


def test_a_fan_whose_power_isnt_known_is_only_seen_to_stand_still(sensors):
    fan = Fan(chip(sensors, 0, "it87", fan1_input=900))
    assert fan.at(900, times=9) == ({0: 900}, "")
    assert fan.at(400, times=9) == ({0: 400}, "")
    assert fan.at(0) == ({0: 0}, "The fan stands still")
    assert fan.at(900) == ({0: 900}, "")
    # A control with its number that isn't its own
    (fan.folder / "pwm1").write_text("255\n")
    assert Fan(fan.folder, power="none").at(900) == ({0: 900}, "")


def test_a_fan_that_may_stand_still(sensors):
    fan = Fan(pis_fan(sensors), may_stop=True)
    assert fan.at(0, 255) == ({0: 0, 2: 100.0}, "")
    assert fan.context.slept == []


def test_a_fan_that_isnt_controlled(sensors):
    # Off on a PWM pin, at full speed on a mainboard
    pi = pis_fan(sensors, rpm=0)
    (pi / "pwm1_enable").write_text("0\n")
    assert Fan(pi).module.measure() == {0: 0, 1: 0, 2: 0}
    (pi / "name").write_text("nct6775\n")
    (pi / "fan1_input").write_text("1500\n")
    assert Fan(pi).module.measure() == {0: 1500, 2: 100.0}


def test_a_fan_that_reports_a_fault(sensors):
    fan = Fan(pis_fan(sensors))
    (fan.folder / "fan1_fault").write_text("1\n")
    assert fan.at(3560, 125)[1] == "The fan reports a fault"
    (fan.folder / "fan1_fault").write_text("0\n")
    assert fan.at(3560, 125)[1] == ""


def test_a_computer_whose_fan_doesnt_say_how_fast_it_turns(sensors):
    # As a fan without the wire for it: it's controlled and not read
    chip(sensors, 3, "pwmfan", pwm1=125, pwm1_enable=1)
    with pytest.raises(SetupError, match="No fan of this computer says how fast it turns"):
        create(fan_speed.FanSpeed, {}, FakeContext()).setup()


def test_a_fan_thats_gone_is_a_failed_read(sensors):
    fan = Fan(pis_fan(sensors))
    (fan.folder / "fan1_input").unlink()
    with pytest.raises(ModuleError, match="didn't say how fast the fan turns"):
        fan.module.measure()
