"""The libraries of users' modules: which exact versions each environment has, and which one a module
runs with.
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "environment",
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("shared", sa.Boolean(), nullable=False),
        sa.Column("pins", sa.JSON(), nullable=False),
        sa.Column("python", sa.String(), nullable=False),
        sa.Column("before", sa.JSON(), nullable=True),
        sa.PrimaryKeyConstraint("name", name=op.f("pk_environment")),
    )
    op.create_table(
        "module_libraries",
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("module_id", sa.String(), nullable=False),
        sa.Column("needs", sa.JSON(), nullable=False),
        sa.Column("choice", sa.String(), nullable=True),
        sa.Column("environment", sa.String(), nullable=True),
        sa.Column("conflict", sa.Boolean(), nullable=False),
        sa.Column("own_because", sa.String(), nullable=False),
        sa.Column("problem", sa.String(), nullable=False),
        sa.Column("system", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("kind", "module_id", name=op.f("pk_module_libraries")),
        sa.ForeignKeyConstraint(
            ["environment"],
            ["environment.name"],
            name=op.f("fk_module_libraries_environment_environment"),
            ondelete="SET NULL",
        ),
    )
