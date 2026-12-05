import json
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from gwc.coach import llm
from gwc.coach.llm import LLMError, LLMResult
from gwc.db.migrate import upgrade
from gwc.db.models import (
    Activity,
    Food,
    FoodLog,
    FoodSource,
    GoutDay,
    GoutFlare,
    GoutProfile,
    LogSource,
    RecipeItem,
)
from gwc.db.session import session_scope
from gwc.gout import daily, estimate, flares, profiles, triggers
from gwc.gout.triggers import Level

NY = ZoneInfo("America/New_York")
NOW = datetime(2026, 11, 5, 18, 0, tzinfo=UTC)  # 13:00 EST


@pytest.fixture
def db(isolated_settings):
    upgrade()


class Backend:
    name = "fake"

    def __init__(self, respond):
        self.respond = respond
        self.requests = []

    def run(self, req):
        self.requests.append(req)
        return self.respond(req)


def food(s, name, *, source=FoodSource.CUSTOM, sugar=0.0, **kw) -> Food:
    f = Food(source=source, name=name, kcal=100, protein_g=10, sugar_g=sugar, **kw)
    s.add(f)
    s.flush()
    return f


def entry(s, f: Food | None, grams: float, at: datetime, *, sugar=0.0, desc=None) -> FoodLog:
    e = FoodLog(
        eaten_at=at,
        tz="America/New_York",
        food_id=f.id if f else None,
        description=desc or (f.name if f else "meal"),
        grams=grams,
        sugar_g=sugar,
        source=LogSource.CUSTOM if f else LogSource.AI,
    )
    s.add(e)
    s.flush()
    return e


def profile(s, f: Food, purine, animal=0.0, alcohol=0.0, sweet=False, source="ai", **protect):
    """A complete profile; protective values (PROTECT_KEYS) default to 0."""
    return profiles.save_profile(
        s,
        food_id=f.id,
        purine_mg=purine,
        animal_purine_mg=animal,
        alcohol_g=alcohol,
        sweet_drink=sweet,
        source=source,
        protect={k: protect.get(k, 0.0) for k in profiles.PROTECT_KEYS},
    )


# --------------------------------------------------------------------------- profiles


def test_food_profile_scales_and_entry_profile_wins(db):
    with session_scope() as s:
        chicken = food(s, "Chicken breast")
        profile(s, chicken, 140, 140)
        e = entry(s, chicken, 200, NOW)
        book = profiles.ProfileBook(s)
        x = book.exposure(e)
        assert x.purine_mg == pytest.approx(280) and x.plant_purine_mg == 0

        profiles.save_profile(
            s,
            food_log_id=e.id,
            purine_mg=50,
            animal_purine_mg=0,
            alcohol_g=0,
            sweet_drink=False,
            source="manual",
        )
        assert profiles.ProfileBook(s).exposure(e).purine_mg == pytest.approx(100)


def test_values_are_clamped():
    assert profiles.clean_values(-5, 50, 200) == (0.0, 0.0, 80.0)
    assert profiles.clean_values(100, 150, None) == (100.0, 100.0, 0.0)


def test_daily_purines_sum_each_food_day(db):
    with session_scope() as s:
        liver = food(s, "Liver")
        lentils = food(s, "Lentils")
        profile(s, liver, 300, 300)
        profile(s, lentils, 100)
        entry(s, liver, 100, NOW)
        entry(s, lentils, 200, NOW + timedelta(hours=1))
        entry(s, None, 150, NOW + timedelta(hours=2))  # not estimated yet
        entry(s, lentils, 50, NOW + timedelta(days=2))
        today = NOW.astimezone(NY).date()
        days = daily.daily_purines(s, NY, today, today + timedelta(days=3))
    assert [d.day for d in days] == [today, today + timedelta(days=2)]  # logged days only
    first = days[0]
    assert first.exposure.purine_mg == pytest.approx(500)
    assert first.exposure.animal_purine_mg == pytest.approx(300)
    assert first.unestimated == 1
    assert [daily.band(v) for v in (400, 401, 1000, 1001)] == [
        "Low",
        "Moderate",
        "Moderate",
        "High",
    ]


def test_recipe_uses_ingredients(db):
    with session_scope() as s:
        beef = food(s, "Beef")
        beans = food(s, "Beans")
        soda = food(s, "Cola", sugar=10)
        profile(s, beef, 120, 120)
        profile(s, beans, 60)
        profile(s, soda, 0, sweet=True)
        chili = food(s, "Chili", source=FoodSource.RECIPE, recipe_yield_g=500)
        chili.recipe_items = [
            RecipeItem(ingredient_id=beef.id, grams=200),
            RecipeItem(ingredient_id=beans.id, grams=200),
            RecipeItem(ingredient_id=soda.id, grams=100),
        ]
        s.flush()
        p = profiles.ProfileBook(s).for_food(chili.id)
        assert p.source == "recipe"
        assert p.purine_mg == pytest.approx((240 + 120) / 5)
        assert p.animal_purine_mg == pytest.approx(240 / 5)
        assert p.sweet_sugar_g == pytest.approx(10 / 5)

        missing = food(s, "Mystery")
        chili.recipe_items.append(RecipeItem(ingredient_id=missing.id, grams=10))
        s.flush()
        assert profiles.ProfileBook(s).for_food(chili.id) is None


