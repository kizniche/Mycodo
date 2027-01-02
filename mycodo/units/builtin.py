"""The units, dimensions and kinds of measurement that come with Mycodo.

A unit converts to the others of its group: ``value * factor + offset`` gives the value in the
group's base unit. A unit without a group converts to nothing else. tests/units checks every
factor here against Pint, the units library.
"""

from fractions import Fraction

from mycodo.units.types import Dimension, Kind, Unit

_F = Fraction(5, 9)

# key, name, symbol, group, factor, offset. Decimals are written as text, so they're exact.
_UNITS: tuple[tuple[str, str, str, str | None, int | str | Fraction, int | str | Fraction], ...] = (
    # Temperature, base kelvin
    ("celsius", "Celsius", "°C", "temperature", 1, "273.15"),
    ("fahrenheit", "Fahrenheit", "°F", "temperature", _F, Fraction("459.67") * _F),
    ("kelvin", "Kelvin", "K", "temperature", 1, 0),
    # Parts of a whole, base 1
    ("decimal", "Decimal", "", "ratio", 1, 0),
    ("percent", "Percent", "%", "ratio", "0.01", 0),
    ("ppt", "Parts per thousand", "ppt", "ratio", "0.001", 0),
    ("ppm", "Parts per million", "ppm", "ratio", Fraction(1, 10**6), 0),
    ("ppb", "Parts per billion", "ppb", "ratio", Fraction(1, 10**9), 0),
    # Pressure, base pascal
    ("pascal", "Pascal", "Pa", "pressure", 1, 0),
    ("hectopascal", "Hectopascal", "hPa", "pressure", 100, 0),
    ("kilopascal", "Kilopascal", "kPa", "pressure", 1000, 0),
    ("psi", "Pounds per square inch", "psi", "pressure", "6894.757293168361", 0),
    ("centimeter_of_water", "Centimeters of water", "cmH₂O", "pressure", "98.0665", 0),
    # Length, base meter
    ("meter", "Meter", "m", "length", 1, 0),
    ("centimeter", "Centimeter", "cm", "length", "0.01", 0),
    ("millimeter", "Millimeter", "mm", "length", "0.001", 0),
    ("foot", "Foot", "ft", "length", "0.3048", 0),
    # Speed, base meter per second
    ("meter_per_second", "Meters per second", "m/s", "speed", 1, 0),
    ("mile_per_hour", "Miles per hour", "mph", "speed", "0.44704", 0),
    ("knot", "Knot", "kn", "speed", Fraction(1852, 3600), 0),
    # Acceleration, base meter per second squared
    ("meter_per_second_squared", "Meters per second squared", "m/s²", "acceleration", 1, 0),
    ("g_force", "G-force", "g", "acceleration", "9.80665", 0),
    # Frequency, base hertz
    ("hertz", "Hertz", "Hz", "frequency", 1, 0),
    ("kilohertz", "Kilohertz", "kHz", "frequency", 1000, 0),
    ("megahertz", "Megahertz", "MHz", "frequency", 10**6, 0),
    # Time, base second
    ("microsecond", "Microsecond", "µs", "time", Fraction(1, 10**6), 0),
    ("second", "Second", "s", "time", 1, 0),
    ("minute", "Minute", "min", "time", 60, 0),
    ("hour", "Hour", "h", "time", 3600, 0),
    ("day", "Day", "d", "time", 86400, 0),
    # Data, base byte
    ("kilobyte", "Kilobyte", "kB", "data", 1000, 0),
    ("megabyte", "Megabyte", "MB", "data", 10**6, 0),
    ("gigabyte", "Gigabyte", "GB", "data", 10**9, 0),
    # Electrical
    ("volt", "Volt", "V", "voltage", 1, 0),
    ("millivolt", "Millivolt", "mV", "voltage", "0.001", 0),
    ("ampere", "Ampere", "A", "current", 1, 0),
    ("milliampere", "Milliampere", "mA", "current", "0.001", 0),
    # Volume, base liter
    ("liter", "Liter", "L", "volume", 1, 0),
    ("milliliter", "Milliliter", "mL", "volume", "0.001", 0),
    # Mass, base kilogram
    ("kilogram", "Kilogram", "kg", "mass", 1, 0),
    ("gram", "Gram", "g", "mass", "0.001", 0),
    # Volume flow, base liter per second
    ("liter_per_second", "Liters per second", "L/s", "flow", 1, 0),
    ("liter_per_minute", "Liters per minute", "L/min", "flow", Fraction(1, 60), 0),
    ("liter_per_hour", "Liters per hour", "L/h", "flow", Fraction(1, 3600), 0),
    # Units that convert to nothing else
    ("none", "Unitless", "", None, 1, 0),
    ("bool", "Boolean", "", None, 1, 0),
    ("degree", "Degree", "°", None, 1, 0),
    ("bearing", "Bearing", "°", None, 1, 0),
    ("watt", "Watt", "W", None, 1, 0),
    ("volt_ampere", "Volt-ampere", "VA", None, 1, 0),
    ("volt_ampere_reactive", "Volt-ampere reactive", "var", None, 1, 0),
    ("kilowatt_hour", "Kilowatt-hour", "kWh", None, 1, 0),
    ("ohm", "Ohm", "Ω", None, 1, 0),
    ("lux", "Lux", "lx", None, 1, 0),
    ("full_spectrum", "Full spectrum", "full", None, 1, 0),
    ("infrared", "Infrared", "IR", None, 1, 0),
    ("ultraviolet", "Ultraviolet", "UV", None, 1, 0),
    ("visible", "Visible", "visible", None, 1, 0),
    ("eight_bit_color", "8-bit color", "8-bit", None, 1, 0),
    ("cie", "CIE", "CIE", None, 1, 0),
    ("ph", "pH", "pH", None, 1, 0),
    ("cpu_load", "CPU load", "", None, 1, 0),
    ("decibel", "Decibel", "dB", None, 1, 0),
    ("decibel_milliwatt", "Decibel-milliwatts", "dBm", None, 1, 0),
    ("steps", "Steps", "steps", None, 1, 0),
    ("rpm", "Revolutions per minute", "rpm", None, 1, 0),
    ("counts_per_minute", "Counts per minute", "cpm", None, 1, 0),
    ("microsievert_per_hour", "Microsieverts per hour", "µSv/h", None, 1, 0),
    ("microsiemens_per_centimeter", "Microsiemens per centimeter", "µS/cm", "conductivity", 1, 0),
    ("millisiemens_per_centimeter", "Millisiemens per centimeter", "mS/cm", "conductivity", 1000, 0),
    ("microtesla", "Microtesla", "µT", None, 1, 0),
    ("milligram_per_liter", "Milligrams per liter", "mg/L", None, 1, 0),
    ("microgram_per_cubic_meter", "Micrograms per cubic meter", "µg/m³", None, 1, 0),
    ("kilogram_per_kilogram", "Kilograms per kilogram", "kg/kg", None, 1, 0),
    ("kilojoule_per_kilogram", "Kilojoules per kilogram", "kJ/kg", None, 1, 0),
    ("cubic_meter_per_kilogram", "Cubic meters per kilogram", "m³/kg", None, 1, 0),
    ("ppm_per_minute", "Parts per million per minute", "ppm/min", None, 1, 0),
)

