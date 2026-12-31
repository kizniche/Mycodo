"""How fast a fan of the computer turns, and whether that's as fast as it should.

Linux counts a fan's turns, says how hard it's told to run, and leaves it at that: a fan that stands still at full
power is no error to it. How fast a fan should turn is said nowhere either, and it isn't in proportion to how hard
it's told to. So the Input keeps the speed the fan has shown to reach at each power, and compares with that.
"""

import statistics
import time
from collections import deque
from pathlib import Path
from typing import NamedTuple

from mycodo.module import Input, InputModule, ModuleError, SetupError

MODULE: InputModule = {
    "kind": "input",
    "id": "fan_speed",
    "name": "Fan speed",
    "manufacturer": "Linux",
    "description": "How fast a fan of the computer Mycodo runs on turns, how fast it should, and an error when it "
    "stands still or has become slow. For any computer that reads the speed of its fan, such as a PC or a "
    "Raspberry Pi 5.",
    "guide": [
        "What a fan should turn at isn't written down anywhere in the computer, so Mycodo learns it: the speed your "
        "fan reaches at each power, once it has held it for a few minutes. Set this up while the fan is "
        "all right. A faster speed than the one learned takes its place, a slower one never does, so a fan that "
        "wears out over a year is still noticed.",
        "After you clean a slow fan, the error goes once the fan has run for a few minutes at a power Mycodo knows. "
        "After you put in another fan, press “Learn again”.",
        "A computer with several fans gets one of these for each. Leave Fan empty and activate it: the error lists "
        "the fans and how fast each turns now. One that's at 0 is often a connector with nothing on it.",
    ],
    "interfaces": ["none"],
    "period": 30,
    "measurements": [
        {"channel": 0, "kind": "revolutions", "unit": "rpm", "name": "Speed"},
        {
            "channel": 1,
            "kind": "revolutions",
            "unit": "rpm",
            "name": "Should be",
            "help": "The speed the fan reaches at this power when it's all right. It has no value until it's learned.",
        },
        {
            "channel": 2,
            "kind": "duty_cycle",
            "unit": "percent",
            "name": "Power",
            "help": "How hard the fan is told to run: 0 is off. Not every computer says it.",
        },
    ],
    "options": [
        {
            "id": "slow",
            "type": "integer",
            "label": "Too slow below",
            "unit": "%",
            "default": 75,
            "min": 0,
            "max": 95,
            "help": "Of the speed it should be. 0 for an error only when the fan stands still.",
        },
        {
            "id": "fan",
            "type": "text",
            "label": "Fan",
            "max_length": 100,
            "finds": True,
            "advanced": True,
            "help": "Only needed when the computer has several. Left empty, the error names them.",
        },
        {
            "id": "power",
            "type": "text",
            "label": "Power is read from",
            "pattern": "pwm[0-9]+|none",
            "advanced": True,
            "help": "Empty for the control with the fan's own number: pwm2 for fan2. On some mainboards another one "
            "drives the fan, such as pwm1. none when no control does: then only a fan that stands still is noticed.",
        },
        {
            "id": "may_stop",
            "type": "boolean",
            "label": "It may stand still",
            "default": False,
            "advanced": True,
            "help": "For a fan that the computer switches off by itself when it's cool.",
        },
    ],
    "commands": [
        {
            "id": "learn_again",
            "label": "Learn again",
            "help": "Forgets how fast the fan should turn, for when another one was put in.",
        }
    ],
}

SENSORS = Path("/sys/class/hwmon")
# A fan that's told to run this little may not start, and that's no fault. The lowest step of a Pi's fan is 29 %
STARTS_FROM = 25.0
# Seconds a fan gets to begin turning, before it's said to stand still
STARTS_WITHIN = 5
# Seconds at one power before a speed counts: it takes a moment to get there. One that moved by less than this many
# points is the same power still: a fan that follows the temperature is told something new all the time
SETTLED = 20.0
MOVES = 3.0
# This many of them in a row are looked at together, so one odd reading does nothing
READINGS = 5
# Learned only when the fastest of them is at most this much above the slowest. The power is looked at when the speed
# is: a fan that slows down from a higher power, set back a moment ago, would be learned at a speed it can't hold
ALIKE = 1.15
# A speed this much above the one that was learned takes its place
FASTER = 1.03


