"""On/Off Control is called Bang-Bang Control, as it was in Mycodo 8.

Revision ID: 0010
Revises: 0009
"""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(sa.text("UPDATE device SET module = 'bang_bang' WHERE module = 'on_off_control'"))
