"""The files of Blueprints that setups were made with, to compare a newer one with.

Revision ID: 0014
Revises: 0013
"""

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

ID = sa.String(length=36)


def upgrade() -> None:
    op.create_table(
        "setup_file",
        sa.Column("id", ID, nullable=False),
        sa.Column("setup_id", ID, nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("file", sa.JSON(), nullable=False),
        sa.Column("pieces", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(
            ["setup_id"], ["setup.id"], name=op.f("fk_setup_file_setup_id_setup"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_setup_file")),
    )
    op.create_index(op.f("ix_setup_file_setup_id"), "setup_file", ["setup_id"], unique=False)
