"""mycodo-admin hardware: what the firmware sets up for the pins before Mycodo runs.

PWM and a pin's level at boot are lines in the Raspberry Pi firmware's config.txt, read when the
system starts. This adds and removes Mycodo's own lines there, each under a comment that says it's
Mycodo's, after asking, with a copy of the file kept from before. The daemon and the web server
never write the file: only root may, and only this command, run with sudo.

config.txt has filters: a line under ``[pi5]`` is read on a Raspberry Pi 5 only. A line counts for
this board when it's under no filter, under ``[all]``, or under a filter the board's file says the
board reads. One under any other filter is left alone, and said with its filter.

Uses only Python's own library and Mycodo's board files, like the rest of mycodo-admin's system commands.
"""

import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from mycodo import config
from mycodo.admin.system import CONFIG, AdminError, System
from mycodo.admin.system import say as say_aloud
from mycodo.boards import Board, BoardError, Pin, choose

Say = Callable[[str], None]
# Where the firmware reads its settings: Raspberry Pi OS Bookworm and newer, then older ones
FIRMWARE_CONFIGS = ("/boot/firmware/config.txt", "/boot/config.txt")
# What a line Mycodo added is marked with, on the line above it
MARK = "# Mycodo:"
# What's above a line of someone else's that Mycodo made a comment, so it can be put back: not the mark
COMMENTED = "# Made a comment by mycodo-admin hardware, to put back remove the # below:"
LEVELS = {"high": "dh", "low": "dl"}
# Model filters, which only apply to the boards that read them. Others ([EDID=...], [gpio4=1]...)
# depend on what's connected: a line under one may or may not count.
_MODELS = re.compile(r"^(pi\d\w*\+?|pi400|pi500|cm\d\w*\+?)$")

_OVERLAY = re.compile(r"^\s*dtoverlay\s*=\s*(pwm|pwm-2chan|pwm-gpio)\s*(?:,(.*))?$")
_PARAM = re.compile(r"^\s*dtparam\s*=\s*(.*)$")
_GPIO = re.compile(r"^\s*gpio\s*=\s*([\d,\s-]+?)\s*=\s*(.*)$")
_SECTION = re.compile(r"^\s*\[(.*)\]\s*$")
# The parameters of the PWM overlays: a dtparam line with only these, below one, is the overlay's
_OWN_PARAMETERS = frozenset({"pin", "func", "pin2", "func2", "clock", "gpio"})


@dataclass
class _Line:
    """A line of config.txt that gives pins to PWM, or sets them at boot."""

    index: int
    # pwm, pwm-2chan, pwm-gpio, or gpio
    kind: str
    # The pins it's about, with the pin function each is given (PWM), or None
    pins: dict[int, int | None]
    mine: bool
    # True when it counts for this board, False when it doesn't, None when that depends on what's connected
    applies: bool | None = True
    # The filter it's under, as written: "" for none or [all]
    section: str = ""
    # A gpio line's attributes: "op,dh"
    attributes: str = ""
    # dtparam lines below an overlay that are its parameters
    extra: list[int] = field(default_factory=list)
    # A dtparam line below it that has its own parameters and the system's: left alone, and said
    mixed: bool = False


def pwm(system: System, name: str, remove: bool = False, yes: bool = False, say: Say = say_aloud) -> None:
    """Set PWM up for a pin, or take it away with ``remove``."""
    board, pin, file = _start(system, name)
    lines = _read(file)
    found = _found(lines, board)
    mine = [line for line in found if pin.line in line.pins and line.applies]
    if remove:
        _remove(
            system,
            file,
            lines,
            board,
            pin,
            [line for line in mine if line.kind != "gpio"],
            f"PWM on {pin.name}",
            yes,
            say,
        )
        return
    _said_elsewhere(found, pin, say)
    if any(line.kind == "gpio" for line in mine):
        raise AdminError(
            f"{pin.name} is set at boot by a gpio= line of {_shown(system, file)}: an output at boot and PWM don't "
            f"go together. Take that away first: sudo mycodo-admin hardware pin {pin.name} --boot none"
        )
    if any(line.kind != "gpio" for line in mine):
        say(f"PWM is set up for {pin.name} in {_shown(system, file)} already. It's there after the next restart.")
        return
    wanted, replaced = _pwm_line(board, pin, [line for line in found if line.applies])
    _change(
        system,
        file,
        lines,
        [f"{MARK} PWM on {_named(board, wanted)}", wanted],
        replaced,
        f"set up PWM on {pin.name}",
        yes,
        say,
    )
    if pin.pwm_channel is not None and any(re.match(r"^\s*dtparam\s*=\s*audio\s*=\s*on", one) for one in lines):
        say(
            "The analogue audio (dtparam=audio=on) uses the same PWM: audio through the jack and this pin's PWM "
            "don't go together."
        )


