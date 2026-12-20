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
    # Under the one [all] that's there already, with a mark that names both pins
    assert text(system).endswith(
        "[all]\n# Mycodo: PWM on GPIO18, GPIO13\ndtoverlay=pwm-2chan,pin=18,func=2,pin2=13,func2=4\n"
    )
    assert "dtoverlay=pwm,pin=18" not in text(system) and text(system).count("[all]") == 1
    # Channel 0 has a pin already: GPIO12 is the same channel
    with pytest.raises(AdminError, match="GPIO12 and GPIO18 are one PWM channel, and GPIO18 has it"):
        run(hardware.pwm, system, "GPIO12")


def test_software_pwm_on_any_other_pin(system):
    system.typed = ["", ""]
    run(hardware.pwm, system, "GPIO26")
    run(hardware.pwm, system, "GPIO5")
    # One [all] for both: the file doesn't collect them
    assert text(system).count("[all]") == 1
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
        "Nothing in /boot/firmware/config.txt that's read on this board sets up PWM on GPIO26."
    ]
    # A line someone else wrote is made a comment, so it can be put back
    file = system.root / "boot/firmware/config.txt"
    file.write_text(STOCK + "dtoverlay=pwm,pin=19,func=2\n", encoding="utf-8")
    system.typed = [""]
    said = run(hardware.pwm, system, "GPIO19", remove=True)
    assert "  dtoverlay=pwm,pin=19,func=2 (not Mycodo's: it's made a comment)" in said
    assert text(system).endswith(f"{hardware.COMMENTED}\n#dtoverlay=pwm,pin=19,func=2\n")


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


def test_one_pin_of_a_two_channel_line_goes_and_the_other_keeps_its_pwm(system):
    file = system.root / "boot/firmware/config.txt"
    file.write_text(STOCK + "[all]\ndtoverlay=pwm-2chan,pin=18,func=2,pin2=13,func2=4\n", encoding="utf-8")
    system.typed = [""]
    said = run(hardware.pwm, system, "GPIO18", remove=True)
    assert "  and this goes at the end, for the other pins it was about: dtoverlay=pwm,pin=13,func=4" in said
    assert text(system).endswith(
        f"{hardware.COMMENTED}\n#dtoverlay=pwm-2chan,pin=18,func=2,pin2=13,func2=4\n"
        "# Mycodo: PWM on GPIO13\ndtoverlay=pwm,pin=13,func=4\n"
    )
    # A pin of a gpio= line about several: the others keep what it sets them to
    file.write_text(STOCK + "[all]\ngpio=17-18,20=op,dh\n", encoding="utf-8")
    system.typed = [""]
    run(hardware.pin, system, "GPIO17", "none")
    assert text(system).endswith("#gpio=17-18,20=op,dh\n# Mycodo: kept for GPIO18, GPIO20\ngpio=18,20=op,dh\n")
    # And a range is seen as setting each pin in it
    with pytest.raises(AdminError, match="GPIO20 is set at boot by a gpio= line"):
        run(hardware.pwm, system, "GPIO20", yes=True)


def test_a_line_made_a_comment_is_not_taken_for_mycodos(system):
    file = system.root / "boot/firmware/config.txt"
    file.write_text(STOCK + "[all]\ndtoverlay=pwm,pin=18,func=2\ndtoverlay=pwm-gpio,gpio=26\n", encoding="utf-8")
    system.typed = ["", ""]
    run(hardware.pwm, system, "GPIO18", remove=True)
    run(hardware.pwm, system, "GPIO26", remove=True)
    # Both are comments, each under its note, and both can be put back
    assert text(system).endswith(
        f"{hardware.COMMENTED}\n#dtoverlay=pwm,pin=18,func=2\n{hardware.COMMENTED}\n#dtoverlay=pwm-gpio,gpio=26\n"
    )


