"""cost estimates: file measurements and estimate settings

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-05 15:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0008'
down_revision = '0007'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'estimate_settings',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('currency', sa.String(length=5), nullable=False),
        sa.Column('infill_percent', sa.Integer(), nullable=False),
        sa.Column('wall_mm', sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('request_files', schema=None) as batch_op:
        batch_op.add_column(sa.Column('measure_status', sa.String(length=20), nullable=True))
        batch_op.add_column(sa.Column('volume_cm3', sa.Float(), nullable=True))
        batch_op.add_column(sa.Column('area_cm2', sa.Float(), nullable=True))
        batch_op.add_column(sa.Column('sliced_grams', sa.Float(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('request_files', schema=None) as batch_op:
        batch_op.drop_column('sliced_grams')
        batch_op.drop_column('area_cm2')
        batch_op.drop_column('volume_cm3')
        batch_op.drop_column('measure_status')
    op.drop_table('estimate_settings')
