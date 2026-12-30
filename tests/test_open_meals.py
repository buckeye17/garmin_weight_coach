"""Meals weighed before and after eating: nutrition/open_meals.py and pages/measured.py."""

import json
from types import SimpleNamespace as NS

import dash
import pytest
from dash.exceptions import PreventUpdate
from sqlalchemy import select

from fakes import utc
from gwc.db.migrate import upgrade
from gwc.db.models import Food, FoodLog, FoodServing, FoodSource, OpenMeal, OpenMealItem
from gwc.db.session import session_scope
from gwc.nutrition import open_meals
from gwc.web.app import create_app

AT = utc(2026, 12, 30, 13, 10)


@pytest.fixture(scope="module")
def app():
    return create_app()


@pytest.fixture
def db(app, isolated_settings):
    """Food ids by name: cereal and milk by weight, a banana with a serving."""
    upgrade()
    with session_scope() as s:
        cereal = Food(source=FoodSource.CUSTOM, name="Cereal", kcal=380, carbs_g=80)
        milk = Food(source=FoodSource.CUSTOM, name="Milk", kcal=50, protein_g=3.4)
        banana = Food(source=FoodSource.CUSTOM, name="Banana", kcal=90)
        banana.servings.append(FoodServing(label="1 medium", grams=118))
        s.add_all([cereal, milk, banana])
        s.flush()
        return {f.name: f.id for f in (cereal, milk, banana)}


def _add(s, meal_id, food_id, unit="g", eaten_unit="g"):
    return open_meals.add_item(
        s, meal_id, food_id, eaten_at=AT, weighed_unit=unit, eaten_unit=eaten_unit
    )


def _cereal_meal(db) -> tuple[int, dict[str, int]]:
    with session_scope() as s:
        cereal = _add(s, None, db["Cereal"])
        milk = _add(s, cereal.meal_id, db["Milk"])
        cereal.start_amount, milk.start_amount = 60, 300
        return cereal.meal_id, {"Cereal": cereal.id, "Milk": milk.id}


def test_starting_amounts_wait_in_the_database_until_whats_left_is_entered(db):
    meal_id, items = _cereal_meal(db)
    with session_scope() as s:  # an hour later, nothing but the database to go on
        (meal,) = open_meals.open_meals(s)
        assert [(i.food.name, i.start_amount) for i in meal.items] == [
            ("Cereal", 60),
            ("Milk", 300),
        ]
        assert open_meals.eaten(meal.items[0], meal.items[0].food).waiting
        assert not s.scalars(select(FoodLog)).all()  # not counted yet
        s.get(OpenMealItem, items["Cereal"]).left_amount = 0
        s.get(OpenMealItem, items["Milk"]).left_amount = 120.5
    with session_scope() as s:
        open_meals.finish(s, meal_id, tz="America/New_York")
    with session_scope() as s:
        cereal, milk = s.scalars(select(FoodLog).order_by(FoodLog.id))
        assert (cereal.grams, cereal.kcal, cereal.unit_label) == (60, pytest.approx(228), "60 g")
        assert (milk.grams, milk.kcal, milk.unit_label) == (179.5, pytest.approx(89.75), "179.5 g")
        assert cereal.note == "Started with 60 g, none left"
        assert milk.note == "Started with 300 g, 120.5 g left"
        assert cereal.eaten_at == milk.eaten_at == AT
        assert not s.scalars(select(OpenMeal)).all() and not s.scalars(select(OpenMealItem)).all()


def test_an_ingredient_can_be_entered_as_the_amount_eaten(db):
    meal_id, items = _cereal_meal(db)
    with session_scope() as s:
        serving = s.scalars(select(FoodServing)).one()
        banana = _add(s, meal_id, db["Banana"], eaten_unit=f"serving:{serving.id}")
        banana.by_eaten, banana.eaten_amount = True, 0.5
        for item_id in items.values():
            s.get(OpenMealItem, item_id).left_amount = 10
        entries = open_meals.finish(s, meal_id, tz="America/New_York")
        assert [e.grams for e in entries] == [50, 290, 59]
        assert entries[2].unit_label == "1/2 × 1 medium" and entries[2].note is None