class Fan(NamedTuple):
    # As the option Fan has it: "nct6775 fan2"
    name: str
    chip: str
    folder: Path
    number: str

    def file(self, what: str) -> Path:
        return self.folder / f"fan{self.number}_{what}"

    def described(self) -> str:
        """What tells it from the others: its label, if the board has one for it, and how fast it turns."""
        try:
            label = self.file("label").read_text().strip()
        except OSError:
            label = ""
        speed = _number(self.file("input"))
        about = [label] if label and label != f"fan{self.number}" else []
        about.append("speed not known" if speed is None else f"{speed} rpm")
        return f"{self.name} ({', '.join(about)})"


class FanSpeed(Input):
    @classmethod
    def find(cls, option: str) -> list[tuple[str, str]]:
        return [(fan.name, fan.described()) for fan in _fans()]

    def setup(self) -> None:
        fans = _fans()
        if not fans:
            raise SetupError(
                "No fan of this computer says how fast it turns. It takes a fan with a third or fourth wire for that, "
                "on a connector that reads it"
            )
        wanted = (self.options.fan or "").strip()
        names = ", ".join(fan.described() for fan in fans)
        if wanted:
            found = next((fan for fan in fans if fan.name == wanted), None)
            if found is None:
                raise SetupError(f"No fan called {wanted!r}. There are: {names}")
        elif len(fans) > 1:
            raise SetupError(f"This computer has several fans. Name one under Fan: {names}")
        else:
            found = fans[0]
        self.fan = found
        control = (self.options.power or "").strip() or f"pwm{found.number}"
        self.control = None if control == "none" else found.folder / control
        if self.options.power and self.control is not None and _number(self.control) is None:
            there = ", ".join(sorted(file.name for file in found.folder.glob("pwm*") if file.name[3:].isdigit()))
            raise SetupError(f"There's no {control} beside this fan. There are: {there or 'none'}")
        # By power, in steps of 2 %. What was learned of another fan, or by another control, says nothing of this one
        self.learned_of = f"{found.name} {control}"
        kept = self.state.get("learned") or {}
        self.learned: dict[str, float] = dict(kept.get("speeds", {})) if kept.get("of") == self.learned_of else {}
        # What was said of a fan that's too slow holds over a restart, until it's seen to be right again
        self.slow = str(kept.get("slow", "")) if self.learned and self.options.slow else ""
        if self.learned and kept.get("slow") and not self.slow:
            # It isn't to be said any more. Nor when that's wanted again, much later
            self._keep()
        self.recent: dict[str, deque[float]] = {}
        self.at: float | None = None
        self.since = 0.0

    def measure(self) -> dict[int, float]:
        power, speed = self._power(), self._speed()
        stood = speed == 0
        if stood and self._should_turn(power):
            speed, power = self._is_it_starting(power)
        settled = self._settled(power, stood)
        values = {0: speed}
        if power is not None:
            values[2] = power
        if speed == 0 and self._should_turn(power):
            self._wrong("The fan stands still" + (f", although it's told to run at {power:.0f} %" if power else ""))
        elif _number(self.fan.file("fault")) == 1:
            self._wrong("The fan reports a fault")
        elif power is None:
            # Whether its speed is right for how hard it's told to run can't be known
            self.problem("")
        elif speed > 0:
            if settled:
                self._compare(power, speed)
            self.problem(self.slow)
        else:
            # Off, as it should be: a fan that was too slow still is one
            self.problem(self.slow)
        if power == 0:
            values[1] = 0.0
        elif power is not None and _step(power) in self.learned:
            values[1] = self.learned[_step(power)]
        return values

    def learn_again(self) -> str:
        """The command: what was learned is forgotten."""
        self.learned, self.slow = {}, ""
        self.recent.clear()
        self._keep()
        self.problem("")
        return "Mycodo learns how fast the fan should turn again. That takes a few minutes at each power"

    def _should_turn(self, power: float | None) -> bool:
        # One that's known to turn at less has to as well
        return not self.options.may_stop and (power is None or power >= STARTS_FROM or _step(power) in self.learned)

    def _is_it_starting(self, power: float | None) -> tuple[float, float | None]:
        """The speed and the power, once it turns, isn't told to any more, or had the time to begin."""
        speed = 0.0
        for _ in range(STARTS_WITHIN):
            self.sleep(1)
            power, speed = self._power(), self._speed()
            if speed > 0 or not self._should_turn(power) or self.stopping:
                break
        return speed, power

    def _wrong(self, what: str) -> None:
        # Its speeds before this say nothing of how it runs once it's right again
        self.recent.clear()
        self.problem(what)

    def _settled(self, power: float | None, stood: bool) -> bool:
        """Whether it has turned, and been told the same, for long enough to have reached its speed."""
        now = time.monotonic()
        if stood or power is None or self.at is None or abs(power - self.at) > MOVES:
            self.at, self.since = power, now
        return now - self.since >= SETTLED

    def _compare(self, power: float, speed: float) -> None:
        """Learn the speed for this power, or see whether it's too slow for it."""
        step, slow = _step(power), self.slow
        known = self.learned.get(step)
        if step == NOTHING or (known is None and slow):
            # One that's too slow would be learned as it is now. It's right again once it is at a power that's known
            return
        readings = self.recent.setdefault(step, deque(maxlen=READINGS))
        readings.append(speed)
        if len(readings) < READINGS:
            # Nothing to say yet: what was said before stands
            return
        usual = statistics.median(readings)
        learned = (known is None or usual > known * FASTER) and max(readings) <= min(readings) * ALIKE
        if learned:
            self.learned[step] = usual
        if known is not None:
            # Four of the five: one that was just told to run faster is slow for a moment
            if sorted(readings)[-2] >= known * (self.options.slow or 0) / 100:
                self.slow = ""
            elif not slow and power >= STARTS_FROM:
                # Under that power a little less of it is a lot less speed, and no fault
                self.slow = f"The fan is too slow: {usual:.0f} rpm, and it should be about {known:.0f}"
                # What was read at other powers may be of a fan that was slow already
                self.recent = {step: readings}
        if learned or self.slow != slow:
            self._keep()

    def _keep(self) -> None:
        self.state["learned"] = {"of": self.learned_of, "speeds": dict(self.learned), "slow": self.slow}

    def _speed(self) -> float:
        try:
            return float(int(self.fan.file("input").read_text()))
        except (OSError, ValueError) as error:
            raise ModuleError(f"The computer didn't say how fast the fan turns: {error}") from None

    def _power(self) -> float | None:
        """How hard it's told to run, in percent. None when the computer doesn't say."""
        power = _number(self.control) if self.control is not None else None
        if self.control is not None and _number(self.control.with_name(f"{self.control.name}_enable")) == 0:
            # Not controlled: off for a fan on a PWM pin, as on a Raspberry Pi, and at full speed on a mainboard
            return 0.0 if self.fan.chip == "pwmfan" else 100.0
        return None if power is None else round(power / 255 * 100, 1)


