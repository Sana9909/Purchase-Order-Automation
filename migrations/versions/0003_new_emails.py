"""emails that a person starts

An outgoing message no longer has to belong to a received email.
"""
from alembic import op
revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column('replies', 'email_id', nullable=True)


def downgrade():
    op.execute("DELETE FROM replies WHERE email_id IS NULL")
    op.alter_column('replies', 'email_id', nullable=False)