@pytest.mark.parametrize(
    ("start", "left", "problem"),
    [
        (None, None, "Cereal: Enter the starting amount"),
        (60, None, "Cereal: Enter what's left"),
        (60, 70, "Cereal: There's more left"),
        (60, 60, "Nothing was eaten"),
    ],
)
def test_finishing_needs_every_amount(db, start, left, problem):
    with session_scope() as s:
        item = _add(s, None, db["Cereal"])
        item.start_amount, item.left_amount = start, left
        meal_id = item.meal_id
    with pytest.raises(ValueError, match=problem), session_scope() as s:
        open_meals.finish(s, meal_id, tz="America/New_York")
    with session_scope() as s:
        assert s.get(OpenMeal, meal_id) is not None  # still there to correct
        assert not s.scalars(select(FoodLog)).all()


def test_untouched_ingredients_arent_logged_and_a_meal_logs_once(db):
    meal_id, items = _cereal_meal(db)
    with session_scope() as s:
        s.get(OpenMealItem, items["Cereal"]).left_amount = 60
        s.get(OpenMealItem, items["Milk"]).left_amount = 0
        assert [e.description for e in open_meals.finish(s, meal_id, tz="America/New_York")] == [
            "Milk"
        ]
    with pytest.raises(ValueError, match="already logged"), session_scope() as s:
        open_meals.finish(s, meal_id, tz="America/New_York")


def test_a_deleted_serving_asks_for_a_unit(db):
    with session_scope() as s:
        item = _add(s, None, db["Banana"], unit="serving:999")
        item.start_amount, item.left_amount = 2, 1
        assert open_meals.eaten(item, item.food or s.get(Food, db["Banana"])).problem


def test_removing_the_last_ingredient_removes_the_meal(db):
    _meal_id, items = _cereal_meal(db)
    with session_scope() as s:
        open_meals.remove_item(s, items["Cereal"])
        assert len(open_meals.open_meals(s)) == 1
        open_meals.remove_item(s, items["Milk"])
        assert not open_meals.open_meals(s)


# --------------------------------------------------------------------------- page


def _typed(monkeypatch, *changes):
    """Make `ctx` report these (component type, item id, value) as just changed."""
    from gwc.web.pages import measured

    triggered = [
        {"prop_id": json.dumps({"index": i, "type": kind}) + ".value", "value": value}
        for kind, i, value in changes
    ]
    monkeypatch.setattr(measured, "ctx", NS(triggered=triggered))