def pin(system: System, name: str, boot: str, yes: bool = False, say: Say = say_aloud) -> None:
    """Have the firmware make a pin an output at a level when the system starts, or not (``boot`` "none").

    For a relay board that would switch on before Mycodo runs: the pin is driven to the level that
    is off a few seconds after power comes, instead of floating until the daemon starts.
    """
    if boot not in (*LEVELS, "none"):
        raise AdminError('--boot is "high", "low" or "none"')
    board, chosen, file = _start(system, name)
    lines = _read(file)
    found = _found(lines, board)
    mine = [line for line in found if chosen.line in line.pins and line.applies]
    boot_lines = [line for line in mine if line.kind == "gpio"]
    if boot == "none":
        _remove(system, file, lines, board, chosen, boot_lines, f"{chosen.name}'s level at boot", yes, say)
        return
    _said_elsewhere(found, chosen, say)
    if any(line.kind != "gpio" for line in mine):
        raise AdminError(
            f"{chosen.name} is set up for PWM in {_shown(system, file)}: a pin with PWM isn't set at boot. "
            f"Take that away first: sudo mycodo-admin hardware pwm {chosen.name} --remove"
        )
    wanted = f"gpio={chosen.line}=op,{LEVELS[boot]}"
    if [lines[line.index].strip() for line in boot_lines] == [wanted]:
        say(f"{chosen.name} is set {boot} at boot in {_shown(system, file)} already.")
        return
    added = [f"{MARK} {chosen.name} {boot} at boot", wanted]
    # A line that's about this pin and others: the others keep what it sets them to
    for line in boot_lines:
        added += _without(board, line, chosen.line)
    _change(system, file, lines, added, boot_lines, f"set {chosen.name} {boot} at boot", yes, say)
    say("The firmware sets it a few seconds after power comes, longer when the system starts from USB or the network.")


def show(system: System, say: Say = say_aloud) -> None:
    """The board, and the lines of config.txt that are about its pins."""
    board = _board(system)
    say(f"Board: {board.name}" + ("" if board.tested else " (its description isn't tried on one yet)"))
    file = _firmware_config(system)
    lines = _read(file)
    found = _found(lines, board)
    if not found:
        say(f"No pin is set up for PWM or set at boot in {_shown(system, file)}.")
        return
    for line in found:
        names = ", ".join(_pin_name(board, number) for number in line.pins)
        what = "set at boot" if line.kind == "gpio" else "PWM"
        whose = "Mycodo's" if line.mine else "not Mycodo's"
        where = {
            True: "",
            False: f", under [{line.section}]: not read on this board",
            None: f", under [{line.section}]: read only when that's so",
        }[line.applies]
        mixed = ", with a dtparam line below it that's also the system's: check it by hand" if line.mixed else ""
        say(f"{names}: {what} ({lines[line.index].strip()}, {whose}{where}{mixed})")


def _start(system: System, name: str) -> tuple[Board, Pin, Path]:
    if not system.is_root():
        raise AdminError("This changes the firmware's config.txt, which only root may: run it with sudo")
    board = _board(system)
    found = board.pin(name)
    if found is None:
        raise AdminError(f"{board.name} has no pin called {name}")
    if found.reserved:
        raise AdminError(f"{found.name} is the system's ({found.also}) and can't be used")
    return board, found, _firmware_config(system)


