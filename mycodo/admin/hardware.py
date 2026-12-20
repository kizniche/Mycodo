"""mycodo-admin hardware: what the firmware sets up for the pins before Mycodo runs.

PWM and a pin's level at boot are lines in the Raspberry Pi firmware's config.txt, read when the
system starts. This adds and removes Mycodo's own lines there, each under a comment that says it's
Mycodo's, after asking, with a copy of the file kept from before. The daemon and the web server
never write the file: only root may, and only this command, run with sudo.

Uses only Python's own library and Mycodo's board files, like the rest of mycodo-admin's system commands.
"""

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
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
LEVELS = {"high": "dh", "low": "dl"}

_OVERLAY = re.compile(r"^\s*dtoverlay\s*=\s*(pwm|pwm-2chan|pwm-gpio)\s*(?:,(.*))?$")
_BOOT = re.compile(r"^\s*gpio\s*=\s*(\d+)\s*=\s*op\s*,\s*(dh|dl)\s*$")


@dataclass
class _Line:
    """A line of config.txt that gives a pin to PWM, or sets it at boot."""

    index: int
    kind: str
    # The pins it's about, with the pin function each is given (PWM only)
    pins: dict[int, int | None]
    mine: bool


def pwm(system: System, name: str, remove: bool = False, yes: bool = False, say: Say = say_aloud) -> None:
    """Set PWM up for a pin, or take it away with ``remove``."""
    board, pin, file = _start(system, name)
    lines = _read(file)
    found = _found(lines)
    others = [line for line in found if pin.line in line.pins]
    if remove:
        _remove(system, file, lines, [line for line in others if line.kind != "gpio"], f"PWM on {pin.name}", yes, say)
        return
    if any(line.kind == "gpio" for line in others):
        raise AdminError(
            f"{pin.name} is set at boot by a gpio= line of {_shown(system, file)}: an output at boot and PWM don't "
            f"go together. Take that away first: sudo mycodo-admin hardware pin {pin.name} --boot none"
        )
    if any(line.kind != "gpio" for line in others):
        say(f"PWM is set up for {pin.name} in {_shown(system, file)} already. It's there after the next restart.")
        return
    wanted, replaced = _pwm_line(board, pin, found)
    added = [f"{MARK} PWM on {pin.name}", wanted]
    _change(system, file, lines, added, replaced, f"set up PWM on {pin.name}", yes, say)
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
    found = [line for line in _found(lines) if chosen.line in line.pins]
    boot_lines = [line for line in found if line.kind == "gpio"]
    if boot == "none":
        _remove(system, file, lines, boot_lines, f"{chosen.name}'s level at boot", yes, say)
        return
    if any(line.kind != "gpio" for line in found):
        raise AdminError(
            f"{chosen.name} is set up for PWM in {_shown(system, file)}: a pin with PWM isn't set at boot. "
            f"Take that away first: sudo mycodo-admin hardware pwm {chosen.name} --remove"
        )
    wanted = f"gpio={chosen.line}=op,{LEVELS[boot]}"
    if any(lines[line.index].strip() == wanted for line in boot_lines):
        say(f"{chosen.name} is set {boot} at boot in {_shown(system, file)} already.")
        return
    added = [f"{MARK} {chosen.name} {boot} at boot", wanted]
    _change(system, file, lines, added, boot_lines, f"set {chosen.name} {boot} at boot", yes, say)
    say("The firmware sets it a few seconds after power comes, longer when the system starts from USB or the network.")


def show(system: System, say: Say = say_aloud) -> None:
    """The board, and the lines of config.txt that are about its pins."""
    board = _board(system)
    say(f"Board: {board.name}" + ("" if board.tested else " (its description isn't tried on one yet)"))
    file = _firmware_config(system)
    lines = _read(file)
    found = _found(lines)
    if not found:
        say(f"No pin is set up for PWM or set at boot in {_shown(system, file)}.")
        return
    by_line = {pin.line: pin.name for pin in board.pins}
    for line in found:
        names = ", ".join(by_line.get(number, f"line {number}") for number in line.pins)
        what = "set at boot" if line.kind == "gpio" else "PWM"
        whose = "Mycodo's" if line.mine else "not Mycodo's"
        say(f"{names}: {what} ({lines[line.index].strip()}, {whose})")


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


