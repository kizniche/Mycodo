"""Mycodo 9.0: the first tables.

Until Mycodo 9.0.0 is released this is the only migration, and it changes together with
mycodo/db/models.py (tests/db/test_migration.py checks that they match). After the release
it's never changed again: every change to the tables is a new migration.
"""

from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

ID = sa.String(36)


def upgrade() -> None:
    op.create_table(
        "device",
        sa.Column("id", ID, nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("module", sa.String(), nullable=False),
        sa.Column("module_options_version", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("parent_id", ID, nullable=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("period", sa.Double(), nullable=True),
        sa.Column("start_offset", sa.Double(), nullable=True),
        sa.Column("log_level", sa.String(), nullable=False),
        sa.Column("options", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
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
        sa.ForeignKeyConstraint(
            ["parent_id"], ["device.id"], name=op.f("fk_device_parent_id_device"), ondelete="CASCADE"
        ),
    )
    op.create_index(op.f("ix_device_kind_position"), "device", ["kind", "position"])
    op.create_index(op.f("ix_device_module"), "device", ["module"])
    op.create_index(op.f("ix_device_parent_id_position"), "device", ["parent_id", "position"])

    op.create_table(
        "channel",
        sa.Column("id", ID, nullable=False),
        sa.Column("device_id", ID, nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("options", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_channel")),
        sa.UniqueConstraint("device_id", "number", name=op.f("uq_channel_device_id_number")),
        # What measurement's foreign key points at
        sa.UniqueConstraint("id", "device_id", name=op.f("uq_channel_id_device_id")),
        sa.ForeignKeyConstraint(
            ["device_id"], ["device.id"], name=op.f("fk_channel_device_id_device"), ondelete="CASCADE"
        ),
    )

    op.create_table(
        "device_state",
        sa.Column("device_id", ID, nullable=False),
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("value", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("device_id", "key", name=op.f("pk_device_state")),
        sa.ForeignKeyConstraint(
            ["device_id"], ["device.id"], name=op.f("fk_device_state_device_id_device"), ondelete="CASCADE"
        ),
    )

    op.create_table(
        "measurement",
        sa.Column("id", ID, nullable=False),
        sa.Column("device_id", ID, nullable=False),
        sa.Column("channel_id", ID, nullable=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("source_unit", sa.String(), nullable=False),
        sa.Column("display_unit", sa.String(), nullable=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("transform", sa.JSON(), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_measurement")),
        # The channel and the device together: a measurement's channel is one of its own device's
        sa.ForeignKeyConstraint(
            ["channel_id", "device_id"],
            ["channel.id", "channel.device_id"],
            name=op.f("fk_measurement_channel_id_channel"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["device_id"], ["device.id"], name=op.f("fk_measurement_device_id_device"), ondelete="CASCADE"
        ),
    )
    op.create_index(op.f("ix_measurement_channel_id"), "measurement", ["channel_id"])
    op.create_index(op.f("ix_measurement_device_id_position"), "measurement", ["device_id", "position"])

    # No delete rule, and checked when the transaction is saved: see Reference in mycodo/db/models.py
    target: dict[str, Any] = {"ondelete": "NO ACTION", "deferrable": True, "initially": "DEFERRED"}
    op.create_table(
        "reference",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("from_device_id", ID, nullable=False),
        sa.Column("option", sa.String(), nullable=False),
        sa.Column("to_device_id", ID, nullable=True),
        sa.Column("to_channel_id", ID, nullable=True),
        sa.Column("to_measurement_id", ID, nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_reference")),
        sa.CheckConstraint(
            "(to_device_id IS NOT NULL) + (to_channel_id IS NOT NULL) + (to_measurement_id IS NOT NULL) = 1",
            name=op.f("ck_reference_one_target"),
        ),
        sa.UniqueConstraint("from_device_id", "option", name=op.f("uq_reference_from_device_id_option")),
        sa.ForeignKeyConstraint(
            ["from_device_id"], ["device.id"], name=op.f("fk_reference_from_device_id_device"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["to_device_id"], ["device.id"], name=op.f("fk_reference_to_device_id_device"), **target
        ),
        sa.ForeignKeyConstraint(
            ["to_channel_id"], ["channel.id"], name=op.f("fk_reference_to_channel_id_channel"), **target
        ),
        sa.ForeignKeyConstraint(
            ["to_measurement_id"],
            ["measurement.id"],
            name=op.f("fk_reference_to_measurement_id_measurement"),
            **target,
        ),
    )
    op.create_index(op.f("ix_reference_to_channel_id"), "reference", ["to_channel_id"])
    op.create_index(op.f("ix_reference_to_device_id"), "reference", ["to_device_id"])
    op.create_index(op.f("ix_reference_to_measurement_id"), "reference", ["to_measurement_id"])


def downgrade() -> None:
    raise NotImplementedError("Mycodo rolls back by restoring the database copy taken before the upgrade")
