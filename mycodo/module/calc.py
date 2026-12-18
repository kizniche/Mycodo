"""Calculations modules share. Temperatures are in celsius, humidity in percent, pressures in pascal."""

import math


def dewpoint(temperature: float, humidity: float) -> float:
    """The temperature at which this air's water would condense (Magnus formula, over water or ice)."""
    if humidity <= 0:
        raise ValueError("Dew point needs a humidity above 0 %")
    b, c = (243.12, 17.62) if temperature >= 0 else (272.62, 22.46)
    gamma = math.log(humidity / 100.0) + c * temperature / (b + temperature)
    return b * gamma / (c - gamma)


def saturated_vapor_pressure(temperature: float) -> float:
    """The most water vapor air at this temperature can hold, as its pressure."""
    return 610.7 * 10 ** (7.5 * temperature / (237.3 + temperature))


def vapor_pressure_deficit(temperature: float, humidity: float) -> float:
    """How much more water vapor the air could hold, as a pressure."""
    return (100.0 - humidity) / 100.0 * saturated_vapor_pressure(temperature)
