"""Meals weighed before and after eating: nutrition/open_meals.py and components/measured.py."""

import json
from types import SimpleNamespace as NS
from zoneinfo import ZoneInfo

import pytest
from dash.exceptions import PreventUpdate
from sqlalchemy import select

from fakes import utc
from gwc.db.migrate import upgrade
from gwc.db.models import Food, FoodLog, FoodServing, FoodSource, OpenMeal, OpenMealItem
from gwc.db.session import session_scope
from gwc.nutrition import open_meals
from gwc.nutrition.nutrients import NUTRIENT_KEYS
from gwc.web.app import create_app

NY = ZoneInfo("America/New_York")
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
        s, meal_id, food_id=food_id, eaten_at=AT, weighed_unit=unit, eaten_unit=eaten_unit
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
        assert open_meals.eaten(meal.items[0], open_meals.ingredient(s, meal.items[0])).waiting
        assert not s.scalars(select(FoodLog)).all()  # not counted yet
        s.get(OpenMealItem, items["Cereal"]).left_amount = 0
        s.get(OpenMealItem, items["Milk"]).left_amount = 120.5
    with session_scope() as s:
        open_meals.finish(s, meal_id, tz=NY)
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
        entries = open_meals.finish(s, meal_id, tz=NY)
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
        open_meals.finish(s, meal_id, tz=NY)
    with session_scope() as s:
        assert s.get(OpenMeal, meal_id) is not None  # still there to correct
        assert not s.scalars(select(FoodLog)).all()


def test_untouched_ingredients_arent_logged_and_a_meal_logs_once(db):
    meal_id, items = _cereal_meal(db)
    with session_scope() as s:
        s.get(OpenMealItem, items["Cereal"]).left_amount = 60
        s.get(OpenMealItem, items["Milk"]).left_amount = 0
        assert [e.description for e in open_meals.finish(s, meal_id, tz=NY)] == ["Milk"]
    with pytest.raises(ValueError, match="already logged"), session_scope() as s:
        open_meals.finish(s, meal_id, tz=NY)


def test_a_deleted_serving_asks_for_a_unit(db):
    with session_scope() as s:
        item = _add(s, None, db["Banana"], unit="serving:999")
        item.start_amount, item.left_amount = 2, 1
        assert open_meals.eaten(item, open_meals.ingredient(s, item)).problem == "Pick a unit."


def test_removing_the_last_ingredient_removes_the_meal(db):
    _meal_id, items = _cereal_meal(db)
    with session_scope() as s:
        open_meals.remove_item(s, items["Cereal"])
        assert len(open_meals.open_meals(s)) == 1
        open_meals.remove_item(s, items["Milk"])
        assert not open_meals.open_meals(s)


def test_a_stale_tab_cant_write_into_a_later_meal(db):
    meal_id, old = _cereal_meal(db)
    with session_scope() as s:
        open_meals.discard(s, meal_id)
    _meal_id, new = _cereal_meal(db)
    assert not set(old.values()) & set(new.values())


# --------------------------------------------------------------------------- page


def _typed(monkeypatch, *changes):
    """Make `ctx` report these (component type, item id, value) as just changed."""
    from gwc.web.components import measured

    triggered = [
        {"prop_id": json.dumps({"index": i, "type": kind}) + ".value", "value": value}
        for kind, i, value in changes
    ]
    monkeypatch.setattr(measured, "ctx", NS(triggered=triggered))


def _tap(monkeypatch, food_id, meal_id):
    """Tap a library food in Before & after; returns the meal's id and the new revision."""
    from gwc.web.components import measured

    monkeypatch.setattr(measured, "triggered_click", lambda: {"index": food_id})
    return measured.add_library_food([1], measured.MEASURE, meal_id, None, 0)[:2]


def test_page_saves_then_resumes_then_logs(db, monkeypatch):
    from gwc.web.components import measured
    from gwc.web.components.open_meals import show_open_meals

    assert show_open_meals("open-meals") == ([], "none")
    assert measured.render_meal(None, 0)[0] is None

    meal_id, rev = _tap(monkeypatch, db["Cereal"], None)
    assert rev == 1
    assert _tap(monkeypatch, db["Milk"], meal_id)[0] == meal_id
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
    assert out[0] == meal_id and out[5] == "flex"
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
    from gwc.web.components import measured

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


