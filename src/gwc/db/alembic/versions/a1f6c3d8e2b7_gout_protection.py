"""gout protection: protective values per food, a water log, and workout sweat loss

Revision ID: a1f6c3d8e2b7
Revises: c9e4a7f2d1b6
Create Date: 2026-12-05 00:00:00.000000

"""
import json
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

import gwc.db.types


# revision identifiers, used by Alembic.
revision: str = 'a1f6c3d8e2b7'
down_revision: Union[str, Sequence[str], None] = 'c9e4a7f2d1b6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PROFILE_COLUMNS = ('fluid_ml', 'lowfat_dairy_g', 'coffee_ml', 'cherry_g', 'vitamin_c_mg')


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('gout_profile', schema=None) as batch_op:
        for name in PROFILE_COLUMNS:
            batch_op.add_column(sa.Column(name, sa.Float(), nullable=True))
    with op.batch_alter_table('activity', schema=None) as batch_op:
        batch_op.add_column(sa.Column('water_ml', sa.Float(), nullable=True))
    op.create_table('water_log',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('drunk_at', gwc.db.types.UTCDateTime(), nullable=False),
    sa.Column('ml', sa.Float(), nullable=False),
    sa.Column('created_at', gwc.db.types.UTCDateTime(), nullable=False),
    sa.Column('updated_at', gwc.db.types.UTCDateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_water_log'))
    )
    with op.batch_alter_table('water_log', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_water_log_drunk_at'), ['drunk_at'], unique=False)

    # Sweat loss for workouts already synced, from the raw payloads kept for re-parsing.
    bind = op.get_bind()
    water: dict[int, float] = {}
    for (payload,) in bind.execute(
        sa.text("SELECT payload FROM garmin_raw WHERE endpoint = 'activities' ORDER BY fetched_at")
    ):
        rows = json.loads(payload) if isinstance(payload, (str, bytes)) else payload
        for a in rows or []:
            if isinstance(a, dict) and a.get('activityId') and a.get('waterEstimated'):
                water[int(a['activityId'])] = float(a['waterEstimated'])
    for activity_id, ml in water.items():
        bind.execute(
            sa.text("UPDATE activity SET water_ml = :ml WHERE garmin_activity_id = :id"),
            {"ml": ml, "id": activity_id},
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('water_log', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_water_log_drunk_at'))
    op.drop_table('water_log')
    with op.batch_alter_table('activity', schema=None) as batch_op:
        batch_op.drop_column('water_ml')
    with op.batch_alter_table('gout_profile', schema=None) as batch_op:
        for name in PROFILE_COLUMNS:
            batch_op.drop_column(name)
