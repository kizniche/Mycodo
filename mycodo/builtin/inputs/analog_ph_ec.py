"""Analog pH and EC probes on an ADS1115: their voltages, calibrated with solutions and corrected for temperature."""

from typing import Any, NamedTuple

from mycodo.builtin.inputs import _ads1115
from mycodo.module import Input, InputModule, ModuleError, SetupError

PH, EC = "ph", "ec"
NAMES = {PH: "pH", EC: "EC"}


class Point(NamedTuple):
    """A solution, and what the probe gave in it."""

    volts: float
    value: float
    temperature: float


# What it goes by where nothing was calibrated. With one solution, what a volt makes is still taken from these
TYPICAL = {
    PH: (Point(1.5, 7.0, 25.0), Point(2.032, 4.0, 25.0)),
    EC: (Point(0.232, 1413.0, 25.0), Point(2.112, 12880.0, 25.0)),
}
UNITS = {PH: "", EC: " µS/cm"}


def _channel(which: str, default: int) -> Any:
    return {
        "id": f"adc_channel_{which}",
        "type": "select",
        "label": f"ADC Channel: {NAMES[which]}",
        "choices": [{"value": channel, "label": f"Channel {channel}"} for channel in range(4)],
        "default": default,
        "required": True,
        "help": f"The pin of the ADS1115 that the {NAMES[which]} probe's board is connected to. Without such a probe, "
        "turn off its measurement.",
    }


def _solution(which: str) -> Any:
    """The field for what's on the bottle."""
    if which == PH:
        return {"label": "Calibration Buffer pH", "min": 0, "max": 14, "default": 7.0}
    return {"label": "Calibration Standard EC", "unit": "µS/cm", "min": 0, "default": 1413.0}


def _commands(which: str) -> Any:
    name = NAMES[which]
    slots = [
        {
            "id": f"calibrate_{which}_slot_{slot}",
            "label": f"Calibrate {name}, Slot {slot}",
            "help": f"With the probe in the {'first' if slot == 1 else 'second'} solution, and once the value stays "
            "the same.",
            "fields": [
                {
                    "id": f"calibration_{which}",
                    "type": "number",
                    "required": True,
                    "help": "As it's on the bottle, for 25 °C.",
                }
                | _solution(which)
                | {"default": TYPICAL[which][slot - 1].value}
            ],
        }
        for slot in (1, 2)
    ]
    fields = []
    for slot, point in enumerate(TYPICAL[which], start=1):
        fields += [
            {
                "id": f"{which}_cal_v{slot}",
                "type": "number",
                "label": f"Slot {slot}: Voltage",
                "unit": "V",
                "default": point.volts,
                "required": True,
            },
            {"id": f"{which}_cal_{which}{slot}", "type": "number", "required": True}
            | _solution(which)
            | {"label": f"Slot {slot}: {name}", "default": point.value},
            {
                "id": f"{which}_cal_t{slot}",
                "type": "number",
                "label": f"Slot {slot}: Temperature",
                "unit": "°C",
                "min": 0,
                "max": 100,
                "default": point.temperature,
                "required": True,
            },
        ]
    return [
        *slots,
        {
            "id": f"clear_{which}_calibrate_slots",
            "label": f"Clear {name} Calibration Slots",
            "help": "Goes back to the typical values.",
            "confirm": f"Clear the {name} calibration?",
        },
        {
            "id": f"enter_{which}_calibration",
            "label": f"Enter {name} Calibration",
            "help": "For a calibration you have already, such as from Mycodo 8 or from another Input. Show Calibration "
            "lists the values.",
            "advanced": True,
            "fields": fields,
        },
    ]


