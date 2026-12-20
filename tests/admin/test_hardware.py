"""mycodo-admin hardware: Mycodo's lines in the firmware's config.txt, for PWM and a pin's level at boot."""

import pytest

from mycodo.admin import hardware
from mycodo.admin.cli import main
from mycodo.admin.system import AdminError

from .conftest import FakeSystem

# As Raspberry Pi OS writes it, ending inside a filter for one model, as many do
STOCK = """\
# For more options and information see http://rptl.io/configtxt
dtparam=i2c_arm=on
dtparam=audio=on

[cm4]
otg_mode=1
"""


@pytest.fixture
def system(tmp_path):
    system = FakeSystem(tmp_path)
    tree = tmp_path / "proc/device-tree"
    tree.mkdir(parents=True)
    (tree / "compatible").write_bytes(b"raspberrypi,4-compute-module\0brcm,bcm2711\0")
    firmware = tmp_path / "boot/firmware"
    firmware.mkdir(parents=True)
    (firmware / "config.txt").write_text(STOCK, encoding="utf-8")
    system.typed = []
    return system


def text(system):
    return (system.root / "boot/firmware/config.txt").read_text(encoding="utf-8")


def run(call, system, *given, **more):
    said = []
    call(system, *given, say=said.append, **more)
    return said


def test_pwm_on_a_pin_of_the_hardware_pwm_is_a_line_for_every_model(system):
    system.typed = [""]
    said = run(hardware.pwm, system, "gpio18")
    # Asked first, with the line, and said what to do afterwards
    assert system.asked == ["Change the file? [Y/n]"]
    assert said[:2] == [
        "To set up PWM on GPIO18, these lines go at the end of /boot/firmware/config.txt, for every model ([all]):",
        "  dtoverlay=pwm,pin=18,func=2",
    ]
    assert said[-2] == "Done. Restart the system for it to take effect: sudo reboot"
    # The analogue audio uses the same PWM
    assert "analogue audio" in said[-1]
    # After the [cm4] filter, so under [all]: the line counts for every model
    assert text(system) == STOCK + "\n[all]\n# Mycodo: PWM on GPIO18\ndtoverlay=pwm,pin=18,func=2\n"
    # The file as it was is kept beside it
    (copy,) = (system.root / "boot/firmware").glob("config.txt.before-mycodo-*")
    assert copy.read_text(encoding="utf-8") == STOCK
    assert any(line.startswith("The file as it was is kept: /boot/firmware/config.txt.before-mycodo-") for line in said)
    # Asked again, nothing changes
    assert run(hardware.pwm, system, "GPIO18") == [
        "PWM is set up for GPIO18 in /boot/firmware/config.txt already. It's there after the next restart."
    ]


def test_two_channels_are_one_line_and_one_channel_is_one_pin(system):
    system.typed = ["y", "yes"]
    run(hardware.pwm, system, "GPIO18")
    # The other channel: the two-channel overlay in place of the one-channel one
    said = run(hardware.pwm, system, "GPIO13")
    assert "  in place of: dtoverlay=pwm,pin=18,func=2" in said
    assert text(system).endswith("[all]\n# Mycodo: PWM on GPIO13\ndtoverlay=pwm-2chan,pin=18,func=2,pin2=13,func2=4\n")
    assert "dtoverlay=pwm,pin=18" not in text(system)
    # Channel 0 has a pin already: GPIO12 is the same channel
    with pytest.raises(AdminError, match="GPIO12 and GPIO18 are one PWM channel, and GPIO18 has it"):
        run(hardware.pwm, system, "GPIO12")


def test_software_pwm_on_any_other_pin(system):
    system.typed = ["", ""]
    run(hardware.pwm, system, "GPIO26")
    run(hardware.pwm, system, "GPIO5")
    assert text(system).count("[all]") == 2
    assert "dtoverlay=pwm-gpio,gpio=26\n" in text(system) and "dtoverlay=pwm-gpio,gpio=5\n" in text(system)


def test_taking_pwm_away(system):
    system.typed = ["", ""]
    run(hardware.pwm, system, "GPIO26")
    said = run(hardware.pwm, system, "GPIO26", remove=True)
    assert said[:2] == [
        "To take away PWM on GPIO26, these lines go from /boot/firmware/config.txt:",
        "  dtoverlay=pwm-gpio,gpio=26",
    ]
    # Mycodo's line goes with its mark. The [all] stays: it changes nothing.
    assert "pwm-gpio" not in text(system) and "# Mycodo: PWM on GPIO26" not in text(system)
    assert run(hardware.pwm, system, "GPIO26", remove=True) == [
        "Nothing in /boot/firmware/config.txt sets up PWM on GPIO26."
    ]
    # A line someone else wrote is made a comment, so it can be put back
    file = system.root / "boot/firmware/config.txt"
    file.write_text(STOCK + "dtoverlay=pwm,pin=19,func=2\n", encoding="utf-8")
    system.typed = [""]
    said = run(hardware.pwm, system, "GPIO19", remove=True)
    assert "  dtoverlay=pwm,pin=19,func=2 (not Mycodo's: it's made a comment)" in said
    assert text(system).endswith("# Mycodo: made a comment: #dtoverlay=pwm,pin=19,func=2\n")


