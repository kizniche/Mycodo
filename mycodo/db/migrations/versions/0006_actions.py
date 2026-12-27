"""How Actions are run: which of its parent's lists an Action is in, whether the next one waits for it,
and what a Function or an Input does when its Actions are asked for while they still run.
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

ID = sa.String(length=36)
BEFORE = (
    "id, kind, module, module_options_version, name, enabled, parent_id, group_id, position, period, "
    "start_offset, log_level, options, created_at, updated_at"
)


def upgrade() -> None:
    # Made anew, as a new database makes it, so the two are the same to the letter: a column added to the
    # table that's there is written another way by SQLite. What points at a device keeps pointing at it:
    # the links between tables aren't enforced while the migrations run.
    op.execute(f"CREATE TABLE device_before AS SELECT {BEFORE} FROM device")
    op.drop_index(op.f("ix_device_kind_position"), table_name="device")
    op.drop_index(op.f("ix_device_module"), table_name="device")
    op.drop_index(op.f("ix_device_parent_id_position"), table_name="device")
    op.drop_table("device")
    op.create_table(
        "device",
        sa.Column("id", ID, nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("module", sa.String(), nullable=False),
        sa.Column("module_options_version", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("parent_id", ID, nullable=True),
        sa.Column("group_id", ID, nullable=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("period", sa.Double(), nullable=True),
        sa.Column("start_offset", sa.Double(), nullable=True),
        sa.Column("log_level", sa.String(), nullable=False),
        sa.Column("options", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("action_list", sa.String(), nullable=False),
        sa.Column("action_no_wait", sa.Boolean(), nullable=False),
        sa.Column("actions_again", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_device")),
        sa.CheckConstraint("kind IN ('input', 'output', 'function', 'action')", name=op.f("ck_device_kind")),
        sa.CheckConstraint("log_level IN ('info', 'debug')", name=op.f("ck_device_log_level")),
        sa.CheckConstraint(
            "(kind = 'action') = (parent_id IS NOT NULL)", name=op.f("ck_device_only_actions_have_a_parent")
        ),
        sa.CheckConstraint("period IS NULL OR period > 0", name=op.f("ck_device_period_above_zero")),
        sa.CheckConstraint(
            "start_offset IS NULL OR start_offset >= 0", name=op.f("ck_device_start_offset_not_negative")
        ),
        sa.CheckConstraint("actions_again IN ('skip', 'start_over')", name=op.f("ck_device_actions_again")),
        sa.ForeignKeyConstraint(
            ["parent_id"], ["device.id"], name=op.f("fk_device_parent_id_device"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["group_id"], ["device_group.id"], name=op.f("fk_device_group_id_device_group"), ondelete="SET NULL"
        ),
    )
    op.execute(
        f"INSERT INTO device ({BEFORE}, action_list, action_no_wait, actions_again) "
        f"SELECT {BEFORE}, '', 0, 'skip' FROM device_before"
    )
    op.drop_table("device_before")
    op.create_index(op.f("ix_device_kind_position"), "device", ["kind", "position"])
    op.create_index(op.f("ix_device_module"), "device", ["module"])
    op.create_index(op.f("ix_device_parent_id_position"), "device", ["parent_id", "position"])
