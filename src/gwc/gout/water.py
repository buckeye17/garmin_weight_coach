"""Water, logged from the gout card's quick-add buttons and its custom-amount dialog."""

from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from gwc.analysis.food_day import current_food_day, food_days_around
from gwc.analysis.units import ML_PER_FL_OZ
from gwc.db.models import WaterLog

MAX_ML = 4000.0  # one entry: a gallon fits
FL_OZ_ML = ML_PER_FL_OZ
QUICK_OZ = (8, 16, 32)  # the quick-add buttons
# Units the custom dialog offers: label -> ml (US measures).
UNITS = {
    "fl oz": FL_OZ_ML,
    "cups": 8 * FL_OZ_ML,
    "pints": 16 * FL_OZ_ML,
    "quarts": 32 * FL_OZ_ML,
    "gallons": 128 * FL_OZ_ML,
    "ml": 1.0,
    "L": 1000.0,
    "bottles (16.9 fl oz)": 500.0,
}


def to_ml(amount: float, unit: str) -> float:
    if unit not in UNITS:
        raise ValueError("Pick a unit")
    return float(amount) * UNITS[unit]


def add_water(s: Session, at: datetime, ml: float) -> WaterLog:
    if not 0 < ml <= MAX_ML:
        raise ValueError("Pick an amount up to a gallon")
    row = WaterLog(drunk_at=at, ml=float(ml))
    s.add(row)
    s.flush()
    return row


def between(s: Session, start: datetime, end: datetime) -> list[WaterLog]:
    return list(
        s.scalars(
            select(WaterLog)
            .where(WaterLog.drunk_at >= start, WaterLog.drunk_at < end)
            .order_by(WaterLog.drunk_at)
        )
    )


def undo_last(s: Session, start: datetime, end: datetime) -> WaterLog | None:
    """Remove the latest glass logged in a span (the day being viewed)."""
    rows = between(s, start, end)
    if not rows:
        return None
    last = rows[-1]
    s.delete(last)
    s.flush()
    return last


def tap(s: Session, zone: ZoneInfo, at: datetime, ml: float) -> None:
    """A quick-add button: add a glass, or (ml 0) take back the current food day's last."""
    if ml:
        add_water(s, at, ml)
        return
    day = current_food_day(s, zone, at)
    undo_last(s, *food_days_around(s, zone, day).bounds(day))
