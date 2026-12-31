"""What was set up with a Blueprint, and what belongs to it.

Revision ID: 0013
Revises: 0012
"""

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

ID = sa.String(length=36)


def upgrade() -> None:
    op.create_table(
        "setup",
        sa.Column("id", ID, nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("blueprint", sa.String(), nullable=False),
        sa.Column("blueprint_version", sa.String(), nullable=False),
        sa.Column("group_id", ID, nullable=True),
        sa.Column("answers", sa.JSON(), nullable=False),
        sa.Column("draft", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("added_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["group_id"], ["device_group.id"], name=op.f("fk_setup_group_id_device_group"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_setup")),
    )
    op.create_table(
        "setup_piece",
        sa.Column("id", ID, nullable=False),
        sa.Column("setup_id", ID, nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("part", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("device_id", ID, nullable=True),
        sa.Column("dashboard_id", ID, nullable=True),
        sa.Column("added", sa.Boolean(), nullable=False),
        sa.CheckConstraint(
            "(device_id IS NOT NULL) + (dashboard_id IS NOT NULL) = 1", name=op.f("ck_setup_piece_one_thing")
        ),
        sa.ForeignKeyConstraint(
            ["setup_id"], ["setup.id"], name=op.f("fk_setup_piece_setup_id_setup"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["device_id"], ["device.id"], name=op.f("fk_setup_piece_device_id_device"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["dashboard_id"], ["dashboard.id"], name=op.f("fk_setup_piece_dashboard_id_dashboard"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_setup_piece")),
    )
    for column in ("setup_id", "device_id", "dashboard_id"):
        op.create_index(op.f(f"ix_setup_piece_{column}"), "setup_piece", [column], unique=False)