def _fans() -> list[Fan]:
    """The fans whose speed the computer reads, by the name of what reads it: "pwmfan fan1"."""
    chips: list[tuple[str, Path, list[str]]] = []
    for sensor in sorted(SENSORS.glob("hwmon*"), key=lambda path: (len(path.name), path.name)):
        try:
            chip = (sensor / "name").read_text().strip()
        except OSError:
            continue
        speeds = sorted(sensor.glob("fan*_input"), key=lambda path: (len(path.name), path.name))
        if speeds:
            chips.append((chip, sensor, [speed.name.removeprefix("fan").removesuffix("_input") for speed in speeds]))
    found: list[Fan] = []
    for chip, sensor, numbers in chips:
        named = chip
        if [one[0] for one in chips].count(chip) > 1:
            # Two of the same kind of chip: which is found first can change at a restart, and where each is doesn't
            place = sensor / "device"
            named = f"{chip} {place.resolve().name if place.exists() else sensor.name}"
        found += [Fan(f"{named} fan{number}", chip, sensor, number) for number in numbers]
    return found


def _step(power: float) -> str:
    """What a power counts as where a speed is learned for it."""
    return str(round(power / 2) * 2)


# At no power a fan is still running out, or a mainboard has it turn at its lowest
NOTHING = _step(0)


def _number(file: Path) -> int | None:
    """What's in a file that not every fan has."""
    try:
        return int(file.read_text())
    except (OSError, ValueError):
        return None
