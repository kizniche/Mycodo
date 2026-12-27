"""Inputs, Outputs and Functions share one arrangement: a group holds devices of every kind.

Groups of the same name on two lists become one. The groups' order is that of the Inputs' list, then those
only Outputs have, then those only Functions have. Within a group, the order of each kind stays as it was.
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

KINDS = ("input", "output", "function")


def upgrade() -> None:
    connection = op.get_bind()
    rows = sorted(
        connection.execute(sa.text("SELECT id, kind, name, position, created_at FROM device_group")).all(),
        key=lambda row: (KINDS.index(row.kind), row.position, str(row.created_at), row.id),
    )
    # Each that stays, with the kinds it has taken in: two of one list that are called the same stay two
    kept: list[tuple[str, str, set[str]]] = []
    for row in rows:
        into = next((one for one in kept if one[1] == row.name and row.kind not in one[2]), None)
        if into is None:
            kept.append((row.id, row.name, {row.kind}))
            continue
        into[2].add(row.kind)
        # A device's place counts among those of its kind in its group, so nothing is put in order anew.
        # Not a change to the device: the daemon would take it up again for one.
        connection.execute(
            sa.text("UPDATE device SET group_id = :into WHERE group_id = :was"), {"into": into[0], "was": row.id}
        )
        connection.execute(sa.text("DELETE FROM device_group WHERE id = :id"), {"id": row.id})
    for position, one in enumerate(kept):
        connection.execute(
            sa.text("UPDATE device_group SET position = :position WHERE id = :id"),
            {"position": position, "id": one[0]},
        )
    # SQLite can't take away a column that a check names, so the table is made anew without it. Made as a
    # new database makes it, and not renamed into place: SQLite would write its name another way then.
    # A device keeps the group it names: nothing is deleted with the old table, since the links between
    # tables aren't enforced while the migrations run.
    op.execute("CREATE TABLE device_group_before AS SELECT id, name, position, created_at FROM device_group")
    op.drop_index(op.f("ix_device_group_kind_position"), table_name="device_group")
    op.drop_table("device_group")
    op.create_table(
        "device_group",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_device_group")),
    )
    op.execute(
        "INSERT INTO device_group (id, name, position, created_at) "
        "SELECT id, name, position, created_at FROM device_group_before"
    )
    op.drop_table("device_group_before")
    op.create_index(op.f("ix_device_group_position"), "device_group", ["position"])
