"""The temperature of the computer Mycodo runs on."""

from pathlib import Path

from mycodo.module import Input, InputModule, ModuleError, SetupError

MODULE: InputModule = {
    "kind": "input",
    "id": "system_temperature",
    "name": "CPU temperature",
    "manufacturer": "Linux",
    "description": "The temperature of the processor in the computer Mycodo runs on. A Raspberry Pi slows itself "
    "down from 80 °C.",
    "interfaces": ["none"],
    "period": 60,
    "measurements": [{"channel": 0, "kind": "temperature", "unit": "celsius", "name": "CPU"}],
    "options": [
        {
            "id": "zone",
            "type": "text",
            "label": "Sensor",
            "max_length": 100,
            "finds": True,
            "advanced": True,
            "help": "Empty for the processor's. For another of the computer's own sensors, its name in "
            "/sys/class/thermal (the file type in each thermal_zone).",
        },
    ],
}

ZONES = Path("/sys/class/thermal")
# What the processor's sensor is called, the surest first: cpu-thermal on a Raspberry Pi, x86_pkg_temp on a PC
PROCESSORS = ("cpu", "x86_pkg", "soc", "acpitz")


class SystemTemperature(Input):
    @classmethod
    def find(cls, option: str) -> list[tuple[str, str]]:
        found = []
        for name, path in _zones():
            try:
                found.append((name, f"{name} ({int((path / 'temp').read_text()) / 1000:.0f} °C)"))
            except (OSError, ValueError):
                found.append((name, name))
        return found

    def setup(self) -> None:
        zones = _zones()
        if not zones:
            raise SetupError("This computer has no temperature sensor that Linux knows of")
        wanted = (self.options.zone or "").strip()
        if wanted:
            found = next((path for name, path in zones if name == wanted), None)
            if found is None:
                raise SetupError(f"No sensor called {wanted!r}. There are: {', '.join(name for name, _ in zones)}")
        else:
            found = next((path for part in PROCESSORS for name, path in zones if part in name.lower()), None)
            if found is None:
                raise SetupError(
                    "Which sensor is the processor's isn't known. Name one under Sensor: "
                    + ", ".join(name for name, _ in zones)
                )
        self.file = found / "temp"

    def measure(self) -> dict[int, float]:
        try:
            return {0: int(self.file.read_text()) / 1000}
        except (OSError, ValueError) as error:
            raise ModuleError(f"The sensor gave no temperature: {error}") from None


def _zones() -> list[tuple[str, Path]]:
    """The computer's temperature sensors: what each is called, and its directory."""
    found = []
    for path in sorted(ZONES.glob("thermal_zone*"), key=lambda path: (len(path.name), path.name)):
        try:
            found.append(((path / "type").read_text().strip(), path))
        except OSError:
            continue
    return found