UNITS: dict[str, Unit] = {row[0]: Unit(*row[:4], Fraction(row[4]), Fraction(row[5])) for row in _UNITS}

# key, name, the unit its values are stored in, the units it can be shown in
_DIMENSIONS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    ("temperature", "Temperature", "celsius", ("celsius", "fahrenheit", "kelvin")),
    ("percentage", "Percentage", "percent", ("percent", "decimal")),
    ("concentration", "Concentration", "ppm", ("ppm", "ppb", "ppt", "percent")),
    ("pressure", "Pressure", "pascal", ("pascal", "hectopascal", "kilopascal", "psi", "centimeter_of_water")),
    ("length", "Length", "meter", ("meter", "centimeter", "millimeter", "foot")),
    ("speed", "Speed", "meter_per_second", ("meter_per_second", "mile_per_hour", "knot")),
    ("acceleration", "Acceleration", "meter_per_second_squared", ("meter_per_second_squared", "g_force")),
    ("frequency", "Frequency", "hertz", ("hertz", "kilohertz", "megahertz")),
    ("duration", "Duration", "second", ("second", "minute", "hour", "day", "microsecond")),
    ("data", "Data", "megabyte", ("megabyte", "kilobyte", "gigabyte")),
    ("voltage", "Voltage", "volt", ("volt", "millivolt")),
    ("current", "Current", "ampere", ("ampere", "milliampere")),
    ("volume", "Volume", "liter", ("liter", "milliliter")),
    ("mass", "Mass", "kilogram", ("kilogram", "gram")),
    (
        "conductivity",
        "Conductivity",
        "microsiemens_per_centimeter",
        ("microsiemens_per_centimeter", "millisiemens_per_centimeter"),
    ),
    ("flow", "Volume flow", "liter_per_second", ("liter_per_second", "liter_per_minute", "liter_per_hour")),
)

