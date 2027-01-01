"""A method can belong to a setup, as a device and a dashboard can.

Revision ID: 0016
Revises: 0015
"""

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None

ID = sa.String(length=36)
KEPT = "id, setup_id, position, part, name, device_id, dashboard_id, added"


def upgrade() -> None:
    # SQLite can't change what a table checks: it's made again
    op.rename_table("setup_piece", "setup_piece_before")
    op.create_table(
        "setup_piece",
        sa.Column("id", ID, nullable=False),
        sa.Column("setup_id", ID, nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("part", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("device_id", ID, nullable=True),
        sa.Column("dashboard_id", ID, nullable=True),
        sa.Column("method_id", ID, nullable=True),
        sa.Column("added", sa.Boolean(), nullable=False),
        sa.CheckConstraint(
            "(device_id IS NOT NULL) + (dashboard_id IS NOT NULL) + (method_id IS NOT NULL) = 1",
            name=op.f("ck_setup_piece_one_thing"),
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
        sa.ForeignKeyConstraint(
            ["method_id"], ["method.id"], name=op.f("fk_setup_piece_method_id_method"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_setup_piece")),
    )
    op.execute(f"INSERT INTO setup_piece ({KEPT}) SELECT {KEPT} FROM setup_piece_before")
    # Its indexes go with it, whose names the new ones have
    op.drop_table("setup_piece_before")
    for column in ("setup_id", "device_id", "dashboard_id", "method_id"):
        op.create_index(op.f(f"ix_setup_piece_{column}"), "setup_piece", [column], unique=False)