def test_sweet_drink_counts_its_sugar(db):
    with session_scope() as s:
        cola = food(s, "Cola", sugar=10.6)
        profile(s, cola, 0, sweet=True)
        e = entry(s, cola, 368, NOW)
        assert profiles.ProfileBook(s).exposure(e).sweet_sugar_g == pytest.approx(39, abs=0.1)
        one_off = entry(s, None, 300, NOW, sugar=30, desc="Lemonade")
        profiles.save_profile(
            s,
            food_log_id=one_off.id,
            purine_mg=0,
            animal_purine_mg=0,
            alcohol_g=0,
            sweet_drink=True,
            source="ai",
        )
        assert profiles.ProfileBook(s).exposure(one_off).sweet_sugar_g == pytest.approx(30)


def test_entry_override_updates_food_or_entry(db):
    with session_scope() as s:
        steak = food(s, "Steak")
        e = entry(s, steak, 250, NOW)
        profiles.save_entry_override(
            s, e.id, purine_mg=300, animal_purine_mg=300, alcohol_g=0, sweet_drink=False
        )
        row = s.query(GoutProfile).filter_by(food_id=steak.id).one()
        assert row.purine_mg == pytest.approx(120) and row.source == "manual"

        meal = entry(s, None, 400, NOW, desc="Ramen")
        profiles.save_entry_override(
            s, meal.id, purine_mg=200, animal_purine_mg=100, alcohol_g=0, sweet_drink=False
        )
        row = s.query(GoutProfile).filter_by(food_log_id=meal.id).one()
        assert row.purine_mg == pytest.approx(50) and row.animal_purine_mg == pytest.approx(25)


# --------------------------------------------------------------------------- estimates


def test_pending_lists_foods_ingredients_and_one_offs(db):
    with session_scope() as s:
        a = food(s, "Tuna")
        b = food(s, "Rice")
        done = food(s, "Egg")
        profile(s, done, 5)
        bowl = food(s, "Poke bowl", source=FoodSource.RECIPE, recipe_yield_g=300)
        bowl.recipe_items = [
            RecipeItem(ingredient_id=a.id, grams=150),
            RecipeItem(ingredient_id=b.id, grams=150),
        ]
        old = food(s, "Old", is_archived=True)
        entry(s, old, 100, NOW - timedelta(days=200))
        entry(s, None, 350, NOW - timedelta(hours=3), desc="Pho")
        keys = [i["key"] for i in estimate.pending(s, NOW)]
    assert sorted(k for k in keys if k.startswith("food")) == sorted(
        [f"food:{a.id}", f"food:{b.id}"]
    )
    assert len([k for k in keys if k.startswith("entry")]) == 1


def test_estimate_saves_answers_and_keeps_manual(db, monkeypatch):
    monkeypatch.setattr(estimate, "utcnow", lambda: NOW)
    with session_scope() as s:
        sardines = food(s, "Sardines")
        beer = food(s, "Beer")
        meal = entry(s, None, 400, NOW - timedelta(hours=2), desc="Ramen")
        ids = (sardines.id, beer.id, meal.id)

    FIELDS = ("purine_mg", "animal_purine_mg", "alcohol_g", "sweet_drink")

    def respond(req):
        items = json.loads(req.messages[0]["content"])["items"]
        assert req.output_schema is estimate.SCHEMA and req.config.effort == "low"
        values = {
            f"food:{ids[0]}": (300, 300, 0, False),
            f"food:{ids[1]}": (10, 0, 3.9, False),
            f"entry:{ids[2]}": (60, 40, 0, False),
        }
        rows = [
            dict(zip(FIELDS, values[i["key"]], strict=True)) | {"key": i["key"], "note": "typical"}
            for i in items
        ]
        rows.append(
            {
                "key": "food:9999",
                "purine_mg": 1,
                "animal_purine_mg": 0,
                "alcohol_g": 0,
                "sweet_drink": False,
                "note": "not asked",
            }
        )
        return LLMResult(text="", data={"items": rows})

    backend = Backend(respond)
    llm.set_backend_override(backend)
    assert estimate.estimate_pending() == 3
    assert estimate.pending_count(NOW) == 0
    with session_scope() as s:
        assert s.query(GoutProfile).count() == 3
        beer_row = s.query(GoutProfile).filter_by(food_id=ids[1]).one()
        assert beer_row.alcohol_g == pytest.approx(3.9) and beer_row.source == "ai"
    assert estimate.estimate_pending() == 0
    assert len(backend.requests) == 1


