"""A dashboard isn't locked: it's only changed once Edit is pressed.

Revision ID: 0011
Revises: 0010
"""

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Made anew, as a new database makes it (see 0006). There was no page that made one until now.
    op.execute("CREATE TABLE dashboard_before AS SELECT id, name, position, options FROM dashboard")
    op.drop_table("dashboard")
    op.create_table(
        "dashboard",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("options", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dashboard")),
    )
    op.execute("INSERT INTO dashboard SELECT id, name, position, options FROM dashboard_before")
    op.drop_table("dashboard_before")
