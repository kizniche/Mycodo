"""A widget has a place and a height of its own on a phone, or isn't shown there.

Revision ID: 0012
Revises: 0011
"""

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

ID = sa.String(length=36)
BEFORE = "id, dashboard_id, module, module_options_version, name, x, y, width, height, options"


def upgrade() -> None:
    # Made anew, as a new database makes it (see 0006)
    op.execute(f"CREATE TABLE widget_before AS SELECT {BEFORE} FROM widget")
    op.drop_index(op.f("ix_widget_dashboard_id"), table_name="widget")
    op.drop_table("widget")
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
        sa.Column("phone", sa.JSON(none_as_null=True), nullable=True),
        sa.CheckConstraint("x >= 0 AND y >= 0", name=op.f("ck_widget_position_not_negative")),
        sa.CheckConstraint("width > 0 AND height > 0", name=op.f("ck_widget_size_above_zero")),
        sa.ForeignKeyConstraint(
            ["dashboard_id"], ["dashboard.id"], name=op.f("fk_widget_dashboard_id_dashboard"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_widget")),
    )
    op.create_index(op.f("ix_widget_dashboard_id"), "widget", ["dashboard_id"], unique=False)
    op.execute(f"INSERT INTO widget ({BEFORE}) SELECT {BEFORE} FROM widget_before")
    op.drop_table("widget_before")