def test_scheduled_estimate_backs_off_after_failure(db, monkeypatch):
    with session_scope() as s:
        food(s, "Liver")

    def fail(req):
        raise LLMError("down")

    llm.set_backend_override(Backend(fail))
    monkeypatch.setattr(estimate, "_last_failure", None)
    estimate.run_if_pending()
    job = next(iter(estimate.get_jobs()._jobs.values()))
    deadline = datetime.now() + timedelta(seconds=5)
    while job.running and datetime.now() < deadline:
        pass
    assert job.status == "error" and estimate._last_failure is not None
    started = []
    monkeypatch.setattr(estimate, "start_estimate", lambda: started.append(1))
    estimate.run_if_pending()
    assert not started


# --------------------------------------------------------------------------- flares


def test_flare_lifecycle(db):
    start = datetime(2026, 11, 2, 21, 0, tzinfo=NY)
    with session_scope() as s:
        with pytest.raises(ValueError, match="how bad"):
            flares.save_flare(s, None, started_at=start, tz="America/New_York", joints=[], note="")
        flare = flares.save_flare(
            s,
            None,
            started_at=start,
            tz="America/New_York",
            joints=["Big toe", "big toe", " Ankle "],
            note="woke up with it",
            severity=3,
            medications=["Colchicine"],
        )
        fid = flare.id
    with session_scope() as s:
        flare = flares.load_flare(s, fid)
        assert flare.joints == ["Big toe", "Ankle"]
        assert [(d.day, d.severity, d.medications) for d in flare.days] == [
            (date(2026, 11, 2), 3, ["Colchicine"])
        ]
        assert flares.active_flare(s).id == fid
        flares.set_day(s, fid, date(2026, 11, 3), 4, ["Ibuprofen"], None)
        flares.set_day(s, fid, date(2026, 11, 4), 2, [], None)
        flares.set_day(s, fid, date(2026, 11, 3), 5, ["Ibuprofen"], "worst night")
        with pytest.raises(ValueError, match="before"):
            flares.set_day(s, fid, date(2026, 11, 1), 2, [], None)
    with session_scope() as s:
        flare = flares.load_flare(s, fid)
        assert flares.peak(flare) == 5
        assert len(flares.flare_dates(flare, date(2026, 11, 5))) == 4
        with pytest.raises(ValueError, match="how bad"):
            flares.set_day(s, fid, date(2026, 11, 4), 0, [], None)  # no "none": it's over
        # Unrated days count the same as the last rated day before them.
        assert flares.severity_on(flare, date(2026, 11, 4)) == (2, False)
        assert flares.severity_on(flare, date(2026, 11, 6)) == (2, True)
        assert flares.severity_on(flare, date(2026, 11, 1)) is None
        # Marked over today: today if it was rated, otherwise yesterday.
        assert flares.default_end(flare, date(2026, 11, 4)) == date(2026, 11, 4)
        assert flares.default_end(flare, date(2026, 11, 7)) == date(2026, 11, 6)
        assert flares.default_end(flare, date(2026, 11, 2)) == date(2026, 11, 2)
        flares.end_flare(s, fid, date(2026, 11, 3))
    with session_scope() as s:
        flare = flares.load_flare(s, fid)
        assert flare.ended_on == date(2026, 11, 3) and len(flare.days) == 2
        with pytest.raises(ValueError, match="after the flare ended"):
            flares.set_day(s, fid, date(2026, 11, 4), 2, [], None)
        assert flares.active_flare(s) is None
        assert len(flares.flare_dates(flare, date(2026, 11, 20))) == 2
        # Moving the start later drops the days before it.
        flares.save_flare(
            s, fid, started_at=start + timedelta(days=1), tz="America/New_York", joints=[], note=""
        )
        assert [d.day for d in flares.load_flare(s, fid).days] == [date(2026, 11, 3)]
        flares.delete_flare(s, fid)
    with session_scope() as s:
        assert flares.list_flares(s) == []


# --------------------------------------------------------------------------- triggers


def test_food_factors_rate_the_windows(db):
    with session_scope() as s:
        liver = food(s, "Liver")
        lentils = food(s, "Lentils")
        beer = food(s, "Beer")
        cola = food(s, "Cola", sugar=10)
        profile(s, liver, 300, 300)
        profile(s, lentils, 80)
        profile(s, beer, 10, 0, 3.9)
        profile(s, cola, 0, sweet=True)
        entry(s, liver, 400, NOW - timedelta(hours=30))  # 1,200 mg animal
        entry(s, lentils, 300, NOW - timedelta(hours=5))  # 240 mg plant → 120 weighted
        entry(s, beer, 355, NOW - timedelta(hours=3))  # ~1 drink
        entry(s, beer, 355, NOW - timedelta(hours=30))  # outside the 24 h drink window
        entry(s, cola, 355, NOW - timedelta(hours=2))  # 35.5 g sweet sugar
        entry(s, None, 300, NOW - timedelta(hours=1), desc="Mystery soup")
        rep = triggers.report(s, NY, NOW)
    purines = rep.factor("purines")
    assert purines.value == pytest.approx(1200 + 240 + 71, abs=1)
    assert purines.level is Level.ELEVATED and "1 entry not estimated" in purines.detail
    alcohol = rep.factor("alcohol")
    assert alcohol.value == pytest.approx(355 * 0.039 / 14, abs=0.01)
    assert alcohol.level is Level.LOW  # just under one drink
    assert rep.factor("sweet").level is Level.ELEVATED
    assert rep.level is Level.HIGH  # two factors elevated
    assert rep.unestimated == 1 and rep.sources[0].description == "Liver"
    assert rep.factor("weight").level is None