def _board(system: System) -> Board:
    wanted = None
    settings = system.path(CONFIG)
    if settings.exists():
        try:
            wanted = config.load(settings).board
        except config.ConfigError as error:
            raise AdminError(str(error)) from None
    try:
        board = choose(wanted, system.root)
    except BoardError as error:
        raise AdminError(f"[hardware] board in {CONFIG}: {error}") from None
    if board is None:
        raise AdminError(
            "Mycodo has no description of this board, so it doesn't know its firmware's settings. "
            f'If it is one of Mycodo\'s boards, name it in {CONFIG}: [hardware] board = "..."'
        )
    return board


def _firmware_config(system: System) -> Path:
    for candidate in FIRMWARE_CONFIGS:
        if system.path(candidate).exists():
            return system.path(candidate)
    raise AdminError(
        f"The firmware's config.txt isn't there ({' or '.join(FIRMWARE_CONFIGS)}): is this a Raspberry Pi?"
    )


def _read(file: Path) -> list[str]:
    try:
        return file.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as error:
        raise AdminError(f"{file} can't be read: {error}") from None


def _found(lines: list[str], board: Board) -> list[_Line]:
    """The lines that give pins to PWM or set them at boot, with whether each counts for this board."""
    found: list[_Line] = []
    # The filters in force, by kind: a model's, or another (EDID, gpio...), which depends on what's connected
    model: str | None = None
    other: str | None = None
    never = False
    overlay: _Line | None = None
    for index, text in enumerate(lines):
        section = _SECTION.match(text)
        if section is not None:
            overlay = None
            words = section.group(1).strip()
            if words.lower() == "all":
                model, other, never = None, None, False
            elif words.lower() == "none":
                never = True
            elif _MODELS.match(words.lower()):
                model = words.lower()
            else:
                other = words
            continue
        applies: bool | None
        if never or (model is not None and model not in board.filters + board.maybe_filters):
            applies = False
        elif (model is not None and model in board.maybe_filters) or other is not None:
            # Read only on some boards of the file, or only when something is so (a screen, a pin)
            applies = None
        else:
            applies = True
        where = "none" if never else " ".join(one for one in (model, other) if one)
        mine = index > 0 and lines[index - 1].strip().startswith(MARK)
        found_overlay = _OVERLAY.match(text)
        if found_overlay is not None:
            overlay = _Line(index, found_overlay.group(1), {}, mine, applies, where)
            overlay.pins = _overlay_pins(overlay.kind, _parameters(found_overlay.group(2) or ""))
            found.append(overlay)
            continue
        parameter = _PARAM.match(text)
        if parameter is not None and overlay is not None:
            # A dtparam line below an overlay is the overlay's for the overlay's own parameters. Any other
            # (audio=on, i2c_arm=on) is the system's, and is never taken away with the overlay.
            names = set(_parameters(parameter.group(1)))
            if names and names <= _OWN_PARAMETERS:
                given = _parameters(lines[overlay.index].split(",", 1)[1] if "," in lines[overlay.index] else "")
                for one in [*overlay.extra, index]:
                    more = _PARAM.match(lines[one])
                    if more is not None:
                        given |= _parameters(more.group(1))
                overlay.pins = _overlay_pins(overlay.kind, given)
                overlay.extra.append(index)
                continue
            if names & _OWN_PARAMETERS:
                # Both kinds on one line: it stays, and the overlay's pins may be other than read
                overlay.mixed = True
            overlay = None
            continue
        if text.strip() and not text.strip().startswith("#"):
            overlay = None
        boot = _GPIO.match(text)
        if boot is not None:
            attributes = [one.strip() for one in boot.group(2).split(",")]
            if "op" in attributes:
                found.append(
                    _Line(
                        index,
                        "gpio",
                        dict.fromkeys(_pin_set(boot.group(1))),
                        mine,
                        applies,
                        where,
                        ",".join(attributes),
                    )
                )
    return found


def _overlay_pins(kind: str, given: dict[str, str]) -> dict[int, int | None]:
    try:
        if kind == "pwm-gpio":
            return {int(given.get("gpio", "4")): None}
        pins: dict[int, int | None] = {int(given.get("pin", "18")): int(given.get("func", "2"))}
        if kind == "pwm-2chan":
            pins[int(given.get("pin2", "19"))] = int(given.get("func2", "2"))
        return pins
    except ValueError:
        return {}