def test_page_saves_then_resumes_then_logs(db, monkeypatch):
    from gwc.web.components.open_meals import show_open_meals
    from gwc.web.pages import measured

    assert show_open_meals("open-meals") == ([], "none")
    assert measured.render_meal(None, 0)[0] is None

    meal_id, rev, cleared, _ = measured.add_food(str(db["Cereal"]), None, None, 0)
    assert (rev, cleared) == (1, None)
    assert measured.add_food(str(db["Milk"]), meal_id, None, 1)[0] == meal_id
    with session_scope() as s:
        cereal, milk = (i.id for i in s.get(OpenMeal, meal_id).items)
    line_ids = [{"type": "mm-line", "index": i} for i in (cereal, milk)]

    _typed(monkeypatch, ("mm-start", cereal, "60"), ("mm-start", milk, "300"))
    lines, total, saved = measured.save_amounts(*[[]] * 5, line_ids, meal_id)
    assert all("what's left" in line for line in lines)
    assert "2 of 2 still to enter" in total and saved == measured.SAVED

    # A fresh page load: the notice leads back, and the amounts are filled in.
    assert "Cereal, Milk" in str(show_open_meals("open-meals"))
    out = measured.render_meal(None, 0)
    assert out[0] == meal_id and out[6] == "flex"
    assert "value='60'" in str(out[1]) and "value='300'" in str(out[1])

    # One box changing leaves the others alone, and unreadable text isn't kept.
    _typed(monkeypatch, ("mm-left", cereal, "abc"))
    lines, _total, _saved = measured.save_amounts(*[[]] * 5, line_ids, meal_id)
    assert "Can't read" in lines[0]
    with session_scope() as s:
        item = s.get(OpenMealItem, cereal)
        assert (item.start_amount, item.left_amount) == (60, None)

    def finish(left):
        ids = [[{"type": kind, "index": i} for i in (cereal, milk)] for kind in measured.FIELDS]
        values = [["60", "300"], left, ["g", "g"], [], []]
        ids[3:] = [[], []]
        return measured.finish(1, meal_id, None, None, 5, *values, *ids)

    assert finish(["0", ""])[4].startswith("Milk: Enter what's left")
    want, rev, message, display, error = finish(["0", "120"])
    assert (want, rev, display, error) == (None, 6, "block", "")
    assert "60 g Cereal, 180 g Milk (318 kcal)" in str(message)
    with session_scope() as s:
        assert [e.grams for e in s.scalars(select(FoodLog))] == [60, 180]
    assert measured.render_meal(meal_id, 6)[0] is None
    assert finish(["0", "120"])[4] == "This meal was already logged or discarded."


def test_page_switches_an_ingredient_to_amount_eaten_and_back(db):
    from gwc.web.pages import measured

    meal_id, items = _cereal_meal(db)
    with session_scope() as s:
        s.get(OpenMealItem, items["Cereal"]).left_amount = 20.5
    ids = [{"type": "mm-how", "index": i} for i in items.values()]
    assert measured.change_how(["weighed", "eaten"], ids, 0) == 1
    cards = str(measured.render_meal(meal_id, 1)[1])
    assert "value='20.5'" in cards
    assert cards.count("'mm-eaten'") == 1 and cards.count("'mm-start'") == 1
    with pytest.raises(PreventUpdate):  # drawing the list fires it with nothing changed
        measured.change_how(["weighed", "eaten"], ids, 1)
    measured.change_how(["weighed", "weighed"], ids, 1)
    assert "value='300'" in str(measured.render_meal(meal_id, 2)[1])  # the start is still there


def test_page_keeps_meals_apart_and_changes_the_time(db):
    from gwc.db.types import utcnow
    from gwc.web.components.common import to_picker
    from gwc.web.pages import measured

    first, _items = _cereal_meal(db)
    out = measured.render_meal(measured.NEW, 0)
    assert out[0] is None and "Cereal, Milk" in str(out[2])
    second = measured.add_food(str(db["Banana"]), None, None, 0)[0]
    assert second != first
    assert measured.render_meal(None, 0)[0] == second  # the last one started
    assert measured.render_meal(first, 0)[0] == first

    day, _clock = to_picker(utcnow())
    measured.save_time(day, "07:45", first)
    with session_scope() as s:
        assert to_picker(s.get(OpenMeal, first).eaten_at) == (day, "07:45")
    measured.discard(1, first, 0)
    assert measured.render_meal(first, 1)[0] == second


def test_log_opens_as_before_with_a_switch(db):
    from gwc.web.components.open_meals import switch_mode
    from gwc.web.pages import log, measured

    assert "value='/log'" in str(log.layout())
    assert "my-food" not in str(measured.layout())
    assert switch_mode("/log/measured?day=2026-12-01", "/log") == "/log/measured?day=2026-12-01"
    with pytest.raises(PreventUpdate):
        switch_mode("/log", "/log")
    assert dash.page_registry["gwc.web.pages.measured"]["path"] == "/log/measured"
