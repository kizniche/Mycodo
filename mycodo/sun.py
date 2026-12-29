"""When the sun rises and sets at a place on a day.

By the formulas NOAA publishes for its solar calculator, which follow Jean Meeus, Astronomical Algorithms.
They're right to about a minute between 72 degrees north and south, and to some minutes nearer the poles,
where the sun moves along the horizon. Dawn and dusk are the same with the sun lower: that's the zenith.
Hills, buildings and the weather aren't in it.

Nothing here reads a clock or a setting. Every moment is in UTC.
"""

import dataclasses
import datetime
import math

UTC = datetime.UTC
# The zenith is the angle from straight above to the sun's middle. This is as its upper edge is on the horizon:
# half its width, and how much the air bends the light there
HORIZON = 90.833
_J2000 = datetime.datetime(2000, 1, 1, 12, tzinfo=UTC)
_MINUTE = datetime.timedelta(minutes=1)


@dataclasses.dataclass(frozen=True)
class Place:
    """Where something is, in degrees: north and east are above 0."""

    latitude: float
    longitude: float

    def __post_init__(self) -> None:
        # Not (a < b) rather than a > b: no number at all is refused as well
        if not -90 <= self.latitude <= 90:
            raise ValueError("The latitude is between -90 and 90 degrees")
        if not -180 <= self.longitude <= 180:
            raise ValueError("The longitude is between -180 and 180 degrees")


@dataclasses.dataclass(frozen=True)
class SunDay:
    """The sun on one day. ``rise`` and ``set`` are None on a day without them: ``up`` then says whether the
    sun is up all day or down all day. With another zenith they're when the sun passes that, and ``up`` says
    whether it's higher all day. The sunset is the one after this day's noon: near the poles in summer
    it can be after midnight. On a day with only one of the two, as a polar day or night begins or ends, both
    are None."""

    noon: datetime.datetime
    rise: datetime.datetime | None = None
    set: datetime.datetime | None = None
    up: bool = False


def sun(place: Place, day: datetime.date, zone: datetime.tzinfo, zenith: float = HORIZON) -> SunDay:
    """The sun at a place on a day of the calendar in a zone.

    :param zenith: which moment counts as sunrise and sunset, in degrees: 96 is civil dawn and dusk
    """
    if not 0 <= zenith <= 180:
        raise ValueError("The zenith is between 0 and 180 degrees")
    midday = datetime.datetime.combine(day, datetime.time(12), tzinfo=zone).astimezone(UTC)
    # By the mean sun, which is at the same time every day: where the zone is half a day off the sun, a day
    # would be left out or come twice when the real one passes from one side to the other
    minutes = midday.hour * 60 + midday.minute + midday.second / 60 + 4 * place.longitude
    mean = midday + _MINUTE * ((720 - minutes + 720) % 1440 - 720)
    noon = _passes(mean, mean)
    turned = [_turned(place, noon, zenith), _turned(place, noon, zenith)]
    found = [noon, noon]
    for which, side in enumerate((-1, 1)):
        # The sun's height changes in the hours between: a few rounds bring it to the second
        for _ in range(6):
            angle = _turned(place, found[which], zenith)
            turned[which] = angle
            if angle is None:
                break
            found[which] = _passes(mean, found[which]) + _MINUTE * 4 * angle * side
    if None in turned:
        # Up when it's higher than that even at its lowest, half a turn from noon
        return SunDay(noon, up=_height(place, noon + _MINUTE * 720) > 90 - zenith)
    return SunDay(noon, rise=found[0], set=found[1])


def _passes(mean: datetime.datetime, at: datetime.datetime) -> datetime.datetime:
    """When the sun is highest, by how far it's ahead of the mean sun at a moment."""
    return mean - _MINUTE * _seen(at)[1]


def _turned(place: Place, at: datetime.datetime, zenith: float) -> float | None:
    """By how many degrees the sky turns between the sun's highest place and a zenith. None when it doesn't
    reach that on this day."""
    latitude, declination = math.radians(place.latitude), math.radians(_seen(at)[0])
    across = math.cos(latitude) * math.cos(declination)
    if across < 1e-9:
        # At a pole it goes round at one height
        return None
    cosine = (math.cos(math.radians(zenith)) - math.sin(latitude) * math.sin(declination)) / across
    return math.degrees(math.acos(cosine)) if -1 <= cosine <= 1 else None


def _height(place: Place, lowest: datetime.datetime) -> float:
    """The sun's height over the horizon in degrees, at the moment it's lowest."""
    return abs(place.latitude + _seen(lowest)[0]) - 90


def _seen(at: datetime.datetime) -> tuple[float, float]:
    """The sun's declination in degrees, and by how many minutes it's ahead of the mean sun."""
    centuries = (at - _J2000).total_seconds() / 86400 / 36525
    mean_longitude = (280.46646 + centuries * (36000.76983 + centuries * 0.0003032)) % 360
    anomaly = math.radians(357.52911 + centuries * (35999.05029 - 0.0001537 * centuries))
    eccentricity = 0.016708634 - centuries * (0.000042037 + 0.0000001267 * centuries)
    center = (
        math.sin(anomaly) * (1.914602 - centuries * (0.004817 + 0.000014 * centuries))
        + math.sin(2 * anomaly) * (0.019993 - 0.000101 * centuries)
        + math.sin(3 * anomaly) * 0.000289
    )
    node = math.radians(125.04 - 1934.136 * centuries)
    apparent = math.radians(mean_longitude + center - 0.00569 - 0.00478 * math.sin(node))
    tilt = 23 + (26 + (21.448 - centuries * (46.815 + centuries * (0.00059 - centuries * 0.001813))) / 60) / 60
    oblique = math.radians(tilt + 0.00256 * math.cos(node))
    declination = math.degrees(math.asin(math.sin(oblique) * math.sin(apparent)))
    y, twice = math.tan(oblique / 2) ** 2, 2 * math.radians(mean_longitude)
    ahead = (
        y * math.sin(twice)
        - 2 * eccentricity * math.sin(anomaly)
        + 4 * eccentricity * y * math.sin(anomaly) * math.cos(twice)
        - 0.5 * y * y * math.sin(2 * twice)
        - 1.25 * eccentricity * eccentricity * math.sin(2 * anomaly)
    )
    return declination, 4 * math.degrees(ahead)
