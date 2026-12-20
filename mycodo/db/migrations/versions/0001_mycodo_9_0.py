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
        "device_group",
        sa.Column("id", ID, nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_device_group")),
        sa.CheckConstraint("kind IN ('input', 'output', 'function')", name=op.f("ck_device_group_kind")),
    )
    op.create_index(op.f("ix_device_group_kind_position"), "device_group", ["kind", "position"])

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
        sa.ForeignKeyConstraint(
            ["group_id"], ["device_group.id"], name=op.f("fk_device_group_id_device_group"), ondelete="SET NULL"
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

    plain_key = "key != '' AND key NOT GLOB '*[^a-z0-9_]*'"
    op.create_table(
        "measurement_kind",
        sa.Column("id", ID, nullable=False),
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("dimension", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_measurement_kind")),
        sa.CheckConstraint(plain_key, name=op.f("ck_measurement_kind_key_plain")),
        sa.UniqueConstraint("key", name=op.f("uq_measurement_kind_key")),
    )

    op.create_table(
        "unit",
        sa.Column("id", ID, nullable=False),
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("symbol", sa.String(), nullable=False),
        sa.Column("dimension", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_unit")),
        sa.CheckConstraint(plain_key, name=op.f("ck_unit_key_plain")),
        sa.UniqueConstraint("key", name=op.f("uq_unit_key")),
    )

    op.create_table(
        "conversion",
        sa.Column("id", ID, nullable=False),
        sa.Column("from_unit", sa.String(), nullable=False),
        sa.Column("to_unit", sa.String(), nullable=False),
        sa.Column("expression", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_conversion")),
        sa.CheckConstraint("from_unit != to_unit", name=op.f("ck_conversion_between_two_units")),
        sa.UniqueConstraint("from_unit", "to_unit", name=op.f("uq_conversion_from_unit_to_unit")),
    )

    op.create_table(
        "dashboard",
        sa.Column("id", ID, nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("locked", sa.Boolean(), nullable=False),
        sa.Column("options", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dashboard")),
    )

    op.create_table(
        "widget",
        sa.Column("id", ID, nullable=False),
        sa.Column("dashboard_id", ID, nullable=False),
        sa.Column("module", sa.String(), nullable=False),
        sa.Column("module_options_version", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("x", sa.Integer(), nullable=False),
        sa.Column("y", sa.Integer(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("options", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_widget")),
        sa.CheckConstraint("x >= 0 AND y >= 0", name=op.f("ck_widget_position_not_negative")),
        sa.CheckConstraint("width > 0 AND height > 0", name=op.f("ck_widget_size_above_zero")),
        sa.ForeignKeyConstraint(
            ["dashboard_id"], ["dashboard.id"], name=op.f("fk_widget_dashboard_id_dashboard"), ondelete="CASCADE"
        ),
    )
    op.create_index(op.f("ix_widget_dashboard_id"), "widget", ["dashboard_id"])

    op.create_table(
        "method",
        sa.Column("id", ID, nullable=False),
        sa.Column("type", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("options", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_method")),
        sa.CheckConstraint(
            "type IN ('date', 'duration', 'daily', 'daily_sine', 'daily_bezier', 'cascade')",
            name=op.f("ck_method_type"),
        ),
    )

    op.create_table(
        "method_step",
        sa.Column("id", ID, nullable=False),
        sa.Column("method_id", ID, nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("options", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_method_step")),
        sa.ForeignKeyConstraint(
            ["method_id"], ["method.id"], name=op.f("fk_method_step_method_id_method"), ondelete="CASCADE"
        ),
    )
    op.create_index(op.f("ix_method_step_method_id_position"), "method_step", ["method_id", "position"])

    # The targets have no delete rule and are checked when the transaction is saved:
    # see Reference in mycodo/db/models.py
    target: dict[str, Any] = {"ondelete": "NO ACTION", "deferrable": True, "initially": "DEFERRED"}
    op.create_table(
        "reference",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("from_device_id", ID, nullable=True),
        sa.Column("from_widget_id", ID, nullable=True),
        sa.Column("from_method_id", ID, nullable=True),
        sa.Column("option", sa.String(), nullable=False),
        sa.Column("to_device_id", ID, nullable=True),
        sa.Column("to_channel_id", ID, nullable=True),
        sa.Column("to_measurement_id", ID, nullable=True),
        sa.Column("to_method_id", ID, nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_reference")),
        sa.CheckConstraint(
            "(from_device_id IS NOT NULL) + (from_widget_id IS NOT NULL) + (from_method_id IS NOT NULL) = 1",
            name=op.f("ck_reference_one_owner"),
        ),
        sa.CheckConstraint(
            "(to_device_id IS NOT NULL) + (to_channel_id IS NOT NULL) + (to_measurement_id IS NOT NULL)"
            " + (to_method_id IS NOT NULL) = 1",
            name=op.f("ck_reference_one_target"),
        ),
        sa.UniqueConstraint("from_device_id", "option", name=op.f("uq_reference_from_device_id_option")),
        sa.UniqueConstraint("from_widget_id", "option", name=op.f("uq_reference_from_widget_id_option")),
        sa.UniqueConstraint("from_method_id", "option", name=op.f("uq_reference_from_method_id_option")),
        sa.ForeignKeyConstraint(
            ["from_device_id"], ["device.id"], name=op.f("fk_reference_from_device_id_device"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["from_widget_id"], ["widget.id"], name=op.f("fk_reference_from_widget_id_widget"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["from_method_id"], ["method.id"], name=op.f("fk_reference_from_method_id_method"), ondelete="CASCADE"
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
        sa.ForeignKeyConstraint(
            ["to_method_id"], ["method.id"], name=op.f("fk_reference_to_method_id_method"), **target
        ),
    )
    op.create_index(op.f("ix_reference_to_channel_id"), "reference", ["to_channel_id"])
    op.create_index(op.f("ix_reference_to_device_id"), "reference", ["to_device_id"])
    op.create_index(op.f("ix_reference_to_measurement_id"), "reference", ["to_measurement_id"])
    op.create_index(op.f("ix_reference_to_method_id"), "reference", ["to_method_id"])

    op.create_table(
        "note",
        sa.Column("id", ID, nullable=False),
        sa.Column("time", sa.DateTime(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("text", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_note")),
    )
    op.create_index(op.f("ix_note_time"), "note", ["time"])

    op.create_table(
        "note_file",
        sa.Column("id", ID, nullable=False),
        sa.Column("note_id", ID, nullable=False),
        sa.Column("file_name", sa.String(), nullable=False),
        sa.Column("stored_name", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_note_file")),
        sa.ForeignKeyConstraint(["note_id"], ["note.id"], name=op.f("fk_note_file_note_id_note"), ondelete="CASCADE"),
        sa.UniqueConstraint("stored_name", name=op.f("uq_note_file_stored_name")),
    )
    op.create_index(op.f("ix_note_file_note_id"), "note_file", ["note_id"])

    op.create_table(
        "tag",
        sa.Column("id", ID, nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tag")),
        sa.UniqueConstraint("name", name=op.f("uq_tag_name")),
    )

    op.create_table(
        "note_tag",
        sa.Column("note_id", ID, nullable=False),
        sa.Column("tag_id", ID, nullable=False),
        sa.PrimaryKeyConstraint("note_id", "tag_id", name=op.f("pk_note_tag")),
        sa.ForeignKeyConstraint(["note_id"], ["note.id"], name=op.f("fk_note_tag_note_id_note"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["tag_id"], ["tag.id"], name=op.f("fk_note_tag_tag_id_tag"), ondelete="CASCADE"),
    )
    op.create_index(op.f("ix_note_tag_tag_id"), "note_tag", ["tag_id"])

    op.create_table(
        "role",
        sa.Column("id", ID, nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("key", sa.String(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_role")),
        sa.UniqueConstraint("name", name=op.f("uq_role_name")),
        sa.UniqueConstraint("key", name=op.f("uq_role_key")),
    )

    op.create_table(
        "role_permission",
        sa.Column("role_id", ID, nullable=False),
        sa.Column("permission", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("role_id", "permission", name=op.f("pk_role_permission")),
        sa.ForeignKeyConstraint(
            ["role_id"], ["role.id"], name=op.f("fk_role_permission_role_id_role"), ondelete="CASCADE"
        ),
    )

    op.create_table(
        "user",
        sa.Column("id", ID, nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("email", sa.String(), nullable=True),
        sa.Column("password_hash", sa.String(), nullable=False),
        sa.Column("role_id", ID, nullable=False),
        sa.Column("language", sa.String(), nullable=True),
        sa.Column("theme", sa.String(), nullable=True),
        sa.Column("density", sa.String(), nullable=True),
        sa.Column("landing_page", sa.String(), nullable=True),
        sa.Column("unit_preferences", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user")),
        sa.CheckConstraint("name = lower(name)", name=op.f("ck_user_name_lowercase")),
        sa.CheckConstraint("email = lower(email)", name=op.f("ck_user_email_lowercase")),
        sa.UniqueConstraint("name", name=op.f("uq_user_name")),
        sa.UniqueConstraint("email", name=op.f("uq_user_email")),
        sa.ForeignKeyConstraint(["role_id"], ["role.id"], name=op.f("fk_user_role_id_role"), ondelete="RESTRICT"),
    )
    op.create_index(op.f("ix_user_role_id"), "user", ["role_id"])

    op.create_table(
        "login",
        sa.Column("id", ID, nullable=False),
        sa.Column("user_id", ID, nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("csrf_token", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("user_agent", sa.String(), nullable=True),
        sa.Column("address", sa.String(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_login")),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], name=op.f("fk_login_user_id_user"), ondelete="CASCADE"),
        sa.UniqueConstraint("token_hash", name=op.f("uq_login_token_hash")),
    )
    op.create_index(op.f("ix_login_user_id"), "login", ["user_id"])

    op.create_table(
        "known_browser",
        sa.Column("user_id", ID, nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("last_login_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "token_hash", name=op.f("pk_known_browser")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["user.id"], name=op.f("fk_known_browser_user_id_user"), ondelete="CASCADE"
        ),
    )

    op.create_table(
        "api_key",
        sa.Column("id", ID, nullable=False),
        sa.Column("user_id", ID, nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("key_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_api_key")),
        sa.UniqueConstraint("user_id", "name", name=op.f("uq_api_key_user_id_name")),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], name=op.f("fk_api_key_user_id_user"), ondelete="CASCADE"),
        sa.UniqueConstraint("key_hash", name=op.f("uq_api_key_key_hash")),
    )

    op.create_table(
        "password_reset",
        sa.Column("user_id", ID, nullable=False),
        sa.Column("code_hash", sa.String(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_password_reset")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["user.id"], name=op.f("fk_password_reset_user_id_user"), ondelete="CASCADE"
        ),
    )

    op.create_table(
        "setting",
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("value", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_setting")),
    )


def downgrade() -> None:
    raise NotImplementedError("Mycodo rolls back by restoring the database copy taken before the upgrade")
