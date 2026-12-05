"""filament inventory and filament links on requests

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-05 12:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0007'
down_revision = '0006'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'filaments',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('brand', sa.String(length=100), nullable=False),
        sa.Column('material', sa.String(length=30), nullable=False),
        sa.Column('color', sa.String(length=50), nullable=True),
        sa.Column('spools', sa.Integer(), nullable=True),
        sa.Column('cost_per_kg_cents', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('filaments', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_filaments_material'), ['material'], unique=False)
    with op.batch_alter_table('print_requests', schema=None) as batch_op:
        batch_op.add_column(sa.Column('filament_url', sa.String(length=2000), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('print_requests', schema=None) as batch_op:
        batch_op.drop_column('filament_url')
    with op.batch_alter_table('filaments', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_filaments_material'))
    op.drop_table('filaments')
