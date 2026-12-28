"""A method is a schedule or a program.

The six types the table allowed were Mycodo 8's, and nothing in Mycodo 9 could make a method of one
yet. Should a row be there all the same, it goes, with its steps and what points at it or from it:
there's no telling what its options were meant as.
"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

ID = sa.String(length=36)


def upgrade() -> None:
    op.execute("DELETE FROM reference WHERE from_method_id IS NOT NULL OR to_method_id IS NOT NULL")
    op.execute("DELETE FROM method_step")
    # Made anew, as a new database makes it: SQLite can't change a table's check
    op.drop_table("method")
    op.create_table(
        "method",
        sa.Column("id", ID, nullable=False),
        sa.Column("type", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("options", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_method")),
        sa.CheckConstraint("type IN ('schedule', 'program')", name=op.f("ck_method_type")),
    )
