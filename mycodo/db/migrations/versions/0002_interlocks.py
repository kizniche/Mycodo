"""Channels that are never on together get a table of their own.

They were in the options of the channel they were set on, by the other channel's ID: the other
could be deleted without a word, and its ID stayed behind. Each pair is a row now, whichever of
the two it was set on. Where both named the other, the longer of the two waits is kept, which is
the one that was used.
"""

import json
from collections.abc import Mapping

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

ID = sa.String(36)


def upgrade() -> None:
    op.create_table(
        "interlock",
        sa.Column("channel_id", ID, nullable=False),
        sa.Column("other_id", ID, nullable=False),
        sa.Column("wait", sa.Double(), nullable=False),
        sa.PrimaryKeyConstraint("channel_id", "other_id", name=op.f("pk_interlock")),
        sa.CheckConstraint("channel_id < other_id", name=op.f("ck_interlock_each_pair_once")),
        sa.CheckConstraint("wait >= 0", name=op.f("ck_interlock_wait_not_negative")),
        sa.ForeignKeyConstraint(
            ["channel_id"], ["channel.id"], name=op.f("fk_interlock_channel_id_channel"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["other_id"], ["channel.id"], name=op.f("fk_interlock_other_id_channel"), ondelete="CASCADE"
        ),
    )
    op.create_index(op.f("ix_interlock_other_id"), "interlock", ["other_id"])

    connection = op.get_bind()
    rows = connection.execute(sa.text("SELECT id, options FROM channel")).all()
    known = {row.id for row in rows}
    pairs: dict[tuple[str, str], float] = {}
    for row in rows:
        options = json.loads(row.options)
        settings = options.get("mycodo") if isinstance(options, Mapping) else None
        if not isinstance(settings, dict) or not ({"interlock", "interlock_wait"} & set(settings)):
            continue
        others, wait = settings.pop("interlock", None) or (), float(settings.pop("interlock_wait", None) or 0.0)
        for other in others:
            # One that was deleted since left its ID here
            if other in known and other != row.id:
                pair = (min(row.id, other), max(row.id, other))
                pairs[pair] = max(wait, pairs.get(pair, 0.0))
        connection.execute(
            sa.text("UPDATE channel SET options = :options WHERE id = :id"),
            {"options": json.dumps(options), "id": row.id},
        )
    for (channel_id, other_id), wait in pairs.items():
        connection.execute(
            sa.text("INSERT INTO interlock (channel_id, other_id, wait) VALUES (:channel_id, :other_id, :wait)"),
            {"channel_id": channel_id, "other_id": other_id, "wait": wait},
        )
