"""Pulses on a pin, counted with the kernel's own time of each: a flow meter, a fan's tachometer, an
anemometer, an energy meter's LED. What Mycodo 8's hall_flow, rpi_signal_revolutions and rpi_edge did,
without pigpio."""

import time

from mycodo.module import Input, InputModule, ModuleError

MODULE: InputModule = {
    "kind": "input",
    "id": "pulse_counter",
    "name": "GPIO pin: pulses",
    "manufacturer": "Mycodo",
    "description": "Counts pulses on a pin: their frequency, and from it revolutions per minute, a flow, and a "
    "total, for a flow meter, a fan's tachometer or an anemometer. Accurate to about a thousand pulses a "
    "second; faster ones are partly lost.",
    "interfaces": ["gpio"],
    "listens": True,
    "measurements": [
        {"channel": 0, "kind": "frequency", "unit": "hertz", "name": "Pulses per second"},
        {
            "channel": 1,
            "kind": "revolutions",
            "unit": "rpm",
            "enabled": False,
            "help": "For a fan: tick it, and set the pulses per revolution.",
        },
        {
            "channel": 2,
            "kind": "rate_volume",
            "unit": "liter_per_minute",
            "name": "Flow",
            "enabled": False,
            "help": "For a flow meter: tick it, and set the pulses per liter.",
        },
        {
            "channel": 3,
            "kind": "volume",
            "unit": "liter",
            "name": "Total",
            "enabled": False,
            "help": "All that has flowed while this was ticked, also over restarts.",
        },
    ],
    "options": [
        {"id": "pin", "type": "gpio_pin", "label": "Pin", "required": True},
        {
            "id": "every",
            "type": "duration",
            "label": "Recorded every",
            "default": 60,
            "min": 1,
            "max": 86400,
            "help": "The pulses are counted over this time, and what they come to is recorded at its end.",
        },
        {
            "id": "count",
            "type": "select",
            "label": "Counted",
            "choices": ["rising", "falling", "both"],
            "default": "rising",
            "help": "Which changes of the pin's level are a pulse: low to high, high to low, or both.",
        },
        {
            "id": "pulses_per",
            "type": "number",
            "label": "Pulses per revolution or per liter",
            "default": 1,
            "min": 0.000001,
            "help": "From the sensor's datasheet: a fan often gives 2 per revolution, and a flow meter says "
            "its pulses per liter. Used for revolutions per minute, the flow and the total.",
        },
        {
            "id": "pull",
            "type": "select",
            "label": "Pin's resistor",
            "choices": ["none", "up", "down"],
            "default": "up",
            "help": "Up for a sensor that pulls the pin low (open collector, as most hall sensors and fans).",
        },
        {
            "id": "debounce",
            "type": "number",
            "label": "Debounce",
            "default": 0,
            "min": 0,
            "max": 1,
            "unit": "seconds",
            "advanced": True,
            "help": "How long a level has to last to count, for a reed switch that bounces. 0 for an "
            "electronic sensor: a debounce longer than a pulse loses it.",
        },
    ],
}

# Where the total is kept between restarts, and how often it's saved there: the device's state is
# in the database, on the SD card
TOTAL = "total"
SAVE_EVERY = 60.0


class PulseCounter(Input):
    def setup(self) -> None:
        options = self.options
        self.pin = self.bus.input_pin(pull=options.pull, debounce=options.debounce or None, edges=True)
        # Kept only while the total is recorded
        self.keeps_total = 3 in self.measurements
        self.total = float(self.state.get(TOTAL, 0.0)) if self.keeps_total else 0.0
        self._saved_at = time.monotonic()

    def counts(self, rising: bool) -> bool:
        wanted = str(self.options.count)
        return wanted == "both" or (wanted == "rising") == rising

    def listen(self) -> None:
        every = float(self.options.every)
        started = time.monotonic()
        pulses = lost = 0
        last_count: int | None = None
        while not self.stopping:
            left = started + every - time.monotonic()
            for edge in self.pin.edges(max(0.0, left)):
                if last_count is not None and edge.count > last_count + 1:
                    # The kernel keeps so many changes between two reads; more came than were read
                    lost += edge.count - last_count - 1
                last_count = edge.count
                if self.counts(edge.rising):
                    pulses += 1
            now = time.monotonic()
            if now - started < every or self.stopping:
                continue
            if lost:
                self.log.warning(
                    "%d changes of the pin's level were lost: pulses came faster than they were read", lost
                )
            self.record(pulses, now - started)
            started, pulses, lost = now, 0, 0

    def record(self, pulses: int, seconds: float) -> None:
        if seconds <= 0:
            raise ModuleError("A count over no time")
        frequency = pulses / seconds
        per = float(self.options.pulses_per)
        self.total += pulses / per
        if self.keeps_total and time.monotonic() - self._saved_at >= SAVE_EVERY:
            self.save_total()
        self.store({0: frequency, 1: frequency * 60 / per, 2: frequency * 60 / per, 3: self.total})

    def save_total(self) -> None:
        self.state[TOTAL] = self.total
        self._saved_at = time.monotonic()

    def teardown(self) -> None:
        if getattr(self, "keeps_total", False):
            # What was counted since it was last saved
            self.save_total()
        pin = getattr(self, "pin", None)
        if pin is not None:
            pin.close()
