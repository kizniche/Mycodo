"""Maxim DS18B20 and its relatives: temperature sensors on a 1-Wire bus, read through Linux's own driver."""

from pathlib import Path

from mycodo.module import Input, InputModule, ModuleError, SetupError

MODULE: InputModule = {
    "kind": "input",
    "id": "ds18b20",
    "name": "DS18B20",
    "manufacturer": "Analog Devices (Maxim)",
    "description": "Temperature, with many sensors on one pin if you like. The DS18S20 and the DS1822 are read in the "
    "same way.",
    "guide": [
        "Linux reads this sensor, and 1-Wire has to be turned on for it. On a Raspberry Pi, run this command and "
        "restart the computer: sudo raspi-config nonint do_onewire 0. The sensor's data line then goes to GPIO4, with "
        "a resistor of 4.7 kΩ between it and 3.3 V, which many boards with this sensor already have.",
        "Every sensor has a number of its own, and several can share the pin. If you don't know which is which, "
        "connect them one after another, and see which number is added under Sensor.",
        "Many sensors sold as DS18B20 are imitations. Some are less accurate, or stop answering now and then. The link "
        "on imitations says how to recognize one.",
    ],
    "links": {
        "datasheet": "https://cdn-shop.adafruit.com/datasheets/DS18B20.pdf",
        "imitations": "https://github.com/cpetrich/counterfeit_DS18B20",
        "product": "https://www.adafruit.com/product/381",
    },
    "interfaces": ["1wire"],
    "period": 15,
    "measurements": [{"channel": 0, "kind": "temperature", "unit": "celsius", "range": [-55, 125]}],
    "options": [
        {
            "id": "sensor",
            "type": "text",
            "label": "Sensor",
            "max_length": 20,
            "finds": True,
            "help": "The sensor's number, such as 28-0316a2795aee. It can be left empty if only one is connected.",
        },
    ],
}

# Where Linux lists what's on the bus: a directory for each, named by its family and its number
DEVICES = Path("/sys/bus/w1/devices")
FAMILIES = {"28": "DS18B20", "10": "DS18S20", "22": "DS1822"}
# What a sensor holds after it's been without power, before its first measurement
POWER_ON = 85.0


class DS18B20(Input):
    last: float | None = None

    @classmethod
    def find(cls, option: str) -> list[tuple[str, str]]:
        return [(path.name, f"{path.name} ({FAMILIES[path.name[:2]]})") for path in _sensors()]

    def setup(self) -> None:
        if not DEVICES.is_dir():
            raise SetupError(
                "1-Wire isn't turned on. On a Raspberry Pi, run: sudo raspi-config nonint do_onewire 0, "
                "and restart the computer"
            )
        names = [path.name for path in _sensors()]
        wanted = (self.options.sensor or "").strip().lower()
        if not names:
            raise SetupError("No sensor answers on the 1-Wire bus. Check its wiring and its resistor")
        if wanted and wanted not in names:
            raise SetupError(f"The sensor {wanted} doesn't answer. These do: {', '.join(names)}")
        if not wanted and len(names) > 1:
            raise SetupError(f"There are several sensors. Select one under Sensor: {', '.join(names)}")
        self.folder = DEVICES / (wanted or names[0])

    def measure(self) -> dict[int, float]:
        # A disturbed answer is common on a long cable, and the next one is usually right
        value = self._read()
        if value is None:
            value = self._read()
        if value is None:
            raise ModuleError("The sensor's answer was damaged, twice in a row. Check its wiring and its resistor")
        if value == POWER_ON and (self.last is None or abs(self.last - POWER_ON) > 5):
            raise ModuleError("The sensor lost its power for a moment: it gave 85 °C, which is what it begins with")
        self.last = value
        return {0: value}

    def _read(self) -> float | None:
        """A new measurement, which takes up to 0.75 seconds. None if it was damaged: Linux gives nothing then."""
        try:
            text = (self.folder / "temperature").read_text().strip()
            # A bad connection can read as nothing but zeros. Their checksum fits, and Linux takes them for 0 °C. A
            # sensor never sends that, not even at 0 °C. This file measures again, and begins with the bytes that came
            if text == "0":
                came, _, checked = (self.folder / "w1_slave").read_text().partition("\n")[0].partition(":")
                if not came.strip("0 ") or not checked.endswith("YES"):
                    return None
        except FileNotFoundError:
            raise ModuleError("The sensor is no longer on the 1-Wire bus") from None
        except OSError:
            return None
        return int(text) / 1000 if text else None


def _sensors() -> list[Path]:
    return sorted(path for path in DEVICES.glob("*-*") if path.name[:2] in FAMILIES)
