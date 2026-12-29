"""Mycodo's own settings, which aren't a device's: where it is."""

import math

from mycodo.db import Database, Setting
from mycodo.services.devices import ServiceError
from mycodo.sun import Place

LOCATION = "location"


class SettingsService:
    def __init__(self, database: Database) -> None:
        self.database = database

    def location(self) -> Place | None:
        """Where Mycodo is. None when nobody has said so."""
        with self.database.read() as session:
            row = session.get(Setting, LOCATION)
            kept = row.value if row is not None else None
        try:
            return Place(float(kept["latitude"]), float(kept["longitude"])) if isinstance(kept, dict) else None
        except (KeyError, TypeError, ValueError):
            return None

    def set_location(self, latitude: float | None, longitude: float | None) -> Place | None:
        """Say where Mycodo is, in degrees, or with None for both that it isn't to know. Raises ServiceError."""
        if (latitude is None) != (longitude is None):
            raise ServiceError("A location takes both: the latitude and the longitude")
        place = None
        if latitude is not None and longitude is not None:
            if not (math.isfinite(latitude) and math.isfinite(longitude)):
                raise ServiceError("The latitude and the longitude are numbers of degrees")
            try:
                place = Place(latitude, longitude)
            except ValueError as error:
                raise ServiceError(str(error)) from None
        with self.database.write() as session:
            row = session.get(Setting, LOCATION)
            if place is None:
                if row is not None:
                    session.delete(row)
            elif row is None:
                session.add(Setting(key=LOCATION, value=_plain(place)))
            else:
                row.value = _plain(place)
        return place


def _plain(place: Place) -> dict[str, float]:
    return {"latitude": place.latitude, "longitude": place.longitude}
