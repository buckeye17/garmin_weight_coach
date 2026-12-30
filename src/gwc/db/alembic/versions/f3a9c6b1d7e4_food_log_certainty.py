"""food log certainty

Revision ID: f3a9c6b1d7e4
Revises: a1f6c3d8e2b7
Create Date: 2026-12-21 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f3a9c6b1d7e4'
down_revision: Union[str, Sequence[str], None] = 'a1f6c3d8e2b7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('food_log', schema=None) as batch_op:
        batch_op.add_column(sa.Column('certainty', sa.String(length=16), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('food_log', schema=None) as batch_op:
        batch_op.drop_column('certainty')
