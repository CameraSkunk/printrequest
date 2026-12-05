"""flag requests an admin has changed, and label those changes in the history

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-06 12:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0011'
down_revision = '0010'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('print_requests', schema=None) as batch_op:
        batch_op.add_column(sa.Column('admin_changed_at', sa.DateTime(), nullable=True))
    with op.batch_alter_table('status_events', schema=None) as batch_op:
        batch_op.add_column(sa.Column('kind', sa.String(length=20), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('status_events', schema=None) as batch_op:
        batch_op.drop_column('kind')
    with op.batch_alter_table('print_requests', schema=None) as batch_op:
        batch_op.drop_column('admin_changed_at')