def test_nothing_logged_is_unknown(db):
    with session_scope() as s:
        rep = triggers.report(s, NY, NOW)
    assert not rep.logged and rep.level is Level.LOW
    assert rep.factor("purines").level is None


def test_hard_exercise_is_elevated(db):
    with session_scope() as s:
        s.add(
            Activity(
                garmin_activity_id=1,
                activity_type="cycling",
                name="Century ride",
                start_at=NOW - timedelta(hours=20),
                duration_s=5 * 3600,
                kcal=3000,
            )
        )
        s.flush()
        f = triggers.exercise_factor(s, NY, NOW)
    assert f.level is Level.ELEVATED and "Century ride" in f.text


def test_lookback_compares_with_ordinary_days(db):
    start = datetime(2026, 11, 3, 3, 0, tzinfo=UTC)
    with session_scope() as s:
        shrimp = food(s, "Shrimp")
        rice = food(s, "Rice")
        profile(s, shrimp, 200, 200)
        profile(s, rice, 25)
        for k in range(1, 40):
            entry(s, rice, 300, start - timedelta(days=k, hours=6))
        entry(s, shrimp, 600, start - timedelta(hours=10))
        flare = flares.save_flare(
            s,
            None,
            started_at=start,
            tz="America/New_York",
            joints=["Big toe"],
            note="",
            severity=4,
        )
        lb = triggers.lookback(s, NY, flare, [flare])
    assert lb.samples == len(triggers.TYPICAL_DAYS)
    assert lb.typical["purines"] == pytest.approx(150)  # two rice portions in 48 h
    assert lb.report.factor("purines").value == pytest.approx(1200 + 75)
    assert lb.report.factor("purines").level is Level.ELEVATED


# --------------------------------------------------------------------------- web


@pytest.fixture
def app():
    from gwc.web.app import create_app

    return create_app()


def test_gout_page_and_today_card_render(app, db):
    from gwc.db.types import utcnow
    from gwc.web.pages import gout, today

    at = utcnow()
    with session_scope() as s:
        steak = food(s, "Steak")
        profile(s, steak, 120, 120)
        e = entry(s, steak, 300, at - timedelta(hours=2))
        entry(s, None, 300, at - timedelta(hours=1), desc="Pho")
        flare = flares.save_flare(
            s,
            None,
            started_at=at - timedelta(days=1),
            tz=str(NY),
            joints=["Big toe"],
            note="",
            severity=3,
        )
        past = flares.save_flare(
            s,
            None,
            started_at=at - timedelta(days=30),
            tz=str(NY),
            joints=["Ankle"],
            note="",
            severity=2,
        )
        flares.end_flare(s, past.id, flares.start_day(past) + timedelta(days=2))
        eid, fid = e.id, flare.id

    # Both rating dialogs spell out what each point feels like.
    assert str(gout.layout()).count("bedsheet") == 2

    panel, active, history = gout.render(0)
    assert any("Estimate now" in str(c) for c in panel)
    assert "Current flare" in str(active) and "It's over" in str(active)
    assert "Past flares" in str(history) and "Ankle" in str(history)

    assert gout.save_profile(1, eid, 100, 200, 0, False, 0)[2].startswith("Meat")
    assert gout.save_profile(1, eid, 400, 300, 0, False, 0)[0] is False
    with session_scope() as s:
        assert s.query(GoutProfile).filter_by(food_id=steak.id).one().source == "manual"

    key = {"flare": fid, "day": utcnow().astimezone(NY).date().isoformat()}
    assert gout.save_day(1, key, "4", [], "", 0)[0] is False

    card = today.render_day(None, 0)[19]
    text = str(card)
    assert "Gout outlook" in text and "how bad is it today" in text and "It's over" in text
    assert "Pushing up" in text and "Holding down · today" in text and "today-water" in text
    assert "'label': 'None'" not in text

    # Today's card rates whichever flare day is being viewed; unrated days say what
    # they're counted as.
    from gwc.web.components.gout_panels import today_card

    with session_scope() as s:
        flare = flares.load_flare(s, fid)
        first = flares.start_day(flare)
        later = first + timedelta(days=4)  # days 3 and on aren't rated
        text = str(today_card(None, flare, later, first + timedelta(days=2)))
        assert "how bad was it" in text and "like the day before" in text
        assert "It's over" not in text  # only offered on today
        assert "flare day" not in str(today_card(None, flare, later, first - timedelta(days=1)))
    active = str(gout.render(0)[1])
    assert "gout-day-sev" in active

    # Quick tips ride along with an active flare: open on the Gout page, folded on Today.
    assert "Quick tips for a flare" in active and "low-fat milk" in active.lower()
    assert "value='tips'" in active
    with session_scope() as s:
        flare = flares.load_flare(s, fid)
        text = str(today_card(None, flare, later, later))
        assert "Quick tips for a flare" in text and "red meat" in text.lower()
        assert "Quick tips" not in str(today_card(None, flare, later, None))
    with session_scope() as s:
        flares.end_flare(s, fid, flares.start_day(flares.load_flare(s, fid)))
    assert "Quick tips" not in str(gout.render(0)[1])