MODULE: InputModule = {
    "kind": "input",
    "id": "analog_ph_ec",
    "name": "ADS1115: Generic Analog pH/EC",
    "manufacturer": "Texas Instruments",
    "description": "pH and electrical conductivity from probes whose boards give a voltage, measured by an ADS1115.",
    "guide": [
        "Each probe needs a board of its own that turns what the probe gives into a voltage, and the board's output "
        "goes to a pin of the ADS1115. With only one of the two probes, turn off the other measurement.",
        "Calibrate each probe before you rely on it. Until then it goes by typical values, which can be far off for "
        "your probe. Put it in a solution, wait until the value stays the same, and press Calibrate for slot 1. Rinse "
        "it, and do the same in a second solution with slot 2. The two should be on both sides of what you'll "
        "measure, such as pH 7 and pH 4.",
        "If you select a temperature, its sensor has to be in the same water as the probes, also while you calibrate.",
    ],
    "links": {"datasheet": "https://cdn-shop.adafruit.com/datasheets/ads1115.pdf"},
    "interfaces": ["i2c"],
    "period": 15,
    "measurements": [
        {"channel": 0, "kind": "ion_concentration", "unit": "ph", "range": [0, 14]},
        {"channel": 1, "kind": "electrical_conductivity", "unit": "microsiemens_per_centimeter", "help": "At 25 °C."},
    ],
    "options": [
        *_ads1115.OPTIONS,
        _channel(PH, 0),
        _channel(EC, 1),
        {
            "id": "temperature_comp_meas",
            "type": "measurement",
            "label": "Temperature Compensation: Measurement",
            "kinds": ["temperature"],
            "help": "The temperature of the water, which both probes depend on. The EC changes by about 2 % for each "
            "°C. The pH changes little: at pH 6, 10 °C make a difference of about 0.03. Without one, it goes by 25 °C.",
        },
        {
            "id": "max_age",
            "type": "duration",
            "label": "Temperature Compensation: Max Age",
            "min": 1,
            "default": 120,
            "required": True,
            "show_if": {"option": "temperature_comp_meas", "given": True},
            "help": "An older temperature isn't used. The Input says so, and goes on with the last one.",
        },
    ],
    "commands": [
        *_commands(PH),
        *_commands(EC),
        {"id": "show_calibration", "label": "Show Calibration", "help": "What both probes go by now."},
    ],
}

# The temperature without a measurement of it, and the one that an EC is given for
ROOM = 25.0
KELVIN = 273.15
# The pH at which a probe gives the same voltage at any temperature
SAME_AT_ANY = 7.0
# How much more a solution conducts for each °C
PER_DEGREE = 0.02
# Volts that two solutions have to be apart at least
APART = 0.005


def at_temperature(which: str, value: float, temperature: float) -> float:
    """What the voltage goes up or down with in a straight line, from a pH or an EC and the temperature."""
    if which == PH:
        # By Nernst's equation: the further from pH 7 and the warmer, the more
        return (value - SAME_AT_ANY) * (temperature + KELVIN)
    return value * (1 + PER_DEGREE * (temperature - ROOM))


def value_of(which: str, x: float, temperature: float) -> float:
    """The other way around."""
    if which == PH:
        return SAME_AT_ANY + x / (temperature + KELVIN)
    return x / (1 + PER_DEGREE * (temperature - ROOM))


def line(which: str, points: tuple[Point, Point]) -> tuple[float, float]:
    """The line through two solutions: how much a volt makes, and where it begins."""
    (volts, x), (other_volts, other_x) = (
        (point.volts, at_temperature(which, point.value, point.temperature)) for point in points
    )
    if points[0].value == points[1].value or x == other_x:
        raise ModuleError(
            f"Both slots have the same {NAMES[which]}, and they need two different solutions. To calibrate anew in "
            "another order, clear the slots first"
        )
    if abs(volts - other_volts) < APART:
        raise ModuleError(
            f"The {NAMES[which]} probe gives the same voltage in both solutions: {volts:.3f} V and {other_volts:.3f} "
            "V. Check its cable, the channel, and that it's in the solution"
        )
    slope = (x - other_x) / (volts - other_volts)
    return slope, x - slope * volts