DIMENSIONS: dict[str, Dimension] = {row[0]: Dimension(*row) for row in _DIMENSIONS}


def _kind(key: str, name: str, dimension: str | None, *units: str) -> Kind:
    """A kind in a dimension is offered the dimension's units, unless it lists its own."""
    if dimension is not None and not units:
        units = DIMENSIONS[dimension].units
    return Kind(key, name, dimension, units)


# The first unit is the one a new measurement of the kind gets
_KINDS: tuple[Kind, ...] = (
    _kind("acceleration", "Acceleration", "acceleration"),
    _kind("acceleration_x", "Acceleration (X)", "acceleration"),
    _kind("acceleration_y", "Acceleration (Y)", "acceleration"),
    _kind("acceleration_z", "Acceleration (Z)", "acceleration"),
    _kind("adc", "ADC", None, "none"),
    _kind("altitude", "Altitude", "length", "meter", "foot"),
    _kind("angle", "Angle", None, "degree"),
    _kind("battery", "Battery", "percentage"),
    _kind("boolean", "Boolean", None, "bool"),
    _kind("brightness", "Brightness", "percentage"),
    _kind("co2", "Carbon dioxide", "concentration"),
    _kind("color_red", "Color (red)", None, "eight_bit_color"),
    _kind("color_green", "Color (green)", None, "eight_bit_color"),
    _kind("color_blue", "Color (blue)", None, "eight_bit_color"),
    _kind("color_temperature", "Color temperature", None, "kelvin"),
    _kind("color_x", "Color (x)", None, "cie"),
    _kind("color_y", "Color (y)", None, "cie"),
    _kind("color_luminance", "Color (Y)", None, "cie"),
    _kind("cpu_load_1m", "CPU load (1 minute)", None, "cpu_load"),
    _kind("cpu_load_5m", "CPU load (5 minutes)", None, "cpu_load"),
    _kind("cpu_load_15m", "CPU load (15 minutes)", None, "cpu_load"),
    _kind("cpu_use", "CPU use", "percentage"),
    _kind("dewpoint", "Dew point", "temperature"),
    _kind("direction", "Direction", None, "bearing"),
    _kind("disk_space", "Disk space", "data"),
    _kind("disk_use", "Disk use", "percentage"),
    _kind("dissolved_oxygen", "Dissolved oxygen", None, "milligram_per_liter"),
    _kind("duration_time", "Duration", "duration", "second", "minute", "hour", "day"),
    _kind("duty_cycle", "Duty cycle", "percentage"),
    _kind("edge", "GPIO edge", None, "bool"),
    _kind("electrical_conductivity", "Electrical conductivity", "conductivity"),
    _kind("electrical_current", "Electrical current", "current"),
    _kind("electrical_potential", "Electrical potential", "voltage"),
    _kind("energy", "Energy", None, "kilowatt_hour"),
    _kind("frequency", "Frequency", "frequency"),
    _kind("gpio_state", "GPIO state", None, "bool"),
    _kind("hue", "Hue", None, "degree"),
    _kind("humidity", "Humidity", "percentage"),
    _kind("humidity_ratio", "Humidity ratio", None, "kilogram_per_kilogram"),
    _kind("ion_concentration", "Ion concentration", None, "ph"),
    _kind("length", "Length", "length"),
    _kind("light", "Light", None, "lux", "full_spectrum", "infrared", "ultraviolet", "visible"),
    _kind("magnetic_flux_density", "Magnetic flux density", None, "microtesla"),
    _kind("mass", "Mass", "mass"),
    _kind("memory", "Memory", "data"),
    _kind("memory_use", "Memory use", "percentage"),
    _kind("methane", "Methane", "concentration"),
    _kind("moisture", "Moisture", None, "none"),
    _kind("o2", "Oxygen", "concentration", "percent", "ppt", "ppm", "ppb"),
    _kind("oxidation_reduction_potential", "Oxidation reduction potential", "voltage", "millivolt", "volt"),
    _kind("particulate_matter_1_0", "PM1", None, "microgram_per_cubic_meter"),
    _kind("particulate_matter_2_5", "PM2.5", None, "microgram_per_cubic_meter"),
    _kind("particulate_matter_10_0", "PM10", None, "microgram_per_cubic_meter"),
    _kind("pid_p_value", "PID P-value", None, "none"),
    _kind("pid_i_value", "PID I-value", None, "none"),
    _kind("pid_d_value", "PID D-value", None, "none"),
    _kind("position_open", "Position open", "percentage"),
    _kind("power", "Power", None, "watt"),
    _kind("power_apparent", "Apparent power", None, "volt_ampere"),
    _kind("power_factor", "Power factor", None, "none"),
    _kind("power_reactive", "Reactive power", None, "volt_ampere_reactive"),
    _kind("pressure", "Pressure", "pressure"),
    _kind("pulse_width", "Pulse width", "duration", "microsecond", "second"),
    _kind("radiation_dose_rate", "Radiation dose rate", None, "counts_per_minute", "microsievert_per_hour"),
    _kind("rate_ppm", "PPM rate", None, "ppm_per_minute"),
    _kind("rate_volume", "Volume flow rate", "flow", "liter_per_hour", "liter_per_minute", "liter_per_second"),
    _kind("resistance", "Resistance", None, "ohm"),
    _kind("revolutions", "Revolutions", None, "rpm"),
    _kind("rotation", "Rotation", None, "steps"),
    _kind("salinity", "Salinity", "concentration", "ppt", "ppm"),
    _kind("saturation", "Saturation", "percentage"),
    # A setpoint is in the unit of what it's a setpoint for
    _kind("setpoint", "Setpoint", None, "none"),
    _kind("setpoint_band_min", "Band minimum", None, "none"),
    _kind("setpoint_band_max", "Band maximum", None, "none"),
    _kind("signal_strength", "Signal strength", None, "decibel_milliwatt"),
    _kind("signal_to_noise", "Signal-to-noise ratio", None, "decibel"),
    _kind("specific_enthalpy", "Specific enthalpy", None, "kilojoule_per_kilogram"),
    _kind("specific_gravity", "Specific gravity", None, "none"),
    _kind("specific_volume", "Specific volume", None, "cubic_meter_per_kilogram"),
    _kind("speed", "Speed", "speed"),
    _kind("temperature", "Temperature", "temperature"),
    _kind("total_dissolved_solids", "Total dissolved solids", "concentration", "ppm", "ppb"),
    _kind("unitless", "Unitless", None, "none"),
    _kind("vapor_pressure_deficit", "Vapor pressure deficit", "pressure", "pascal", "hectopascal", "kilopascal"),
    _kind("version", "Version", None, "none"),
    _kind("voc", "Volatile organic compounds", "concentration", "ppb", "ppm"),
    _kind("volume", "Volume", "volume"),
)

KINDS: dict[str, Kind] = {kind.key: kind for kind in _KINDS}
