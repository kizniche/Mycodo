"""An Output channel's startup state becomes its default state.

It's used when Mycodo starts, as before, and now also whenever no Function controls the channel. A
longest time on says what comes after it: for those there are, it stays off until someone says so.
"""

import json
from collections.abc import Mapping

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    for row in connection.execute(sa.text("SELECT id, options FROM channel")).all():
        options = json.loads(row.options)
        settings = options.get("mycodo") if isinstance(options, Mapping) else None
        if not isinstance(settings, dict) or not settings:
            continue
        if "startup" in settings:
            settings["default"] = settings.pop("startup")
        if settings.get("max_on"):
            settings.setdefault("after_max_on", "stay_off")
        connection.execute(
            sa.text("UPDATE channel SET options = :options WHERE id = :id"),
            {"options": json.dumps(options), "id": row.id},
        )