def test_moving_a_flare_start(db):
    start = datetime(2026, 11, 6, 0, 2, tzinfo=NY)
    kw = {"tz": "America/New_York", "joints": ["Ankle"], "note": ""}
    with session_scope() as s:
        fid = flares.save_flare(s, None, started_at=start, severity=3, **kw).id
        flares.set_day(s, fid, date(2026, 11, 8), 2, [], None)
    with session_scope() as s:
        # Two days earlier: the new first day takes day 1's rating unless one is given,
        # and the day in between counts the same.
        flares.save_flare(s, fid, started_at=start - timedelta(days=2), **kw)
        flare = flares.load_flare(s, fid)
        assert sorted((d.day.day, d.severity) for d in flare.days) == [(4, 3), (6, 3), (8, 2)]
        assert flares.severity_on(flare, date(2026, 11, 5)) == (3, True)
        assert flare.joints == ["Ankle"]
        flares.save_flare(s, fid, started_at=start - timedelta(days=3), severity=1, **kw)
        first = min(flares.load_flare(s, fid).days, key=lambda d: d.day)
        assert (first.day, first.severity) == (date(2026, 11, 3), 1)
    with session_scope() as s:
        # Later, onto an unrated day: it keeps the rating it was counted as.
        flares.save_flare(s, fid, started_at=start + timedelta(days=1), **kw)
        flare = flares.load_flare(s, fid)
        assert sorted((d.day.day, d.severity) for d in flare.days) == [(7, 3), (8, 2)]


def test_edit_dialog_asks_for_a_rating_only_when_moved_earlier():
    from gwc.web.pages import gout

    assert gout.show_first_day("2026-11-07", None) == ("flex", "How bad is it?")
    assert gout.show_first_day("2026-11-06", "2026-11-06")[0] == "none"
    assert gout.show_first_day("2026-11-07", "2026-11-06")[0] == "none"
    shown, label = gout.show_first_day("2026-11-05", "2026-11-06")
    assert shown == "flex" and "Thu Nov 5" in label and "Fri Nov 6" in label


def _pattern_ids(component) -> list[dict]:
    found, stack = [], [component]
    while stack:
        c = stack.pop()
        if isinstance(c, (list, tuple)):
            stack.extend(c)
        elif hasattr(c, "to_plotly_json"):
            if isinstance(getattr(c, "id", None), dict):
                found.append(c.id)
            stack.append(getattr(c, "children", None))
    return found


def _callback_patterns() -> dict[str, set]:
    from dash._callback import GLOBAL_CALLBACK_LIST

    patterns = {}
    for cb in GLOBAL_CALLBACK_LIST:
        for i in cb["inputs"]:
            if i["id"].startswith("{"):
                pid = json.loads(i["id"])
                patterns[pid["type"]] = set(pid)
    return patterns


def test_flare_controls_match_their_callbacks(app):
    """A pattern id only reaches its callback when the keys match exactly."""
    import json

    from dash._callback import GLOBAL_CALLBACK_LIST

    from gwc.web.components.gout_panels import today_card
    from gwc.web.pages import gout

    def ids(component) -> list[dict]:
        found, stack = [], [component]
        while stack:
            c = stack.pop()
            if isinstance(c, (list, tuple)):
                stack.extend(c)
            elif hasattr(c, "to_plotly_json"):
                if isinstance(getattr(c, "id", None), dict):
                    found.append(c.id)
                stack.append(getattr(c, "children", None))
        return found

    patterns = {}
    for cb in GLOBAL_CALLBACK_LIST:
        for i in cb["inputs"]:
            if i["id"].startswith("{"):
                pid = json.loads(i["id"])
                patterns[pid["type"]] = set(pid)

    flare = GoutFlare(id=1, started_at=datetime(2026, 11, 2, 21, tzinfo=NY), tz=str(NY), joints=[])
    flare.days = [GoutDay(day=date(2026, 11, 2), severity=3, medications=[])]
    rendered = ids(today_card(None, flare, date(2026, 11, 3), date(2026, 11, 3)))
    rendered += ids(gout._rate_row(flare, date(2026, 11, 3)))
    rendered += ids(gout._day_row(flare, date(2026, 11, 3)))
    seen = set()
    for cid in rendered:
        if cid["type"] in patterns:
            assert set(cid) == patterns[cid["type"]], cid
            seen.add(cid["type"])
    assert {"today-gout-sev", "today-gout-end", "gout-day-sev", "gout-day"} <= seen


# --------------------------------------------------------------------------- protection


