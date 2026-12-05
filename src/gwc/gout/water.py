"""Glasses of water, logged from the gout card's quick-add buttons."""

from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from gwc.analysis.food_day import current_food_day, food_days_around
from gwc.db.models import WaterLog

MAX_ML = 2000.0  # one tap


def add_water(s: Session, at: datetime, ml: float) -> WaterLog:
    if not 0 < ml <= MAX_ML:
        raise ValueError("Pick an amount between 1 and 2,000 ml")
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


def tap(s: Session, zone: ZoneInfo, at: datetime, ml: int) -> None:
    """A quick-add button: add a glass, or (ml 0) take back the current food day's last."""
    if ml:
        add_water(s, at, ml)
        return
    day = current_food_day(s, zone, at)
    undo_last(s, *food_days_around(s, zone, day).bounds(day))