def test_a_line_under_a_filter_this_board_doesnt_read_doesnt_count(system):
    file = system.root / "boot/firmware/config.txt"
    # Filters of different kinds combine: [all] between them, so the second is under the screen only
    others = "[pi5]\ndtoverlay=pwm,pin=18,func=2\n[all]\n[EDID=VSC-TD2220]\ngpio=17=op,dh\n"
    file.write_text(STOCK + others, encoding="utf-8")
    assert run(hardware.show, system)[1:] == [
        "GPIO18: PWM (dtoverlay=pwm,pin=18,func=2, not Mycodo's, under [pi5]: not read on this board)",
        "GPIO17: set at boot (gpio=17=op,dh, not Mycodo's, under [EDID=VSC-TD2220]: read only when that's so)",
    ]
    # Not set up for this board: it's added for every model, and the [pi5] line is left alone
    system.typed = [""]
    said = run(hardware.pwm, system, "GPIO18")
    assert said[0].startswith("Left as it is, under [pi5]: a line about GPIO18")
    assert text(system).endswith(others + "\n[all]\n# Mycodo: PWM on GPIO18\ndtoverlay=pwm,pin=18,func=2\n")
    # The CM4 reads [pi4] and [cm4]
    file.write_text(
        STOCK + "dtoverlay=pwm-gpio,gpio=26\n[pi4]\ndtoverlay=pwm-gpio,gpio=5\n[none]\ndtoverlay=pwm-gpio,gpio=6\n",
        encoding="utf-8",
    )
    shown = run(hardware.show, system)
    assert "GPIO26: PWM (dtoverlay=pwm-gpio,gpio=26, not Mycodo's)" in shown
    assert "GPIO5: PWM (dtoverlay=pwm-gpio,gpio=5, not Mycodo's)" in shown
    assert any(line.startswith("GPIO6: PWM") and "not read on this board" in line for line in shown)


def test_the_overlays_own_parameters_on_lines_of_their_own(system):
    file = system.root / "boot/firmware/config.txt"
    file.write_text(STOCK + "[all]\ndtoverlay=pwm\ndtparam=pin=12\ndtparam=func=4\n", encoding="utf-8")
    assert run(hardware.show, system)[1] == "GPIO12: PWM (dtoverlay=pwm, not Mycodo's)"
    system.typed = [""]
    run(hardware.pwm, system, "GPIO12", remove=True)
    assert text(system).endswith(f"{hardware.COMMENTED}\n#dtoverlay=pwm\n#dtparam=pin=12\n#dtparam=func=4\n")


def test_the_systems_own_dtparam_lines_below_an_overlay_stay(system):
    file = system.root / "boot/firmware/config.txt"
    file.write_text(
        STOCK + "[all]\ndtoverlay=pwm\ndtparam=pin=12\ndtparam=audio=on\ndtparam=func=4\ndtparam=i2c_arm=on\n",
        encoding="utf-8",
    )
    # The overlay's own parameters are read up to the first line that isn't one of them
    assert run(hardware.show, system)[1] == "GPIO12: PWM (dtoverlay=pwm, not Mycodo's)"
    system.typed = [""]
    run(hardware.pwm, system, "GPIO12", remove=True)
    assert text(system).endswith(
        f"{hardware.COMMENTED}\n#dtoverlay=pwm\n#dtparam=pin=12\ndtparam=audio=on\ndtparam=func=4\ndtparam=i2c_arm=on\n"
    )
    # A line with both kinds stays, and show says to look at it
    file.write_text(STOCK + "[all]\ndtoverlay=pwm-gpio\ndtparam=gpio=26,audio=on\n", encoding="utf-8")
    assert run(hardware.show, system)[1].endswith(
        "with a dtparam line below it that's also the system's: check it by hand)"
    )
    # A line under [none] says so
    file.write_text(STOCK + "[none]\ndtoverlay=pwm-gpio,gpio=26\n", encoding="utf-8")
    assert run(hardware.show, system)[1].endswith("under [none]: not read on this board)")


def test_a_hardware_line_for_a_pin_the_board_doesnt_list(system):
    file = system.root / "boot/firmware/config.txt"
    file.write_text(STOCK + "[all]\ndtoverlay=pwm,pin=40,func=4\n", encoding="utf-8")
    with pytest.raises(AdminError, match="gives the hardware PWM to line 40, which isn't one of the board's pins"):
        run(hardware.pwm, system, "GPIO13", yes=True)
    assert run(hardware.show, system)[1] == "line 40: PWM (dtoverlay=pwm,pin=40,func=4, not Mycodo's)"


def test_two_changes_in_one_second_each_keep_a_copy(system, monkeypatch):
    monkeypatch.setattr(hardware.time, "strftime", lambda form: "20261220-120000")
    run(hardware.pwm, system, "GPIO26", yes=True)
    run(hardware.pwm, system, "GPIO5", yes=True)
    copies = sorted(path.name for path in (system.root / "boot/firmware").glob("config.txt.before-mycodo-*"))
    assert copies == ["config.txt.before-mycodo-20261220-120000", "config.txt.before-mycodo-20261220-120000-2"]
    first = system.root / "boot/firmware" / copies[0]
    assert first.read_text(encoding="utf-8") == STOCK