def _drinks(s):
    """Yogurt (low-fat dairy), coffee and cola, with complete profiles."""
    yogurt = food(s, "Protein yogurt")
    coffee = food(s, "Coffee")
    cola = food(s, "Cola", sugar=10)
    profile(s, yogurt, 5, lowfat_dairy_g=100, fluid_ml=0, vitamin_c_mg=1)
    profile(s, coffee, 0, coffee_ml=100, fluid_ml=100)
    profile(s, cola, 0, sweet=True, fluid_ml=100)
    return yogurt, coffee, cola


def test_protection_counts_drinks_water_and_sweat(db):
    from gwc.gout import protection, water

    with session_scope() as s:
        yogurt, coffee, cola = _drinks(s)
        entry(s, yogurt, 240, NOW - timedelta(hours=1))  # one serving
        entry(s, coffee, 480, NOW - timedelta(hours=2))  # two cups
        entry(s, cola, 355, NOW - timedelta(hours=3))
        water.add_water(s, NOW - timedelta(minutes=30), 500)
        s.add(
            Activity(
                garmin_activity_id=7,
                activity_type="running",
                name="Run",
                start_at=NOW - timedelta(hours=4),
                duration_s=1800,
                kcal=400,
                water_ml=600,
            )
        )
        s.flush()
        p = protection.for_day(s, NY, date(2026, 11, 5))
    fluids = p.get("fluids")
    assert fluids.value == pytest.approx(480 + 355 + 500)
    assert fluids.goal == pytest.approx(2500 + 600) and p.sweat_ml == 600
    assert p.get("dairy").value == pytest.approx(1) and p.get("coffee").counts
    assert p.get("coffee").text == "2 cups" and p.get("cherries").share == 0
    # Fluids 1,335/3,100, dairy 1/2, coffee met, vitamin C ~0, cherries 0.
    assert p.score == pytest.approx((1335 / 3100 + 0.5 + 1 + 2.4 / 500 + 0) / 5, abs=0.01)
    assert p.gaps()[:2] == ["60 fl oz of fluids", "a cup of low-fat milk or yogurt"]


def test_coffee_never_counts_against_you(db):
    from gwc.gout import protection

    with session_scope() as s:
        p = protection.for_day(s, NY, date(2026, 11, 5))
    coffee = p.get("coffee")
    assert not coffee.counts and coffee.text == "None" and coffee.goal_text == "if you drink it"
    assert not p.logged and p.score == 0


def test_water_tap_adds_and_undoes(db):
    from gwc.gout import water

    with session_scope() as s:
        water.tap(s, NY, NOW - timedelta(hours=1), water.to_ml(8, "fl oz"))
        water.tap(s, NY, NOW, 500)
        water.tap(s, NY, NOW, 0)  # undo the 500
        rows = water.between(s, NOW - timedelta(days=1), NOW + timedelta(1))
        assert [round(w.ml) for w in rows] == [237]
        assert water.to_ml(1, "gallons") == pytest.approx(3785.4, abs=0.1)
        assert water.to_ml(2, "cups") == pytest.approx(473.2, abs=0.1)
        with pytest.raises(ValueError):
            water.add_water(s, NOW, 5000)
        with pytest.raises(ValueError):
            water.to_ml(1, "buckets")


def test_custom_water_dialog(app, db):
    from gwc.gout import water
    from gwc.web.components.gout_panels import add_custom_water, water_note

    assert water_note(12, "fl oz") == "About 355 ml (12 fl oz)"
    assert water_note(1, "L") == "About 1,000 ml (33.8 fl oz)"
    assert water_note(None, "fl oz") == ""
    assert add_custom_water(1.5, "cups") == ""
    assert add_custom_water(None, "fl oz") == "Enter an amount"
    assert "gallon" in add_custom_water(2, "gallons")
    with session_scope() as s:
        rows = water.between(s, NOW - timedelta(days=400), NOW + timedelta(days=400))
        assert [round(w.ml) for w in rows] == [355]


def test_old_profiles_get_protection_filled_in(db, monkeypatch):
    monkeypatch.setattr(estimate, "utcnow", lambda: NOW)
    with session_scope() as s:
        steak = food(s, "Steak")
        profiles.save_profile(  # from before the protective values: none set
            s,
            food_id=steak.id,
            purine_mg=120,
            animal_purine_mg=120,
            alcohol_g=0,
            sweet_drink=False,
            source="manual",
        )
        assert [i["key"] for i in estimate.pending(s, NOW)] == [f"food:{steak.id}"]

    def respond(req):
        item = json.loads(req.messages[0]["content"])["items"][0]
        row = {
            "key": item["key"],
            "purine_mg": 999,
            "animal_purine_mg": 999,
            "alcohol_g": 0,
            "sweet_drink": False,
            "note": "",
            **{k: 0 for k in profiles.PROTECT_KEYS},
            "vitamin_c_mg": 2,
        }
        return LLMResult(text="", data={"items": [row]})

    llm.set_backend_override(Backend(respond))
    assert estimate.estimate_pending() == 1
    with session_scope() as s:
        row = s.query(GoutProfile).one()
        assert row.purine_mg == 120 and row.source == "manual"  # kept
        assert row.vitamin_c_mg == 2 and row.fluid_ml == 0
        assert estimate.pending(s, NOW) == []


