"""Whether a Raspberry Pi gets enough voltage, as its firmware sees it.

The kernel's raspberrypi-hwmon driver asks the firmware every 2 seconds whether the voltage was too low
since it last asked. So a dip of a moment is seen too, and stands for 2 seconds: reading it more often than that
misses none."""

import asyncio
from pathlib import Path

from mycodo.module import Input, InputModule, ModuleError, SetupError

MODULE: InputModule = {
    "kind": "input",
    "id": "raspberry_pi_power",
    "name": "Raspberry Pi: power supply",
    "manufacturer": "Raspberry Pi",
    "description": "Records when the voltage a Raspberry Pi gets is too low: 1 from when it drops, 0 when it's right "
    "again. A Pi with too little voltage slows down, loses USB devices or restarts, often without a word about why.",
    "guide": [
        "The usual causes are a power supply that's too weak, a thin or long USB cable, or something on the Pi's USB "
        "ports or pins that takes a lot of current, such as a disk or a relay board.",
    ],
    "interfaces": ["none"],
    "listens": True,
    "measurements": [
        {
            "channel": 0,
            "kind": "boolean",
            "unit": "bool",
            "name": "Voltage too low",
            "on_change": True,
            "help": "The Pi says only whether it is, not what the voltage is.",
        }
    ],
}

SENSORS = Path("/sys/class/hwmon")
LOOK_EVERY = 1.0


class RaspberryPiPower(Input):
    def setup(self) -> None:
        for sensor in sorted(SENSORS.glob("hwmon*")):
            try:
                if (sensor / "name").read_text().strip() == "rpi_volt":
                    self.file = sensor / "in0_lcrit_alarm"
                    return
            except OSError:
                continue
        raise SetupError("Only a Raspberry Pi says whether its voltage is too low, and this computer doesn't")

    async def listen(self) -> None:
        was = None
        while not self.stopping:
            low = self._low()
            if low is not was:
                if low:
                    self.log.warning("The voltage is too low")
                elif was:
                    self.log.info("The voltage is right again")
                self.store({0: 1.0 if low else 0.0})
                was = low
            await asyncio.sleep(LOOK_EVERY)

    def _low(self) -> bool:
        try:
            # What the driver heard last: reading it asks nothing of the hardware
            return self.file.read_text().strip() != "0"
        except OSError as error:
            raise ModuleError(f"The Raspberry Pi didn't say whether its voltage is right: {error}") from None
