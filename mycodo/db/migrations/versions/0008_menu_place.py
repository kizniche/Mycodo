"""Each user chooses where the menu is: at the side, as it was for everyone, or along the top."""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

ID = sa.String(length=36)
BEFORE = "id, name, email, password_hash, role_id, language, theme, density, landing_page, unit_preferences, created_at"


def upgrade() -> None:
    # Made anew, as a new database makes it (see 0006). A user's logins and API keys keep pointing at
    # the user: the links between tables aren't enforced while the migrations run.
    op.execute(f"CREATE TABLE user_before AS SELECT {BEFORE} FROM user")
    op.drop_index(op.f("ix_user_role_id"), table_name="user")
    op.drop_table("user")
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
        sa.Column("menu_place", sa.String(), nullable=True),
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
    op.execute(f"INSERT INTO user ({BEFORE}) SELECT {BEFORE} FROM user_before")
    op.drop_table("user_before")
    op.create_index(op.f("ix_user_role_id"), "user", ["role_id"])
