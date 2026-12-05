"""messages between users and the printer, and admins' message email settings

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-05 18:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0009'
down_revision = '0008'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'conversations',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('request_id', sa.Integer(), nullable=True),
        sa.Column('subject', sa.String(length=200), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('last_message_at', sa.DateTime(), nullable=False),
        sa.Column('last_from_user_at', sa.DateTime(), nullable=True),
        sa.Column('last_from_admin_at', sa.DateTime(), nullable=True),
        sa.Column('user_read_at', sa.DateTime(), nullable=True),
        sa.Column('admin_read_at', sa.DateTime(), nullable=True),
        sa.Column('user_deleted_at', sa.DateTime(), nullable=True),
        sa.Column('admin_deleted_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['request_id'], ['print_requests.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('conversations', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_conversations_user_id'), ['user_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_conversations_request_id'), ['request_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_conversations_last_message_at'), ['last_message_at'], unique=False)
    op.create_table(
        'messages',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('conversation_id', sa.Integer(), nullable=False),
        sa.Column('sender_id', sa.Integer(), nullable=True),
        sa.Column('from_admin', sa.Boolean(), nullable=False),
        sa.Column('body', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['conversation_id'], ['conversations.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['sender_id'], ['users.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('messages', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_messages_conversation_id'), ['conversation_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_messages_created_at'), ['created_at'], unique=False)
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.add_column(sa.Column('message_email', sa.String(length=10), server_default='instant', nullable=False))
        batch_op.add_column(sa.Column('digest_time', sa.String(length=5), server_default='08:00', nullable=False))
        batch_op.add_column(sa.Column('digest_tz', sa.String(length=64), server_default='UTC', nullable=False))
        batch_op.add_column(sa.Column('digest_last_at', sa.DateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.drop_column('digest_last_at')
        batch_op.drop_column('digest_tz')
        batch_op.drop_column('digest_time')
        batch_op.drop_column('message_email')
    op.drop_table('messages')
    op.drop_table('conversations')
