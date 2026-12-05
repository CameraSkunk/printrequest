"""feature switches: cost estimates, filament choice and messages

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-06 10:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0010'
down_revision = '0009'
branch_labels = None
depends_on = None


def upgrade() -> None:
    table = op.create_table(
        'feature_settings',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('estimates', sa.String(length=10), server_default='everyone', nullable=False),
        sa.Column('filament_choice', sa.Boolean(), server_default=sa.text('1'), nullable=False),
        sa.Column('messages', sa.Boolean(), server_default=sa.text('1'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    # Everything starts on, so existing installs behave exactly as before.
    op.bulk_insert(table, [{'id': 1, 'estimates': 'everyone', 'filament_choice': True, 'messages': True}])


def downgrade() -> None:
    op.drop_table('feature_settings')