def test_correcting_purines_keeps_protection(db):
    with session_scope() as s:
        yogurt, _coffee, _cola = _drinks(s)
        e = entry(s, None, 200, NOW, desc="Yogurt parfait")
        profiles.save_profile(
            s,
            food_log_id=e.id,
            purine_mg=10,
            animal_purine_mg=0,
            alcohol_g=0,
            sweet_drink=False,
            source="ai",
            protect={"lowfat_dairy_g": 50, "fluid_ml": 0},
        )
        profiles.save_entry_override(
            s, e.id, purine_mg=30, animal_purine_mg=0, alcohol_g=0, sweet_drink=False
        )
        x = profiles.ProfileBook(s).exposure(e)
    assert x.purine_mg == pytest.approx(30) and x.lowfat_dairy_g == pytest.approx(100)


def test_report_load_and_lookback_protection(db):
    from gwc.gout import water

    with session_scope() as s:
        liver = food(s, "Liver")
        profile(s, liver, 300, 300)
        yogurt, _coffee, _cola = _drinks(s)
        entry(s, liver, 400, NOW - timedelta(hours=30))  # 1,200 weighted: elevated
        rep = triggers.report(s, NY, NOW)
        purines = rep.factor("purines")
        assert purines.short == "1,200 mg" and 0.5 < purines.load < 0.75
        assert rep.load == pytest.approx(purines.load)

        start = NOW + timedelta(hours=2)
        for k in range(4, 34):
            entry(s, yogurt, 480, start - timedelta(days=k, hours=3))
        water.add_water(s, start - timedelta(hours=5), 750)
        flare = flares.save_flare(
            s, None, started_at=start, tz=str(NY), joints=["Big toe"], note="", severity=3
        )
        lb = triggers.lookback(s, NY, flare, [flare])
    assert lb.protect["fluids"] == pytest.approx(750) and lb.protect["dairy"] == 0
    assert lb.protect_typical["dairy"] == pytest.approx(2)


def test_factor_calendar_tones(db):
    from gwc.gout.factor_days import factor_calendar

    with session_scope() as s:
        liver = food(s, "Liver")
        profile(s, liver, 300, 300)
        yogurt, _coffee, _cola = _drinks(s)
        entry(s, liver, 400, NOW)  # 1,200 mg in a day: high
        entry(s, yogurt, 480, NOW)  # two servings: met
        flares.save_flare(
            s, None, started_at=NOW + timedelta(days=1), tz=str(NY), joints=[], note="", severity=2
        )
        rows = {r.key: r for r in factor_calendar(s, NY, date(2026, 11, 4), date(2026, 11, 6))}
    assert [c.tone for c in rows["purines"].cells] == ["nodata", "high", "nodata"]
    assert [c.tone for c in rows["dairy"].cells] == ["nodata", "met", "nodata"]
    assert [c.tone for c in rows["flare"].cells] == ["none", "none", "flare"]
    assert rows["fluids"].cells[1].tone == "none"  # no drinks: short of the goal
    assert list(rows)[:2] == ["flare", "purines"] and "cherries" in rows


def test_gout_page_outlook_timeline_and_water(app, db):
    from gwc.db.types import utcnow
    from gwc.web.pages import gout, today

    at = utcnow()
    with session_scope() as s:
        steak = food(s, "Steak")
        beer = food(s, "Beer")
        profile(s, steak, 120, 120)
        profile(s, beer, 10, 0, 3.9, fluid_ml=0)
        yogurt, coffee, _cola = _drinks(s)
        for f, grams, hours in (
            (steak, 300, 30),
            (beer, 355, 3),
            (yogurt, 240, 2),
            (coffee, 240, 1),
        ):
            entry(s, f, grams, at - timedelta(hours=hours))

    panel = gout.render(0)[0]
    text = str(panel)
    assert "Right now" in text and "Pushing up" in text and "Last 48 hours" in text
    assert "gout-mark" in text and "Steak" in text and "low-fat dairy" in text

    patterns = _callback_patterns()
    kinds = {"gout-mark", "gout-water", "gout-water-custom"}
    marks = [i for i in _pattern_ids(panel) if i["type"] in kinds]
    assert {i["type"] for i in marks} == kinds and "+32 oz" in text and "Custom…" in text
    assert all(set(i) == patterns[i["type"]] for i in marks)
    keys = [json.dumps(i, sort_keys=True) for i in _pattern_ids(panel)]
    assert len(keys) == len(set(keys))  # a beer is both purines and alcohol: unique ids

    with session_scope() as s:
        from gwc.gout import water

        water.tap(s, NY, at, 250)
    assert "Undo" in str(gout.render(0)[0])
    card = str(today.render_day(None, 0)[19])
    assert "8 fl oz logged as water" in card and "today-water" in card


