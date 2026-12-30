"""open meal one-offs

Revision ID: c4a7d9e2b6f1
Revises: b8d1e5f7a3c2
Create Date: 2026-12-30 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c4a7d9e2b6f1'
down_revision: Union[str, Sequence[str], None] = 'b8d1e5f7a3c2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table(
        'open_meal_item',
        schema=None,
        recreate='always',
        table_kwargs={'sqlite_autoincrement': True},
    ) as batch_op:
        batch_op.alter_column('food_id', existing_type=sa.Integer(), nullable=True)
        batch_op.add_column(sa.Column('row', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('certainty', sa.String(length=16), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.execute('DELETE FROM open_meal_item WHERE food_id IS NULL')
    with op.batch_alter_table('open_meal_item', schema=None) as batch_op:
        batch_op.drop_column('certainty')
        batch_op.drop_column('row')
        batch_op.alter_column('food_id', existing_type=sa.Integer(), nullable=False)