class AnalogPHEC(Input):
    def setup(self) -> None:
        self.adc = _ads1115.Converter(self.bus.i2c(), self.options, self.sleep)
        self.channels_of = {PH: self.options.adc_channel_ph, EC: self.options.adc_channel_ec}
        # What's recorded, and its channel here
        self.recorded = {which: number for number, which in enumerate((PH, EC)) if number in self.measurements}
        if len(self.recorded) == 2 and self.channels_of[PH] == self.channels_of[EC]:
            raise SetupError("The pH and the EC can't be measured on the same channel of the ADS1115")
        self.last_temperature = ROOM

    def measure(self) -> dict[int, float]:
        temperature, missing = self._temperature()
        values, beyond = {}, []
        for which, number in self.recorded.items():
            volts, too_far = self.adc.volts(self.channels_of[which])
            slope, start = self._line(which)
            value = value_of(which, slope * volts + start, temperature)
            # A dry EC probe is a little beside 0
            values[number] = max(value, 0.0) if which == EC else value
            if too_far:
                beyond.append(self.channels_of[which])
        self.problem(_ads1115.beyond(self.adc, beyond) or missing)
        return values

    def _temperature(self) -> tuple[float, str]:
        """That of the water, and what's wrong if there's none."""
        chosen = self.options.temperature_comp_meas
        if not chosen:
            return ROOM, ""
        temperature = self.latest(chosen, self.options.max_age)
        if temperature is None:
            return self.last_temperature, (
                "There's no recent temperature for the compensation. It goes by "
                f"{self.last_temperature:.4g} °C until there is"
            )
        self.last_temperature = temperature
        return temperature, ""

    def _line(self, which: str) -> tuple[float, float]:
        """What a probe goes by."""
        first, second = self._calibrated(which)
        if first and second:
            return line(which, (first, second))
        slope, start = line(which, TYPICAL[which])
        known = first or second
        if known:
            # The typical slope, through the one solution that it was in
            start = at_temperature(which, known.value, known.temperature) - slope * known.volts
        return slope, start

    def _calibrated(self, which: str) -> list[Point | None]:
        kept = self.state.get(which) or [None, None]
        return [Point(*point) if point else None for point in kept]

    def _calibrate(self, which: str, slot: int, value: float) -> str:
        temperature, missing = self._temperature()
        if missing:
            raise ModuleError(
                "There's no recent temperature of the solution. Check the sensor that was selected for it"
            )
        volts, too_far = self.adc.volts(self.channels_of[which])
        if too_far:
            raise ModuleError(_ads1115.beyond(self.adc, [self.channels_of[which]]))
        points = self._calibrated(which)
        points[slot - 1] = Point(volts, value, temperature)
        return self._keep(which, points)

    def _keep(self, which: str, points: list[Point | None]) -> str:
        first, second = points
        if first and second:
            # Nothing is saved when this can't be right
            line(which, (first, second))
        self.state[which] = [list(point) if point else None for point in points]
        return self._says(which)

    def _says(self, which: str) -> str:
        points = self._calibrated(which)
        if not any(points):
            return f"{NAMES[which]}: not calibrated, it goes by typical values"
        slots = [
            f"slot {slot}: {point.volts:.4g} V at {'pH ' if which == PH else ''}{point.value:.6g}{UNITS[which]} and "
            f"{point.temperature:.4g} °C"
            if point
            else f"slot {slot}: not calibrated"
            for slot, point in enumerate(points, start=1)
        ]
        return f"{NAMES[which]}, {', '.join(slots)}"

    def calibrate_ph_slot_1(self, calibration_ph: float) -> str:
        return self._calibrate(PH, 1, calibration_ph)

    def calibrate_ph_slot_2(self, calibration_ph: float) -> str:
        return self._calibrate(PH, 2, calibration_ph)

    def calibrate_ec_slot_1(self, calibration_ec: float) -> str:
        return self._calibrate(EC, 1, calibration_ec)

    def calibrate_ec_slot_2(self, calibration_ec: float) -> str:
        return self._calibrate(EC, 2, calibration_ec)

    def clear_ph_calibrate_slots(self) -> str:
        return self._keep(PH, [None, None])

    def clear_ec_calibrate_slots(self) -> str:
        return self._keep(EC, [None, None])

    def enter_ph_calibration(self, **values: float) -> str:
        return self._enter(PH, values)

    def enter_ec_calibration(self, **values: float) -> str:
        return self._enter(EC, values)

    def _enter(self, which: str, values: dict[str, float]) -> str:
        return self._keep(
            which,
            [
                Point(
                    values[f"{which}_cal_v{slot}"], values[f"{which}_cal_{which}{slot}"], values[f"{which}_cal_t{slot}"]
                )
                for slot in (1, 2)
            ],
        )

    def show_calibration(self) -> str:
        return ". ".join(self._says(which) for which in (PH, EC))