def _found(lines: list[str]) -> list[_Line]:
    """The lines that give pins to PWM or set them at boot, whatever filter section they're in."""
    found = []
    for index, text in enumerate(lines):
        mine = index > 0 and lines[index - 1].strip().startswith(MARK)
        overlay = _OVERLAY.match(text)
        if overlay is not None:
            kind, given = overlay.group(1), _parameters(overlay.group(2) or "")
            if kind == "pwm-gpio":
                pins: dict[int, int | None] = {int(given.get("gpio", "4")): None}
            elif kind == "pwm":
                pins = {int(given.get("pin", "18")): int(given.get("func", "2"))}
            else:
                pins = {int(given.get("pin", "18")): int(given.get("func", "2"))}
                pins[int(given.get("pin2", "19"))] = int(given.get("func2", "2"))
            found.append(_Line(index, kind, pins, mine))
            continue
        boot = _BOOT.match(text)
        if boot is not None:
            found.append(_Line(index, "gpio", {int(boot.group(1)): None}, mine))
    return found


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
        if other is not None and other.pwm_channel == chosen.pwm_channel:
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
    for text in added[1:]:
        say(f"  {text}")
    for old in replaced:
        say(f"  in place of: {lines[old.index].strip()}")
    _asked(system, yes)
    changed = list(lines)
    for old in sorted(replaced, key=lambda one: one.index, reverse=True):
        _drop(changed, old)
    if changed and changed[-1].strip():
        changed.append("")
    # The end of the file may be inside a filter: [all] makes the lines count for every model
    changed += ["[all]", *added]
    _write(system, file, lines, changed, say)
    say("Done. Restart the system for it to take effect: sudo reboot")


def _remove(system: System, file: Path, lines: list[str], found: list[_Line], what: str, yes: bool, say: Say) -> None:
    if not found:
        say(f"Nothing in {_shown(system, file)} sets up {what}.")
        return
    say(f"To take away {what}, these lines go from {_shown(system, file)}:")
    for line in found:
        say(f"  {lines[line.index].strip()}" + ("" if line.mine else " (not Mycodo's: it's made a comment)"))
    _asked(system, yes)
    changed = list(lines)
    for line in sorted(found, key=lambda one: one.index, reverse=True):
        _drop(changed, line)
    _write(system, file, lines, changed, say)
    say("Done. Restart the system for it to take effect: sudo reboot")


def _drop(lines: list[str], line: _Line) -> None:
    """Take a line away: Mycodo's with its mark, someone else's as a comment, so it can be put back."""
    if line.mine:
        del lines[line.index]
        del lines[line.index - 1]
    else:
        lines[line.index] = f"{MARK} made a comment: #{lines[line.index]}"


def _asked(system: System, yes: bool) -> None:
    if yes:
        return
    answer = system.ask("Change the file? [Y/n]")
    if answer is None:
        raise AdminError("Nobody to ask: run it from a terminal, or with --yes")
    if answer.lower() not in ("", "y", "yes"):
        raise AdminError("Nothing was changed")


def _write(system: System, file: Path, before: list[str], after: list[str], say: Say) -> None:
    copy = file.with_name(f"{file.name}.before-mycodo-{time.strftime('%Y%m%d-%H%M%S')}")
    try:
        copy.write_text("\n".join(before) + "\n", encoding="utf-8")
        # Written beside it and moved over it: a power cut leaves one of the two whole
        written = file.with_name(file.name + ".mycodo-new")
        written.write_text("\n".join(after) + "\n", encoding="utf-8")
        written.replace(file)
    except OSError as error:
        raise AdminError(f"{file} couldn't be written: {error}") from None
    system_copy = "/" + str(copy.relative_to(system.root)).replace("\\", "/")
    say(f"The file as it was is kept: {system_copy}")


def _shown(system: System, file: Path) -> str:
    return "/" + str(file.relative_to(system.root)).replace("\\", "/")
