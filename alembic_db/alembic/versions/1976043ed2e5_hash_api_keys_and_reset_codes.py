"""store API keys and password reset codes hashed

Revision ID: 1976043ed2e5
Revises: 345a5f0b0349
Create Date: 2026-12-12 12:00:00.000000

"""
import hashlib
import sys
import os

sys.path.append(os.path.abspath(os.path.join(__file__, "../../../..")))

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '1976043ed2e5'
down_revision = '345a5f0b0349'
branch_labels = None
depends_on = None


def upgrade():
    # Replace each key and code with its SHA-256, which login and password reset
    # compare now, so existing API keys and pending reset codes keep working
    connection = op.get_bind()
    users = connection.execute(sa.text(
        "SELECT id, api_key, password_reset_code FROM users "
        "WHERE api_key IS NOT NULL OR password_reset_code IS NOT NULL")).fetchall()
    for user_id, api_key, reset_code in users:
        if api_key:
            if isinstance(api_key, str):
                api_key = api_key.encode('utf-8')
            connection.execute(
                sa.text("UPDATE users SET api_key = :api_key WHERE id = :id"),
                {'api_key': hashlib.sha256(api_key).digest(), 'id': user_id})
        if reset_code:
            connection.execute(
                sa.text("UPDATE users SET password_reset_code = :code WHERE id = :id"),
                {'code': hashlib.sha256(reset_code.encode('utf-8')).hexdigest(), 'id': user_id})


def downgrade():
    # A hash can't be turned back into a key: generate new API keys after a downgrade
    pass