def test_goals_save_clamps_and_zero_means_no_goal(app, db):
    from gwc.analysis.units import set_fluid_unit
    from gwc.gout import protection
    from gwc.web.pages import settings

    set_fluid_unit("ml")  # the goal box is then in litres
    out = settings.save_gout_goals(1, 3, 0, 9000, "")
    assert out == ("Saved.", 3.0, 0.0, 2000.0, 0.0)
    assert settings.load_gout_goals(0) == (3.0, "Fluids (L)", 0.25, 6, 0.0, 2000.0, 0.0)
    with session_scope() as s:
        yogurt, _coffee, _cola = _drinks(s)
        entry(s, yogurt, 240, NOW - timedelta(hours=1))
        p = protection.for_day(s, NY, date(2026, 11, 5))
    dairy, cherries = p.get("dairy"), p.get("cherries")
    # No goal: counts once you have some, never against you.
    assert dairy.goal is None and dairy.counts and dairy.met
    assert dairy.goal_text == "no goal set" and not cherries.counts
    assert p.get("fluids").goal == 3000 and p.get("vitamin_c").goal == 2000
    assert not any("dairy" in g or "cherries" in g for g in p.gaps())


def test_dialog_edits_protection_per_portion(app, db):
    from gwc.analysis.units import set_fluid_unit
    from gwc.web.pages import gout

    set_fluid_unit("ml")

    with session_scope() as s:
        juice = food(s, "Tart cherry juice")
        profile(s, juice, 5, sweet=True, fluid_ml=100)
        e = entry(s, juice, 200, NOW)
        pending = entry(s, None, 300, NOW, desc="Mystery stew")
        ids = e.id, pending.id, juice.id
    # 200 ml fluids, half a cup of dairy, no coffee, 2 servings of cherries, 30 mg C.
    out = gout.save_profile(1, ids[0], 10, 0, 0, True, 200, 0.5, None, 2, 30, 0)
    assert out == (False, 1, "")
    with session_scope() as s:
        x = profiles.ProfileBook(s).exposure(s.get(FoodLog, ids[0]))
        row = s.query(GoutProfile).filter_by(food_id=ids[2]).one()
        assert row.source == "manual"  # saved to the library food
    assert x.fluid_ml == pytest.approx(200) and x.lowfat_dairy_g == pytest.approx(120)
    assert x.cherry_servings == pytest.approx(2) and x.vitamin_c_mg == pytest.approx(30)
    assert x.purine_mg == pytest.approx(10) and x.coffee_ml == 0
    # More fluid than the portion weighs is refused.
    assert "Fluids" in gout.save_profile(1, ids[0], 10, 0, 0, True, 900, 0, 0, 0, 0, 0)[2]
    # All protective boxes blank: purines save, protection stays for Claude to estimate.
    gout.save_profile(1, ids[1], 40, 20, 0, False, None, None, None, None, None, 0)
    with session_scope() as s:
        assert [i["key"] for i in estimate.pending(s, NOW)] == [f"entry:{ids[1]}"]


def test_fluids_in_fl_oz_by_default(app, db):
    from gwc.analysis.units import set_fluid_unit
    from gwc.gout import protection
    from gwc.web.pages import gout, settings

    set_fluid_unit("bogus")  # falls back to fl oz
    with session_scope() as s:
        _yogurt, coffee, _cola = _drinks(s)
        entry(s, coffee, 355, NOW - timedelta(hours=1))  # 12 fl oz
        e = entry(s, coffee, 240, NOW - timedelta(hours=2))
        entry_id = e.id
        p = protection.for_day(s, NY, date(2026, 11, 5))
    fluids = p.get("fluids")
    assert fluids.text == "20 fl oz" and fluids.goal_text == "goal 85 fl oz"
    assert p.gaps()[0] == "64 fl oz of fluids"
    # Settings: the fluid goal box is in fl oz; 64 fl oz saves as 1,893 ml.
    assert settings.load_gout_goals(0)[:4] == (85, "Fluids (fl oz)", 4, 200)
    settings.save_gout_goals(1, 64, 2, 500, 1)
    with session_scope() as s:
        assert protection.Goals.load(s).fluid_ml == pytest.approx(1892.7, abs=0.1)
    # The dialog's fluids box is fl oz too: 6 fl oz of a 240 g portion.
    assert gout.save_profile(1, entry_id, 0, 0, 0, False, 6, 0, 1, 0, 0, 0)[2] == ""
    with session_scope() as s:
        x = profiles.ProfileBook(s).exposure(s.get(FoodLog, entry_id))
    assert x.fluid_ml == pytest.approx(177.4, abs=0.1)


def test_fluids_in_ml_when_chosen(app, db):
    from gwc.analysis.units import fmt_fluid, set_fluid_unit
    from gwc.gout import protection

    set_fluid_unit("ml")
    assert fmt_fluid(355) == "355 ml" and fmt_fluid(2500) == "2.5 L"
    with session_scope() as s:
        p = protection.for_day(s, NY, date(2026, 11, 5))
    assert p.get("fluids").goal_text == "goal 2.5 L" and p.gaps()[0] == "2.5 L of fluids"