def test_a_pins_level_at_boot(system):
    system.typed = ["", "", ""]
    said = run(hardware.pin, system, "GPIO17", "low")
    assert "  gpio=17=op,dl" in said and said[-1].startswith("The firmware sets it a few seconds after power comes")
    assert text(system).endswith("[all]\n# Mycodo: GPIO17 low at boot\ngpio=17=op,dl\n")
    # Another level takes the place of the one before
    run(hardware.pin, system, "GPIO17", "high")
    assert "gpio=17=op,dl" not in text(system) and text(system).endswith("gpio=17=op,dh\n")
    assert run(hardware.pin, system, "GPIO17", "high") == [
        "GPIO17 is set high at boot in /boot/firmware/config.txt already."
    ]
    run(hardware.pin, system, "GPIO17", "none")
    assert "gpio=17" not in text(system)
    # PWM and a level at boot don't go together, either way round
    run(hardware.pin, system, "GPIO5", "low", yes=True)
    with pytest.raises(AdminError, match="GPIO5 is set at boot by a gpio= line"):
        run(hardware.pwm, system, "GPIO5")
    system.typed = [""]
    run(hardware.pwm, system, "GPIO26")
    with pytest.raises(AdminError, match="GPIO26 is set up for PWM in /boot/firmware/config.txt"):
        run(hardware.pin, system, "GPIO26", "low")


def test_what_isnt_done(system, tmp_path):
    before = text(system)
    # An answer that isn't yes, and nobody to ask
    system.typed = ["n"]
    with pytest.raises(AdminError, match="Nothing was changed"):
        run(hardware.pwm, system, "GPIO18")
    system.typed = None
    with pytest.raises(AdminError, match="Nobody to ask: run it from a terminal, or with --yes"):
        run(hardware.pwm, system, "GPIO18")
    assert text(system) == before
    run(hardware.pwm, system, "GPIO18", yes=True)
    assert text(system) != before
    for name, said in (("GPIO40", "has no pin called GPIO40"), ("GPIO0", "GPIO0 is the system's")):
        with pytest.raises(AdminError, match=said):
            run(hardware.pwm, system, name, yes=True)
    with pytest.raises(AdminError, match='--boot is "high", "low" or "none"'):
        run(hardware.pin, system, "GPIO17", "on")
    system.root_user = False
    with pytest.raises(AdminError, match="only root may: run it with sudo"):
        run(hardware.pwm, system, "GPIO18")
    # A system Mycodo has no board file for, unless the settings name one
    system.root_user = True
    (tmp_path / "proc/device-tree/compatible").write_bytes(b"radxa,rock-5b\0")
    with pytest.raises(AdminError, match="Mycodo has no description of this board"):
        run(hardware.pwm, system, "GPIO18", yes=True)
    settings = tmp_path / "etc/mycodo/mycodo.toml"
    settings.parent.mkdir(parents=True)
    settings.write_text('[hardware]\nboard = "raspberry_pi_4"\n', encoding="utf-8")
    assert run(hardware.show, system)[0] == "Board: Raspberry Pi 4 (its description isn't tried on one yet)"
    settings.write_text('[hardware]\nboard = "pi4"\n', encoding="utf-8")
    with pytest.raises(AdminError, match="There's no board called pi4"):
        run(hardware.show, system)
    # No config.txt where the firmware reads it
    settings.unlink()
    (tmp_path / "proc/device-tree/compatible").write_bytes(b"raspberrypi,4-compute-module\0")
    (tmp_path / "boot/firmware/config.txt").unlink()
    with pytest.raises(AdminError, match="The firmware's config.txt isn't there"):
        run(hardware.pwm, system, "GPIO18", yes=True)


def test_an_older_systems_config_txt_and_what_show_says(system, tmp_path):
    (tmp_path / "boot/firmware/config.txt").unlink()
    (tmp_path / "boot/config.txt").write_text(STOCK + "dtoverlay=pwm-gpio,gpio=26\n", encoding="utf-8")
    system.typed = [""]
    run(hardware.pin, system, "GPIO17", "high")
    assert (tmp_path / "boot/config.txt").read_text(encoding="utf-8").endswith("gpio=17=op,dh\n")
    assert run(hardware.show, system) == [
        "Board: Raspberry Pi Compute Module 4",
        "GPIO26: PWM (dtoverlay=pwm-gpio,gpio=26, not Mycodo's)",
        "GPIO17: set at boot (gpio=17=op,dh, Mycodo's)",
    ]


def test_the_command(system, monkeypatch, capsys):
    from mycodo.admin import cli

    monkeypatch.setattr("mycodo.admin.system.System", lambda: system)
    assert main(["hardware", "pwm", "GPIO26", "--yes"]) == 0
    assert "dtoverlay=pwm-gpio,gpio=26" in text(system)
    assert main(["hardware", "pin", "GPIO17", "--boot", "low", "--yes"]) == 0
    assert main(["hardware", "show"]) == 0
    assert "GPIO17: set at boot" in capsys.readouterr().out
    assert main(["hardware", "pwm", "GPIO40", "--yes"]) == 1
    assert "mycodo-admin: Raspberry Pi Compute Module 4 has no pin called GPIO40" in capsys.readouterr().err
    assert cli is not None
