"""Lengths of time and amounts of data, written as people say them: 1 d 1 h 36 min, and 4.34 GB.

They're stored in one unit whatever their size, seconds and megabytes. So a measurement of one is shown this way until
its user chooses a unit for it. ``written`` in ``web/static/dashboard.js`` does the same for the values of a graph.
"""

SECOND, MEGABYTE = "second", "megabyte"
# What each has of the stored unit, the smallest first
_SHORT = ((1e-6, "µs"), (1e-3, "ms"), (1.0, "s"))
_DATA = ((1e-3, "kB"), (1.0, "MB"), (1e3, "GB"), (1e6, "TB"))
MINUTE, HOUR, DAY = 60, 3600, 86400
# Steps for a scale of time: what a clock and a calendar have, and not 5,000 seconds
STEPS = (
    1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400, 172800, 432000, 864000,
)  # fmt: skip


def automatic(stored: str, chosen: str | None) -> str:
    """The unit values are stored in where they're written this way, or "".

    :param chosen: the unit a user chose to have them in
    """
    return stored if not chosen and stored in (SECOND, MEGABYTE) else ""


def number(value: float) -> str:
    """A value as text: more decimals the smaller it is, so 0.512 and 1013.2 both read well."""
    size = abs(value)
    if size >= 1000:
        return f"{value:,.0f}"
    if size >= 100:
        return f"{value:.1f}"
    if size >= 1:
        return f"{value:.2f}"
    return f"{value:.3g}" if value else "0"


def round_number(value: float) -> str:
    """A value that's a limit or an end of a scale: 200, and not 200.0."""
    text = number(value)
    return text.rstrip("0").rstrip(".") if "." in text and "e" not in text else text


def written(value: float, stored: str, decimals: int | None = None) -> tuple[str, str]:
    """A value with its unit. The unit is "" for a length of time that has several.

    :param stored: SECOND or MEGABYTE
    :param decimals: how many decimal places, where it's one number
    """
    if stored == SECOND and abs(round(value, 2)) >= MINUTE:
        return _span(value), ""
    size, symbol = _unit(value, stored)
    return _digits(value / size, decimals), symbol


def written_of(value: float, full: float, stored: str, decimals: int | None = None) -> tuple[str, str]:
    """A value as a part of all there is, both in the unit that suits the whole: "0.87" and "of 3.97 GB"."""
    if stored == SECOND:
        text, symbol = written(value, stored, decimals)
        return f"{text} {symbol}".rstrip(), "of " + said(full, stored)
    size, symbol = _unit(full, stored)
    return _digits(value / size, decimals), f"of {round_number(full / size)} {symbol}"


def said(value: float, stored: str) -> str:
    """A value with its unit as one text, without noughts at its end: 1 GB, 1 d 12 h."""
    if stored == SECOND and abs(round(value, 2)) >= MINUTE:
        return _span(value)
    size, symbol = _unit(value, stored)
    return f"{round_number(value / size)} {symbol}"


def _digits(value: float, decimals: int | None) -> str:
    return number(value) if decimals is None else f"{value:,.{decimals}f}"


def _unit(value: float, stored: str) -> tuple[float, str]:
    """The largest unit that a value has at least one of."""
    units = _SHORT if stored == SECOND else _DATA
    if not value:
        return 1.0, "s" if stored == SECOND else "MB"
    return next((one for one in reversed(units) if abs(value) >= one[0] * 0.999995), units[0])


def _span(seconds: float) -> str:
    """A length of time of a minute or more, as exactly as one wants to know it: to the second up to an hour, to the
    minute up to ten days, to the hour up to a hundred, and then in days."""
    size = abs(seconds)
    exact = 1 if size < HOUR else MINUTE if size < 10 * DAY else HOUR if size < 100 * DAY else DAY
    left, parts = int(size / exact + 0.5) * exact, []
    for length, symbol in ((DAY, "d"), (HOUR, "h"), (MINUTE, "min"), (1, "s")):
        many, left = divmod(left, length)
        if many:
            parts.append(f"{many:,} {symbol}")
    return ("-" if seconds < 0 else "") + " ".join(parts)
