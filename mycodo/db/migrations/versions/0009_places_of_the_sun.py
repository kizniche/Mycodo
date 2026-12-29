"""Mycodo's one location moves into each time of an At Set Times Function that goes by sunrise or sunset.

Revision ID: 0009
Revises: 0008
"""

import json

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def _is_one(value: object, most: int) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and -most <= value <= most


def upgrade() -> None:
    connection = op.get_bind()
    kept = connection.execute(sa.text("SELECT value FROM setting WHERE key = 'location'")).scalar()
    place = json.loads(kept) if kept else None
    if isinstance(place, dict) and _is_one(place.get("latitude"), 90) and _is_one(place.get("longitude"), 180):
        found = connection.execute(sa.text("SELECT id, options FROM device WHERE module = 'at_time'")).all()
        for device_id, saved in found:
            options = json.loads(saved) if saved else {}
            times = options.get("times") if isinstance(options, dict) else None
            here = {"latitude": place["latitude"], "longitude": place["longitude"]}
            by_the_sun = [
                one
                for one in (times if isinstance(times, list) else [])
                if isinstance(one, dict) and one.get("at") in ("sunrise", "sunset")
            ]
            if not by_the_sun:
                continue
            for one in by_the_sun:
                one.update(here | one)
            connection.execute(
                sa.text("UPDATE device SET options = :options WHERE id = :id"),
                {"options": json.dumps(options), "id": device_id},
            )
    connection.execute(sa.text("DELETE FROM setting WHERE key = 'location'"))
