"""optional Venmo box on request pages (off by default)

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-06 16:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0013'
down_revision = '0012'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('feature_settings', schema=None) as batch_op:
        batch_op.add_column(sa.Column('venmo', sa.Boolean(), server_default=sa.text('0'), nullable=False))
        batch_op.add_column(sa.Column('venmo_username', sa.String(length=30), nullable=True))
        batch_op.add_column(sa.Column('venmo_message', sa.String(length=300), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('feature_settings', schema=None) as batch_op:
        batch_op.drop_column('venmo_message')
        batch_op.drop_column('venmo_username')
        batch_op.drop_column('venmo')
