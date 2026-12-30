"""open meals

Revision ID: b8d1e5f7a3c2
Revises: f3a9c6b1d7e4
Create Date: 2026-12-30 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

import gwc.db.types


# revision identifiers, used by Alembic.
revision: str = 'b8d1e5f7a3c2'
down_revision: Union[str, Sequence[str], None] = 'f3a9c6b1d7e4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'open_meal',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('eaten_at', gwc.db.types.UTCDateTime(), nullable=False),
        sa.Column('created_at', gwc.db.types.UTCDateTime(), nullable=False),
        sa.Column('updated_at', gwc.db.types.UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_open_meal')),
    )
    op.create_table(
        'open_meal_item',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('meal_id', sa.Integer(), nullable=False),
        sa.Column('food_id', sa.Integer(), nullable=False),
        sa.Column('by_eaten', sa.Boolean(), nullable=False),
        sa.Column('start_amount', sa.Float(), nullable=True),
        sa.Column('left_amount', sa.Float(), nullable=True),
        sa.Column('weighed_unit', sa.String(length=32), nullable=False),
        sa.Column('eaten_amount', sa.Float(), nullable=True),
        sa.Column('eaten_unit', sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(
            ['food_id'], ['food.id'], name=op.f('fk_open_meal_item_food_id_food'),
            ondelete='CASCADE',
        ),
        sa.ForeignKeyConstraint(
            ['meal_id'], ['open_meal.id'], name=op.f('fk_open_meal_item_meal_id_open_meal'),
            ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_open_meal_item')),
    )
    with op.batch_alter_table('open_meal_item', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_open_meal_item_meal_id'), ['meal_id'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('open_meal_item', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_open_meal_item_meal_id'))
    op.drop_table('open_meal_item')
    op.drop_table('open_meal')