def _pin_set(text: str) -> list[int]:
    """The pins of a gpio= line: 3, 3-4, or 3-4,6,8."""
    pins: list[int] = []
    for part in text.split(","):
        first, _, last = part.strip().partition("-")
        if first.strip().isdigit():
            end = int(last) if last.strip().isdigit() else int(first)
            pins += range(int(first), end + 1)
    return pins


def _parameters(text: str) -> dict[str, str]:
    given = {}
    for part in text.split(","):
        key, _, value = part.partition("=")
        if key.strip():
            given[key.strip()] = value.strip()
    return given


def _pwm_line(board: Board, chosen: Pin, found: list[_Line]) -> tuple[str, list[_Line]]:
    """The line for PWM on a pin, and the lines it takes the place of."""
    if chosen.pwm_channel is None:
        return f"dtoverlay=pwm-gpio,gpio={chosen.line}", []
    channels = {pin.line: pin for pin in board.pins if pin.pwm_channel is not None}
    hardware = [line for line in found if line.kind in ("pwm", "pwm-2chan")]
    given = {number: function for line in hardware for number, function in line.pins.items()}
    for number in given:
        other = channels.get(number)
        if other is None:
            raise AdminError(
                f"config.txt gives the hardware PWM to line {number}, which isn't one of the board's pins: "
                "Mycodo leaves that line to you"
            )
        if other.pwm_channel == chosen.pwm_channel:
            raise AdminError(
                f"{chosen.name} and {other.name} are one PWM channel, and {other.name} has it in the firmware's "
                f"config.txt: take that away first (sudo mycodo-admin hardware pwm {other.name} --remove)"
            )
    if not given:
        return f"dtoverlay=pwm,pin={chosen.line},func={chosen.pwm_function}", []
    # The firmware's PWM overlay takes one pin; two channels are one line of its two-channel overlay
    (number, function), *_ = given.items()
    first, second = sorted(
        [(number, function), (chosen.line, chosen.pwm_function)], key=lambda one: channels[one[0]].pwm_channel or 0
    )
    return f"dtoverlay=pwm-2chan,pin={first[0]},func={first[1]},pin2={second[0]},func2={second[1]}", hardware


def _without(board: Board, line: _Line, number: int) -> list[str]:
    """What takes the place of a line about several pins when one of them goes: the others, as they were."""
    left = {pin: function for pin, function in line.pins.items() if pin != number}
    if not left:
        return []
    if line.kind == "gpio":
        others = ",".join(str(pin) for pin in left)
        return [f"{MARK} kept for {_names(board, left)}", f"gpio={others}={line.attributes}"]
    if line.kind == "pwm-2chan":
        ((pin, function),) = left.items()
        return [f"{MARK} PWM on {_pin_name(board, pin)}", f"dtoverlay=pwm,pin={pin},func={function}"]
    return []


def _change(
    system: System,
    file: Path,
    lines: list[str],
    added: list[str],
    replaced: list[_Line],
    doing: str,
    yes: bool,
    say: Say,
) -> None:
    say(f"To {doing}, these lines go at the end of {_shown(system, file)}, for every model ([all]):")
    for text in added:
        if not text.startswith(MARK):
            say(f"  {text}")
    for old in replaced:
        say(f"  in place of: {lines[old.index].strip()}" + ("" if old.mine else " (not Mycodo's: it's made a comment)"))
    _asked(system, yes)
    changed = list(lines)
    for old in sorted(replaced, key=lambda one: one.index, reverse=True):
        _drop(changed, old)
    _append(changed, added)
    _write(system, file, lines, changed, say)
    say("Done. Restart the system for it to take effect: sudo reboot")


