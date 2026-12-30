"""Meals weighed before and after eating, saved between the two.

Each ingredient is entered either as what was there at the start and what's left, or as
the amount eaten. The meal is stored as soon as its first ingredient is added, so the
page can be closed between weighings; finishing it logs what was eaten of each.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from gwc.db.models import Food, FoodLog, OpenMeal, OpenMealItem
from gwc.nutrition import log
from gwc.nutrition.foods import UnitOption, load_food, unit_options
from gwc.nutrition.nutrients import per100_of, scale

AMOUNTS = ("start_amount", "left_amount", "eaten_amount")
UNITS = ("weighed_unit", "eaten_unit")


@dataclass(frozen=True)
class Eaten:
    """How much of an item was eaten, or what's still needed (`problem`) to know."""

    amount: float | None = None
    unit: UnitOption | None = None
    totals: dict[str, float] | None = None
    problem: str | None = None
    waiting: bool = False  # only what's left is missing: normal while still eating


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
    food_id: int,
    *,
    eaten_at: datetime,
    weighed_unit: str,
    eaten_unit: str,
) -> OpenMealItem:
    """Add a food to a meal, starting a new meal when `meal_id` is None or already gone."""
    if load_food(s, food_id) is None:
        raise ValueError("Food not found")
    meal = s.get(OpenMeal, meal_id) if meal_id else None
    if meal is None:
        meal = OpenMeal(eaten_at=eaten_at)
        s.add(meal)
    item = OpenMealItem(
        food_id=food_id, by_eaten=False, weighed_unit=weighed_unit, eaten_unit=eaten_unit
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


def unit_of(item: OpenMealItem, food: Food) -> UnitOption | None:
    """The unit the item is entered in; None if that serving has since left the food."""
    value = item.eaten_unit if item.by_eaten else item.weighed_unit
    return next((o for o in unit_options(food) if o.value == value), None)


def eaten(item: OpenMealItem, food: Food) -> Eaten:
    unit = unit_of(item, food)
    if unit is None:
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
    return Eaten(amount, unit, scale(per100_of(food), amount * unit.grams))


def _note(item: OpenMealItem, unit: UnitOption) -> str | None:
    if item.by_eaten:
        return None
    start = log.unit_label(item.start_amount, unit.label)
    left = log.unit_label(item.left_amount, unit.label) if item.left_amount else "none"
    return f"Started with {start}, {left} left"


def finish(s: Session, meal_id: int, *, tz: str) -> list[FoodLog]:
    """Log what was eaten of each ingredient and drop the open meal.

    Raises ValueError, naming the ingredient, while any amount is missing or impossible.
    Ingredients that weren't touched are left out.
    """
    meal = s.get(OpenMeal, meal_id)
    if meal is None:
        raise ValueError("This meal was already logged or discarded.")
    entries = []
    for item in meal.items:
        food = load_food(s, item.food_id)
        result = eaten(item, food)
        if result.problem:
            raise ValueError(f"{food.name}: {result.problem}")
        if result.amount > 0:
            entries.append(
                log.log_food(
                    s,
                    food_id=food.id,
                    amount=result.amount,
                    unit=result.unit.value,
                    eaten_at=meal.eaten_at,
                    tz=tz,
                    note=_note(item, result.unit),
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
