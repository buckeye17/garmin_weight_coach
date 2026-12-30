"""Meals weighed before and after eating, saved between the two.

Each ingredient is entered either as what was there at the start and what's left, or as
the amount eaten. The meal is stored as soon as its first ingredient is added, so the
page can be closed between weighings; finishing it logs what was eaten of each.

An ingredient is a library food (`food_id`) or a one-off that was described or scanned:
its review row (coach/parse.py) is kept in `row`, and it's logged the way that row would be.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from gwc.analysis.units import G_PER_OZ
from gwc.db.models import FoodLog, OpenMeal, OpenMealItem
from gwc.nutrition import log
from gwc.nutrition.foods import UnitOption, load_food, unit_options
from gwc.nutrition.nutrients import per100_of, scale

UNITS = ("weighed_unit", "eaten_unit")
PORTION = "portion"  # a one-off's own serving, e.g. "1 bowl"
# Stands in for a portion's weight when it isn't known; such an item has no g or oz.
NOMINAL_GRAMS = 100.0


@dataclass(frozen=True)
class Ingredient:
    """What an item is made of, whichever way it came in."""

    name: str
    per100: dict[str, float | None]
    units: list[UnitOption]


@dataclass(frozen=True)
class Eaten:
    """How much of an item was eaten, or what's still needed (`problem`) to know."""

    amount: float | None = None
    unit: UnitOption | None = None
    totals: dict[str, float] | None = None
    problem: str | None = None
    waiting: bool = False  # only what's left is missing: normal while still eating


def row_units(row: dict[str, Any]) -> list[UnitOption]:
    """A one-off's units. `portion` is {"label", "grams"}, with grams None if unknown."""
    portion = row.get("portion")
    options = []
    if portion:
        options.append(UnitOption(PORTION, portion["label"], portion.get("grams") or NOMINAL_GRAMS))
        if not portion.get("grams"):
            return options
    return [*options, UnitOption("g", "g", 1.0), UnitOption("oz", "oz", G_PER_OZ)]


def ingredient(s: Session, item: OpenMealItem) -> Ingredient:
    if item.food_id is not None:
        food = load_food(s, item.food_id)
        return Ingredient(food.name, per100_of(food), unit_options(food))
    return Ingredient(item.row["name"], item.row["per100"], row_units(item.row))


def item_name(item: OpenMealItem) -> str:
    return item.food.name if item.food_id is not None else item.row["name"]


def open_meals(s: Session) -> list[OpenMeal]:
    """Unfinished meals, the last one started first."""
    q = (
        select(OpenMeal)
        .options(selectinload(OpenMeal.items).selectinload(OpenMealItem.food))
        .order_by(OpenMeal.id.desc())
    )
    return list(s.scalars(q))


def add_item(
    s: Session,
    meal_id: int | None,
    *,
    food_id: int | None = None,
    row: dict[str, Any] | None = None,
    eaten_at: datetime,
    weighed_unit: str,
    eaten_unit: str,
    start: float | None = None,
    eaten: float | None = None,
    certainty: str | None = None,
) -> OpenMealItem:
    """Add a food or a one-off, starting a new meal when `meal_id` is None or already gone."""
    if food_id is None and row is None:
        raise ValueError("Nothing to add")
    if food_id is not None and load_food(s, food_id) is None:
        raise ValueError("Food not found")
    meal = s.get(OpenMeal, meal_id) if meal_id else None
    if meal is None:
        meal = OpenMeal(eaten_at=eaten_at)
        s.add(meal)
    item = OpenMealItem(
        food_id=food_id,
        row=None if food_id is not None else row,
        by_eaten=False,
        start_amount=start,
        weighed_unit=weighed_unit,
        eaten_amount=eaten,
        eaten_unit=eaten_unit,
        certainty=certainty,
    )
    meal.items.append(item)
    s.flush()
    return item


def remove_item(s: Session, item_id: int) -> None:
    """Remove an ingredient; a meal with none left is gone too."""
    item = s.get(OpenMealItem, item_id)
    if item is None:
        return
    meal = item.meal
    meal.items.remove(item)
    if not meal.items:
        s.delete(meal)
    s.flush()


def eaten(item: OpenMealItem, what: Ingredient) -> Eaten:
    value = item.eaten_unit if item.by_eaten else item.weighed_unit
    unit = next((o for o in what.units if o.value == value), None)
    if unit is None:  # that serving has since been taken off the food
        return Eaten(problem="Pick a unit.")
    if item.by_eaten:
        if item.eaten_amount is None:
            return Eaten(problem="Enter the amount you ate.")
        amount = item.eaten_amount
    else:
        if item.start_amount is None:
            return Eaten(problem="Enter the starting amount.")
        if item.left_amount is None:
            return Eaten(problem="Enter what's left (0 if you finished it).", waiting=True)
        if item.left_amount > item.start_amount:
            return Eaten(problem="There's more left than you started with.")
        amount = round(item.start_amount - item.left_amount, 6)
    return Eaten(amount, unit, scale(what.per100, amount * unit.grams))


def _weights(item: OpenMealItem, unit: UnitOption) -> str | None:
    """The two weights in words, for the log note."""
    if item.by_eaten:
        return None
    start = log.unit_label(item.start_amount, unit.label)
    left = log.unit_label(item.left_amount, unit.label) if item.left_amount else "none"
    return f"Started with {start}, {left} left"


def _log_one_off(
    s: Session, item: OpenMealItem, result: Eaten, eaten_at: datetime, tz: ZoneInfo
) -> FoodLog:
    from gwc.coach.parse import log_row

    grams = result.amount * result.unit.grams
    label = log.unit_label(result.amount, result.unit.label)
    entry = log_row(
        s,
        {
            **item.row,
            "grams": grams,
            "totals": result.totals,
            "amount_label": label,
            "eaten_at": eaten_at.isoformat(),
            "certainty": item.certainty,
            "save": False,
        },
        tz,
    )
    known = result.unit.value == PORTION and (item.row.get("portion") or {}).get("grams")
    entry.unit_label = f"{label} ({grams:.0f} g)" if known else label
    weights = _weights(item, result.unit)
    entry.note = " · ".join(x for x in (weights, entry.note) if x) or None
    return entry


def finish(s: Session, meal_id: int, *, tz: ZoneInfo) -> list[FoodLog]:
    """Log what was eaten of each ingredient and drop the open meal.

    Raises ValueError, naming the ingredient, while any amount is missing or impossible.
    Ingredients that weren't touched are left out.
    """
    meal = s.get(OpenMeal, meal_id)
    if meal is None:
        raise ValueError("This meal was already logged or discarded.")
    entries = []
    for item in meal.items:
        what = ingredient(s, item)
        result = eaten(item, what)
        if result.problem:
            raise ValueError(f"{what.name}: {result.problem}")
        if not result.amount:
            continue
        if item.food_id is None:
            entries.append(_log_one_off(s, item, result, meal.eaten_at, tz))
            continue
        entries.append(
            log.log_food(
                s,
                food_id=item.food_id,
                amount=result.amount,
                unit=result.unit.value,
                eaten_at=meal.eaten_at,
                tz=str(tz),
                note=_weights(item, result.unit),
                certainty=item.certainty,
            )
        )
    if not entries:
        raise ValueError("Nothing was eaten, so there's nothing to log. Discard it instead?")
    s.delete(meal)
    s.flush()
    return entries


def discard(s: Session, meal_id: int) -> None:
    meal = s.get(OpenMeal, meal_id)
    if meal is not None:
        s.delete(meal)