def _remove(
    system: System,
    file: Path,
    lines: list[str],
    board: Board,
    pin: Pin,
    found: list[_Line],
    what: str,
    yes: bool,
    say: Say,
) -> None:
    if not found:
        say(f"Nothing in {_shown(system, file)} that's read on this board sets up {what}.")
        return
    kept: list[str] = []
    for line in found:
        kept += _without(board, line, pin.line)
    say(f"To take away {what}, these lines go from {_shown(system, file)}:")
    for line in found:
        say(f"  {lines[line.index].strip()}" + ("" if line.mine else " (not Mycodo's: it's made a comment)"))
    for text in kept:
        if not text.startswith(MARK):
            say(f"  and this goes at the end, for the other pins it was about: {text}")
    _asked(system, yes)
    changed = list(lines)
    for line in sorted(found, key=lambda one: one.index, reverse=True):
        _drop(changed, line)
    if kept:
        _append(changed, kept)
    _write(system, file, lines, changed, say)
    say("Done. Restart the system for it to take effect: sudo reboot")


def _append(lines: list[str], added: list[str]) -> None:
    """Lines at the end, for every model: under an [all], unless the file's last filter is one already."""
    last = next((text.strip().lower() for text in reversed(lines) if _SECTION.match(text)), None)
    if last not in (None, "[all]"):
        if lines and lines[-1].strip():
            lines.append("")
        lines.append("[all]")
    lines += added


def _drop(lines: list[str], line: _Line) -> None:
    """Take a line away: Mycodo's with its mark, someone else's as a comment, so it can be put back."""
    if line.mine:
        for index in sorted([line.index, *line.extra], reverse=True):
            del lines[index]
        del lines[line.index - 1]
        return
    for index in [line.index, *line.extra]:
        lines[index] = "#" + lines[index]
    lines.insert(line.index, COMMENTED)


def _asked(system: System, yes: bool) -> None:
    if yes:
        return
    answer = system.ask("Change the file? [Y/n]")
    if answer is None:
        raise AdminError("Nobody to ask: run it from a terminal, or with --yes")
    if answer.lower() not in ("", "y", "yes"):
        raise AdminError("Nothing was changed")


def _write(system: System, file: Path, before: list[str], after: list[str], say: Say) -> None:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    copy = file.with_name(f"{file.name}.before-mycodo-{stamp}")
    number = 1
    while copy.exists():
        # Two changes in one second: each keeps its own copy of the file as it was
        number += 1
        copy = file.with_name(f"{file.name}.before-mycodo-{stamp}-{number}")
    written = file.with_name(file.name + ".mycodo-new")
    try:
        _whole(copy, before)
        _whole(written, after)
        written.replace(file)
        _synced(file.parent)
    except OSError as error:
        raise AdminError(f"{file} couldn't be written: {error}") from None
    say(f"The file as it was is kept: {_shown(system, copy)}")


def _whole(file: Path, lines: list[str]) -> None:
    """Write a file and have it on the disk before it's used: the firmware's folder is FAT, where a
    rename can reach the disk before what was written."""
    with file.open("w", encoding="utf-8", newline="\n") as opened:
        opened.write("\n".join(lines) + "\n")
        opened.flush()
        os.fsync(opened.fileno())


def _synced(folder: Path) -> None:
    if not hasattr(os, "O_DIRECTORY"):
        return
    handle = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(handle)
    except OSError:
        # Not every file system can sync a folder: the files themselves are
        pass
    finally:
        os.close(handle)


def _said_elsewhere(found: list[_Line], pin: Pin, say: Say) -> None:
    """Lines about the pin under filters that don't count for this board: said, and left alone."""
    for line in found:
        if pin.line in line.pins and not line.applies:
            say(
                f"Left as it is, under [{line.section}]: a line about {pin.name} that isn't read on this "
                "board, or only sometimes"
            )


def _pin_name(board: Board, number: int) -> str:
    return next((pin.name for pin in board.pins if pin.line == number), f"line {number}")


def _names(board: Board, numbers: dict[int, int | None]) -> str:
    return ", ".join(_pin_name(board, number) for number in numbers)


def _named(board: Board, line: str) -> str:
    """The pins a line Mycodo writes is about, for its mark."""
    found = _found([line], board)
    return _names(board, found[0].pins) if found else line


def _shown(system: System, file: Path) -> str:
    return "/" + str(file.relative_to(system.root)).replace("\\", "/")