def test_page_keeps_meals_apart_and_changes_the_time(db, monkeypatch):
    from gwc.db.types import utcnow
    from gwc.web.components import measured
    from gwc.web.components.common import to_picker

    first, _items = _cereal_meal(db)
    out = measured.render_meal(measured.NEW, 0)
    assert out[0] is None and "Cereal, Milk" in str(out[2])
    second = _tap(monkeypatch, db["Banana"], None)[0]
    assert second != first
    assert measured.render_meal(None, 0)[0] == second  # the last one started
    assert measured.render_meal(first, 0)[0] == first

    day, _clock = to_picker(utcnow())
    measured.save_time(day, "07:45", first)
    with session_scope() as s:
        assert to_picker(s.get(OpenMeal, first).eaten_at) == (day, "07:45")
    measured.discard(1, first, 0)
    assert measured.render_meal(first, 1)[0] == second


def test_log_opens_as_before_with_a_switch(db, monkeypatch):
    from gwc.web.components import measured
    from gwc.web.pages import log

    meal_id, _items = _cereal_meal(db)
    usual, resumed = str(log.layout()), str(log.layout(meal=str(meal_id)))
    assert "Store(id='ai-mode', data='log')" in usual
    assert "Store(id='ai-mode', data='measure')" in resumed
    assert f"Store(id='mm-want', data={meal_id})" in resumed

    # A tap on a library food does one thing or the other.
    for module in (log, measured):
        monkeypatch.setattr(module, "triggered_click", lambda: {"index": db["Milk"]})
    assert log.pick_mine([1], "log")["food_id"] == db["Milk"]
    with pytest.raises(PreventUpdate):
        measured.add_library_food([1], "log", None, None, 0)
    with pytest.raises(PreventUpdate):
        log.pick_mine([1], "measure")


def _review(db):
    """What itemizing gives: a library food, a USDA match, an estimate and a scanned label."""
    base = {"eaten_at": AT.isoformat(), "origin": "parse", "error": None, "editable": False}
    usda = {"kcal": 60, "protein_g": 3}
    stew = {k: 0 for k in NUTRIENT_KEYS} | {"kcal": 100}
    return {
        "items": [
            base
            | {"key": 0, "source": "my_food", "food_id": db["Cereal"], "name": "Cereal"}
            | {"grams": 62.0, "amount_label": "62 g", "per100": {"kcal": 380}},
            base
            | {"key": 1, "source": "usda", "name": "Oat milk", "description": "oat milk"}
            | {"grams": 240.0, "amount_label": "1 cup", "per100": usda, "amount_given": False},
            base
            | {"key": 2, "source": "estimate", "name": "400 g stew", "editable": True}
            | {"grams": 400.0, "amount_label": "1 bowl", "per100": stew, "certainty": "rough"},
            base
            | {"key": 3, "source": "label", "name": "Bar", "editable": True, "origin": "label"}
            | {"grams": 0.0, "amount_label": "1 bar", "per100": None, "per_serving": {"kcal": 200}},
        ]
    }


def _add_review(data, *, starts, counts, meal_id=None, save=()):
    from gwc.web.components import measured

    def ids(kind, keys):
        return [{"type": kind, "index": k} for k in keys]

    nut_ids = [{"type": "ai-nut", "index": k, "key": n} for k in (2, 3) for n in NUTRIENT_KEYS]
    nuts = [{2: 400, 3: 200}[i["index"]] if i["key"] == "kcal" else 0 for i in nut_ids]
    values = [starts, [True] * 4, [k in save for k in (1, 2, 3)], counts, nuts, [None] * 4]
    id_lists = [
        ids("ai-grams", (0, 1, 2)),
        ids("ai-include", range(4)),
        ids("ai-save-row", (1, 2, 3)),
        ids("ai-count", (3,)),
        nut_ids,
        ids("ai-certainty", range(4)),
    ]
    return measured.add_reviewed(1, *values, *id_lists, data, 0, meal_id, None, 0)


