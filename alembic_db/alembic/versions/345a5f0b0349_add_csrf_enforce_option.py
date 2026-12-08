"""add option to refuse form submissions without a CSRF token

Revision ID: 345a5f0b0349
Revises: 5966b3569c89
Create Date: 2026-12-08 12:00:00.000000

"""
import sys
import os

sys.path.append(os.path.abspath(os.path.join(__file__, "../../../..")))

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '345a5f0b0349'
down_revision = '5966b3569c89'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("misc") as batch_op:
        batch_op.add_column(sa.Column('csrf_enforce', sa.Boolean))

    # On for existing installs too; it can be turned off in Settings > General
    op.execute(
        '''
        UPDATE misc
        SET csrf_enforce=1
        '''
    )


def downgrade():
    with op.batch_alter_table("misc") as batch_op:
        batch_op.drop_column('csrf_enforce')
