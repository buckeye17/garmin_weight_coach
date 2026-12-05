"""Small key/value store for user preferences and app state (the `setting` table)."""

from typing import Any

from sqlalchemy.orm import Session

from gwc.db.models import Setting
from gwc.db.session import session_scope

DEFAULTS: dict[str, Any] = {
    "sync_time": "09:01",
    "food_day_fallback_hour": 9,
    # Analysis (milestone 4). Goal is stored in kg/month; None means no goal set.
    "goal.loss_kg_per_month": None,
    "targets.tdee_method": "auto",  # auto | calibrated | garmin | adaptive
    "analysis.trend_alpha": 0.1,
    "analysis.kcal_per_kg_lost": 22.0,
    "analysis.max_weekly_loss_pct": 1.0,
    "analysis.adaptive_window_days": 21,
    # Share of each day's net Garmin workout kcal added to that day's calorie target.
    "targets.exercise_eat_back_pct": 75,
    # Share of each day's active kcal outside workouts, above your usual, added likewise.
    "targets.steps_eat_back_pct": 50,
    # Which country's menus restaurant lookups use (recipes and portions differ by country).
    "food.country": "United States",
    # Gout protection goals for a food day. Fluids rise by Garmin's sweat estimate.
    "gout.fluid_goal_ml": 2500,
    "gout.dairy_goal": 2,  # servings of low-fat milk or yogurt
    "gout.vitamin_c_goal_mg": 500,
    "gout.cherry_goal": 1,  # servings of about 10–12 cherries
}


def get_pref(key: str, default: Any = None, session: Session | None = None) -> Any:
    if session is not None:
        row = session.get(Setting, key)
    else:
        with session_scope() as s:
            row = s.get(Setting, key)
    if row is None:
        return default if default is not None else DEFAULTS.get(key)
    return row.value


def set_pref(key: str, value: Any, session: Session | None = None) -> None:
    def _set(s: Session) -> None:
        row = s.get(Setting, key)
        if row is None:
            s.add(Setting(key=key, value=value))
        else:
            row.value = value

    if session is not None:
        _set(session)
    else:
        with session_scope() as s:
            _set(s)


def delete_pref(key: str) -> None:
    with session_scope() as s:
        row = s.get(Setting, key)
        if row is not None:
            s.delete(row)