def test_review_asks_for_starting_amounts_in_this_mode(db):
    from gwc.web.components import describe

    cards = describe.render_review(_review(db), {}, "measure", None)[0]
    text = [str(c) for c in cards]
    assert all("'Start'" in t for t in text)
    assert "value=62.0" in text[0]
    assert "value=240.0" not in text[1]  # one serving Claude chose isn't a weight
    assert "Nutrition for 1 bowl (400 g):" in text[2] and "× 1 bar" in text[3]
    usual = describe.render_review(_review(db), {}, "log", None)[0]
    assert "'Start'" not in str(usual) and "value=240.0" in str(usual[1])


def test_itemized_and_scanned_items_take_before_and_after_amounts(db):
    from gwc.web.components import measured

    out = _add_review(_review(db), starts=[62, None, 400], counts=["2"])
    meal_id = out[0]
    assert out[4:9] == (None, {}, "", None, None)  # the review is done with
    with session_scope() as s:
        cereal, milk, stew, bar = s.get(OpenMeal, meal_id).items
        assert s.get(OpenMeal, meal_id).eaten_at == AT
        assert [i.food_id is not None for i in (cereal, milk, stew, bar)] == [True] + [False] * 3
        starts = [i.start_amount for i in (cereal, milk, stew, bar)]
        assert starts == [62, None, 400, 2]
        ids = [cereal.id, milk.id, stew.id, bar.id]
    cards = str(measured.render_meal(meal_id, 1)[1])
    assert cards.count("'mm-start'") == cards.count("'mm-left'") == 4

    with session_scope() as s:
        s.get(OpenMealItem, ids[1]).start_amount = 300
        for item_id, left in zip(ids, (2, 100, 100, 0.5), strict=True):
            s.get(OpenMealItem, item_id).left_amount = left
        library = s.query(Food).count()
        entries = open_meals.finish(s, meal_id, tz=NY)
        assert [round(e.kcal) for e in entries] == [228, 120, 300, 300]
        assert [e.unit_label for e in entries] == ["60 g", "200 g", "300 g", "1 1/2 × 1 bar"]
        assert [e.description for e in entries] == ["Cereal", "Oat milk", "stew", "Bar"]
        assert [e.certainty for e in entries] == [None, None, "rough", None]
        assert entries[1].note == "Started with 300 g, 100 g left · From: oat milk"
        assert entries[1].food_id is None and entries[1].description == "Oat milk"
        assert s.query(Food).count() == library  # one-offs stay out of the library


def test_a_one_off_can_be_entered_as_portions_eaten_or_saved_to_the_library(db):
    data = _review(db)
    meal_id = _add_review(data, starts=[62, 1, 400], counts=["2"], save=(2, 3))[0]
    with session_scope() as s:
        _cereal, milk, stew, bar = s.get(OpenMeal, meal_id).items
        assert milk.food_id is None and stew.food.name == "stew" and bar.food.name == "Bar"
        assert stew.food.kcal == 100 and stew.food.servings[0].grams == 400
        assert bar.weighed_unit.startswith("serving:") and bar.start_amount == 2
        result = open_meals.eaten(bar, open_meals.ingredient(s, bar))
        assert result.waiting
        bar.left_amount = 1
        assert open_meals.eaten(bar, open_meals.ingredient(s, bar)).totals["kcal"] == 200

    data["items"] = data["items"][2:3]
    second = _add_review(data, starts=[None, None, None], counts=[""])[0]
    with session_scope() as s:
        (stew,) = s.get(OpenMeal, second).items
        stew.by_eaten, stew.eaten_unit, stew.eaten_amount = True, open_meals.PORTION, 0.5
        (entry,) = open_meals.finish(s, second, tz=NY)
        assert (entry.grams, entry.kcal) == (200, 200)
        assert entry.unit_label == "1/2 × 1 bowl (200 g)"


def test_describing_a_measured_meal_tells_claude_so(db, monkeypatch):
    from gwc.coach import parse

    sent = {}

    def run(messages, *_args):
        sent["prompt"] = messages[0]["content"]
        return {"items": []}, "m"

    monkeypatch.setattr(parse, "_run_parser", run)
    parse.parse_description("60 g cereal", NY, AT, measured=True)
    assert "starting amounts" in sent["prompt"] and "amount_given" in sent["prompt"]
    parse.parse_description("60 g cereal", NY, AT)
    assert "What I ate:" in sent["prompt"] and "starting amounts" not in sent["prompt"]
