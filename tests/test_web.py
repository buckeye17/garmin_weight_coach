from types import SimpleNamespace as NS

import dash
import pytest

from gwc.web.app import create_app
from gwc.web.nav import NAV_ITEMS, is_active


@pytest.fixture(scope="module")
def app():
    return create_app()


def test_every_nav_item_has_a_page(app):
    paths = {page["path"] for page in dash.page_registry.values()}
    assert {item.href for item in NAV_ITEMS} <= paths


def test_page_layouts_render(app):
    for page in dash.page_registry.values():
        layout = page["layout"]
        component = layout() if callable(layout) else layout
        assert component is not None, page["path"]


@pytest.mark.parametrize("path", [item.href for item in NAV_ITEMS])
def test_routes_serve_html(app, path):
    resp = app.server.test_client().get(path)
    assert resp.status_code == 200
    assert b"Weight Coach" in resp.data


def test_dash_layout_endpoint(app):
    resp = app.server.test_client().get("/_dash-layout")
    assert resp.status_code == 200
    assert b"MantineProvider" in resp.data


@pytest.mark.parametrize(
    ("href", "pathname", "expected"),
    [
        ("/", "/", True),
        ("/", "", True),
        ("/", None, True),
        ("/", "/log", False),
        ("/log", "/log", True),
        ("/log", "/log/", True),
        ("/library", "/library/12", True),
        ("/library", "/librarything", False),
    ],
)
def test_is_active(href, pathname, expected):
    assert is_active(href, pathname) is expected


def test_bottom_nav_highlight():
    from gwc.web.layout import _highlight_bottom_nav

    ids = [{"type": "bottom-nav", "href": i.href} for i in NAV_ITEMS if i.bar_min_width is not None]
    colors = _highlight_bottom_nav("/ask", ids)
    assert [i["href"] for i, c in zip(ids, colors, strict=True) if c == "brand"] == ["/ask"]


def test_more_menu_never_empty():
    # "More" is always in the bar, so at least one item must live only in its menu.
    assert any(i.bar_min_width is None for i in NAV_ITEMS)


def test_settings_refresh_without_garmin(app):
    from gwc.db.migrate import upgrade
    from gwc.web.pages import settings

    upgrade()
    out = settings.refresh(None, 0)
    assert len(out) == 21
    badge_text, _color, conn_text, creds_display, connect_label, connect_disabled = out[:6]
    assert badge_text == "Not connected"
    assert creds_display == "block"  # no credentials in the test environment
    assert connect_label == "Connect" and connect_disabled is True
    sync_disabled, hint = out[7], out[8]
    assert sync_disabled is True
    assert hint == "Connect Garmin first"


def test_header_badge_without_garmin(app):
    from gwc.db.migrate import upgrade
    from gwc.web.layout import _update_sync_badge

    upgrade()
    assert _update_sync_badge(None, "/") == ("Garmin: not connected", "gray")


def test_serve_warns_when_garmin_disconnected(caplog):
    import logging

    from gwc.cli import _warn_if_garmin_disconnected

    with caplog.at_level(logging.WARNING, logger="gwc"):
        _warn_if_garmin_disconnected("127.0.0.1", 8060)
    assert "http://127.0.0.1:8060/settings" in caplog.text


@pytest.fixture
def seeded(app, isolated_settings):
    from datetime import UTC, datetime, timedelta

    from gwc.analysis.food_day import current_food_day
    from gwc.db.migrate import upgrade
    from gwc.db.models import Activity, BodyComp, DailySummary, FoodLog, LogSource, Sleep
    from gwc.db.session import session_scope
    from gwc.db.types import utcnow

    upgrade()
    tz = isolated_settings.tz
    with session_scope() as s:
        today = current_food_day(s, tz, utcnow())
        for i in range(21, 0, -1):
            d = today - timedelta(days=i)
            noon = datetime(d.year, d.month, d.day, 12, tzinfo=tz).astimezone(UTC)
            s.add(
                DailySummary(
                    calendar_date=d,
                    total_kcal=3100,
                    resting_kcal=2300,
                    steps=9000,
                    is_provisional=i == 1,
                )
            )
            s.add(BodyComp(measured_at=noon, weight_kg=120 - 0.05 * (21 - i), body_fat_pct=30))
            s.add(
                Sleep(
                    calendar_date=d,
                    start_at=noon - timedelta(hours=8),
                    end_at=noon - timedelta(hours=1),
                    duration_s=7 * 3600,
                )
            )
            if i % 3:
                s.add(
                    FoodLog(
                        eaten_at=noon + timedelta(hours=2),
                        tz=str(tz),
                        description="x",
                        grams=100,
                        kcal=2600,
                        source=LogSource.CUSTOM,
                    )
                )
        s.add(
            Activity(
                garmin_activity_id=1,
                activity_type="walking",
                start_at=utcnow() - timedelta(days=2),
                duration_s=1800,
                kcal=200,
            )
        )


def test_analysis_callbacks_render(seeded):
    import plotly.graph_objects as go

    from gwc.web.pages import projection, settings, today, trends

    out = projection.render("light")
    fig = out[9]
    assert isinstance(fig, go.Figure)
    names = {t.name for t in fig.data if t.name}
    assert {"Trend", "At your target", "As eaten · Garmin burn"} <= names
    assert out[11] and out[12]  # burn estimates, last 7 days

    for key in ("30", "all"):
        figs = trends.render(key, "dark")
        assert all(isinstance(f, go.Figure) and f.data for f in figs[:5])

    label, _goal, summary, placeholders = settings.load_plan()
    assert label.endswith("(lb)") and summary
    assert all(p.startswith("Suggested") for p in placeholders)

    rendered = today.render_day(None, 0)
    assert "kcal" in rendered[4]  # where the calorie target came from
    assert rendered[5] == "block"  # no goal set → maintenance hint
    assert "Purines" in str(rendered[12]) and "0 mg" in str(rendered[12])  # none estimated


def test_only_past_entries_can_be_logged_for_today(seeded):
    from datetime import timedelta

    from gwc.analysis.food_day import current_food_day
    from gwc.db.models import FoodLog, LogSource
    from gwc.db.session import session_scope
    from gwc.db.types import utcnow
    from gwc.web.components.common import tz
    from gwc.web.pages import today

    with session_scope() as s:
        current = current_food_day(s, tz(), utcnow())
        s.add(
            FoodLog(
                eaten_at=utcnow(),
                tz=str(tz()),
                description="y",
                grams=100,
                kcal=100,
                source=LogSource.CUSTOM,
            )
        )
    yesterday = (current - timedelta(days=1)).isoformat()  # i=1 in `seeded` has an entry
    past, now_ = today.render_day(yesterday, 0), today.render_day(None, 0)
    assert "entry-repeat" in str(past[8]) and "+ to log today" in past[18]
    assert "entry-row" in str(now_[8]) and "entry-repeat" not in str(now_[8])


def test_today_entries_show_their_purines(seeded):
    from gwc.db.models import FoodLog, LogSource
    from gwc.db.session import session_scope
    from gwc.db.types import utcnow
    from gwc.gout.profiles import save_profile
    from gwc.web.components.common import tz
    from gwc.web.pages import today

    with session_scope() as s:
        entry = dict(tz=str(tz()), eaten_at=utcnow(), kcal=300, source=LogSource.CUSTOM)
        steak = FoodLog(description="Steak", grams=200, **entry)
        toast = FoodLog(description="Toast", grams=50, **entry)
        s.add_all([steak, toast])
        s.flush()
        save_profile(
            s,
            food_log_id=steak.id,
            purine_mg=120,
            animal_purine_mg=120,
            alcohol_g=0,
            sweet_drink=False,
            source="manual",
        )
    out = today.render_day(None, 0)
    rows = str(out[8]).replace("\\xa0", " ")  # non-breaking spaces, as repr shows them
    # 120 mg per 100 g × 200 g, matching the day's total up top.
    assert "240 mg purines" in rows and "P 0 · C 0 · F 0" in rows
    assert "240 mg" in str(out[12])
    assert "purines not estimated yet" in rows


def test_today_marks_rough_guesses(seeded, monkeypatch):
    from gwc.db.models import FoodLog, LogSource
    from gwc.db.session import session_scope
    from gwc.db.types import utcnow
    from gwc.web.components import describe
    from gwc.web.components.common import to_picker, tz
    from gwc.web.pages import today

    at = utcnow()
    with session_scope() as s:
        entry = FoodLog(
            eaten_at=at,
            tz=str(tz()),
            description="Potluck plate",
            grams=500,
            kcal=1400,
            source=LogSource.AI,
        )
        s.add(entry)
        s.flush()
        entry_id = entry.id
    plain = today.render_day(None, 0)
    assert "~1,400" not in str(plain[8]) and "±" not in str(plain[12])

    monkeypatch.setattr(today, "ctx", type("Ctx", (), {"triggered_id": "edit-save"})())
    day, clock = to_picker(at)

    def save(sure):
        today.save_edit(1, None, entry_id, "500", "g", day, clock, "auto", "", sure, 0)

    save("rough")
    marked = today.render_day(None, 0)
    assert "~1,400" in str(marked[8]) and "Rough guess" in str(marked[8])
    assert "± 420 kcal" in str(marked[12])
    save("normal")
    assert "±" not in str(today.render_day(None, 0)[12])

    # Only where something gets logged does a review card ask.
    data, _when, _rest = _review_data()
    for mode, asks in (("log", True), ("ask", True), ("library", False), ("recipe", False)):
        assert ("ai-certainty" in str(describe.render_review(data, {}, mode, None)[0])) is asks


def test_today_sick_switch_and_note(seeded):
    from datetime import timedelta

    from gwc.analysis.food_day import current_food_day
    from gwc.db.session import session_scope
    from gwc.db.types import utcnow
    from gwc.nutrition import log
    from gwc.web.components.common import tz
    from gwc.web.pages import today

    with session_scope() as s:
        current = current_food_day(s, tz(), utcnow())
        log.set_sick(s, current - timedelta(days=2), True)
    two_ago = (current - timedelta(days=2)).isoformat()
    sick_day, well = today.render_day(two_ago, 0), today.render_day(None, 0)
    assert sick_day[-2] is True and "until you feel normal" in sick_day[-1]
    assert well[-2] is False and well[-1] is None


def test_analysis_callbacks_render_empty(app, isolated_settings):
    from gwc.db.migrate import upgrade
    from gwc.web.pages import projection, trends

    upgrade()
    out = projection.render(None)
    assert out[1] == "—" and out[10] is None
    out = trends.render("90", None)
    assert len(out) == 8
    assert "Before your flares" in str(out[-1]) and "gwc-cal-cell" in str(out[-1])


def test_log_library_sort(app, isolated_settings):
    from gwc.db.migrate import upgrade
    from gwc.db.session import session_scope
    from gwc.nutrition import foods
    from gwc.web.components.log_modal import ALL_CATEGORIES
    from gwc.web.pages import log

    upgrade()
    with session_scope() as s:
        foods.save_custom_food(
            s,
            food_id=None,
            name="Chicken",
            brand=None,
            per100={"kcal": 165, "protein_g": 31},
            servings=[("1 breast", 200)],
        )

    def listed(sort):
        rows, _chips, _cat = log.list_mine("", sort, ALL_CATEGORIES, "library", 0, 0, 0)
        return str(rows)

    assert "62 g" in listed("most_protein")
    assert "330 kcal" in listed("fewest_kcal")
    assert "18.8 g/100 kcal" in listed("protein_per_kcal")
    assert "0×" in listed("most_used")
    assert "Badge" not in listed("recent")
    assert "Badge" not in listed("no-such-sort")  # e.g. a stale persisted value


def test_coach_callbacks(app, isolated_settings):
    from datetime import date

    from gwc.coach import llm
    from gwc.coach.llm import LLMResult
    from gwc.db.migrate import upgrade
    from gwc.db.models import CoachConversation, CoachMessage, CoachSummary
    from gwc.db.session import session_scope
    from gwc.web.components import coach_settings
    from gwc.web.pages import coach

    upgrade()
    data, value, bubbles, suggestions = coach.render_chat(None, 0)
    assert data == [] and value is None and suggestions == "flex"

    with session_scope() as s:
        conv = CoachConversation(title="Hi")
        s.add(conv)
        s.flush()
        s.add(CoachMessage(conversation_id=conv.id, role="user", content="Hi"))
        s.add(CoachMessage(conversation_id=conv.id, role="assistant", content="**Hello**"))
        s.add(CoachSummary(week_start=date(2026, 10, 12), content="Good week"))
        conv_id = conv.id
    data, value, bubbles, suggestions = coach.render_chat(conv_id, 1)
    assert value == str(conv_id) and len(bubbles) == 2 and suggestions == "none"
    accordion, schedule = coach.render_summaries(0)
    assert "Monday" in schedule and accordion.value == "2026-10-12"

    loaded = coach_settings.load_coach(0)
    assert loaded[0] == "subscription" and loaded[1] == ["opus", "opus", "opus"]
    assert coach_settings.show_custom(["opus", "custom", "haiku"]) == ["none", "block", "none"]
    bad = coach_settings.save_coach(
        1,
        "subscription",
        ["opus", "custom", "opus"],
        ["", " ", ""],
        ["low", "medium", "high"],
        "",
        True,
        "2",
    )
    assert "Enter a model ID" in bad.children
    ok = coach_settings.save_coach(
        1,
        "subscription",
        ["sonnet", "custom", "opus"],
        ["", "claude-haiku-5-5", ""],
        ["low", "medium", "high"],
        "haiku",
        True,
        "2",
    )
    assert ok.children == "Saved."
    loaded = coach_settings.load_coach(0)
    assert loaded[1] == ["sonnet", "custom", "opus"] and loaded[2][1] == "claude-haiku-5-5"
    assert loaded[4] == "haiku" and loaded[6] == "2"

    llm.set_backend_override(
        type("B", (), {"run": lambda self, req: LLMResult(text="OK", model="m")})()
    )
    assert coach_settings.test_coach(1).title == "Connected"


def _review_data():
    from datetime import UTC, datetime

    per100 = {
        "kcal": 200,
        "protein_g": 10,
        "carbs_g": 20,
        "fat_g": 5,
        "fiber_g": 1,
        "sugar_g": 2,
        "sodium_mg": 100,
    }
    when = datetime(2026, 10, 20, 12, tzinfo=UTC).isoformat()
    base = {
        "origin": "parse",
        "description": "thing",
        "amount_label": "1 bowl",
        "eaten_at": when,
        "food_id": None,
        "hit": None,
        "error": None,
    }
    rest = {
        "chain": "Chipotle",
        "item": "Chicken Burrito Bowl, no cheese",
        "source_kind": "official",
        "source_url": "https://www.chipotle.com/nutrition-calculator",
        "serving_label": "1 bowl",
        "serving_grams": 500,
    }
    return (
        {
            "items": [
                {
                    **base,
                    "key": 0,
                    "source": "usda",
                    "name": "Rice",
                    "grams": 300,
                    "per100": per100,
                },
                {
                    **base,
                    "key": 1,
                    "source": "estimate",
                    "name": "Stew",
                    "grams": 300,
                    "per100": per100,
                    "editable": True,
                },
                {
                    **base,
                    "key": 2,
                    "source": "estimate",
                    "name": "Mystery Wrap",
                    "grams": 0,
                    "per100": None,
                    "editable": True,
                    "restaurant": {**rest, "item": "Mystery Wrap", "source_kind": "not_found"},
                },
                {
                    **base,
                    "key": 3,
                    "source": "restaurant",
                    "name": rest["item"],
                    "grams": 500,
                    "per100": per100,
                    "restaurant": rest,
                },
                {**base, "key": 4, "source": "usda", "name": "?", "grams": 10, "error": "Bad id."},
            ],
            "message": "Check the stew portion.",
        },
        when,
        rest,
    )


def _review_inputs(grams, included, saves, counts, nuts):
    """Values and ids for the review cards, in describe.REVIEW_VALUES order."""
    keys = ("kcal", "protein_g", "carbs_g", "fat_g", "fiber_g", "sugar_g", "sodium_mg")
    ids = [
        [{"type": "ai-grams", "index": i} for i in (0, 3)],
        [{"type": "ai-include", "index": i} for i in range(5)],
        [{"type": "ai-save-row", "index": i} for i in range(4)],
        [{"type": "ai-count", "index": i} for i in (1, 2)],
        [{"type": "ai-nut", "index": i, "key": k} for i in (1, 2) for k in keys],
        [{"type": "ai-certainty", "index": i} for i in range(4)],
    ]
    sure = ["normal", "rough", "normal", "normal"]  # the stew is a guess
    return [grams, included, saves, counts, nuts, sure], ids


def test_ai_review_callbacks(app, isolated_settings, monkeypatch):
    from datetime import datetime

    from gwc.db.migrate import upgrade
    from gwc.db.models import Food, FoodLog
    from gwc.db.session import session_scope
    from gwc.nutrition import log
    from gwc.web.components import describe
    from gwc.web.components.common import from_picker, to_picker

    upgrade()
    data, when, rest = _review_data()
    review, display, when_display, day, clock, first, today = describe.render_review(
        data, {}, "log", None
    )
    assert display == "flex" and len(review) == 6  # message + 5 cards
    assert when_display == "block" and today is describe.no_update
    assert (day, clock) == to_picker(datetime.fromisoformat(when)) and first == when
    assert "chipotle.com" in str(review[4])  # the source link
    assert "Add to library" in str(review[1]) and "Add to library" not in str(review[5])
    # Adding a row later leaves the picker where the user put it.
    assert describe.render_review(data, {}, "log", first)[3] is describe.no_update

    # Stew keeps Claude's estimate (600 kcal for 300 g), eaten by half; the wrap is typed in.
    nuts = [600, 30, 60, 15, 3, 6, 300] + [450, 20, 50, 18, 4, 3, 900]
    included = [True, True, True, True, False]
    saves = [False, False, True, True]  # add the wrap and the bowl to the library
    values, ids = _review_inputs([150, 500], included, saves, ["1/2", "1"], nuts)
    lines, total, label, disabled, save_label, save_disabled, effect, edits = (
        describe.update_totals(*values, *ids, data, None)
    )
    assert lines[0].startswith("300 kcal") and lines[1].startswith("1,000 kcal")
    # ± 30% of the stew's 300.
    assert total == "2,050 ± 90 kcal total" and label == "Log 4 items" and not disabled
    assert save_label == "Save 4 to library" and effect is None
    assert edits["1"] == {
        "include": True,
        "save": False,
        "count": "1/2",
        "certainty": "rough",
        "nuts": dict(zip(describe.NUTRIENT_KEYS, map(float, nuts[:7]), strict=True)),
    }
    none = [False] * 5
    values_none, _ = _review_inputs([150, 500], none, saves, ["1/2", "1"], nuts)
    assert describe.update_totals(*values_none, *ids, data, None)[3]
    # Re-rendered cards keep what was entered.
    rerendered = describe.render_review(data, edits, "log", first)[0]
    assert "1/2" in str(rerendered[2])

    monkeypatch.setattr(describe, "ctx", type("Ctx", (), {"triggered_id": "ai-confirm"})())
    # Logged at the time picked in the review, not the time Claude read.
    out = describe.finish(1, None, None, *values, *ids, data, "log", "2026-10-18", "07:45", 0)
    assert out[0] is None and out[1] == {} and out[2] == "" and out[3] is None
    assert out[4] == ["Logged 4 items. Added 2 to your library."] and out[6] == 1
    with session_scope() as s:
        logged = {r.description: r for r in s.query(FoodLog)}
        assert logged["Rice"].grams == 150 and logged["Rice"].kcal == 300
        assert logged["Rice"].food_id is None  # not ticked: a one-off
        picked = from_picker("2026-10-18", "07:45")
        assert all(r.eaten_at == picked for r in logged.values())
        stew = logged["Stew"]
        assert stew.certainty == "rough" and logged["Rice"].certainty is None
        assert stew.kcal == 300 and stew.grams == 150 and stew.food_id is None
        assert stew.unit_label == "1/2 × 1 bowl (150 g)"
        assert logged["Mystery Wrap"].kcal == pytest.approx(450)
        assert logged[rest["item"]].kcal == pytest.approx(1000)
        saved = {f.name: f for f in s.query(Food).filter(Food.brand == "Chipotle")}
        assert set(saved) == {rest["item"], "Mystery Wrap"}
        assert saved[rest["item"]].source_url == rest["source_url"]
        assert s.query(Food).count() == 2

        # Later, from Today: the one-off stew joins the library at its whole-bowl serving.
        food = log.save_entry_as_food(s, stew.id)
        assert stew.food_id == food.id and food.name == "Stew"
        assert [(sv.label, sv.grams) for sv in food.servings] == [("1 bowl", 300)]
        assert food.kcal == pytest.approx(200)
        assert log.entry_unit(s, stew) == (0.5, f"serving:{food.servings[0].id}")

    monkeypatch.setattr(describe, "ctx", type("Ctx", (), {"triggered_id": "ai-discard"})())
    assert describe.finish(None, None, 1, *values, *ids, data, "log", None, None, 0)[:2] == (
        None,
        {},
    )


def test_ai_ask_preview_save_then_log(app, isolated_settings, monkeypatch):
    from gwc.db.migrate import upgrade
    from gwc.db.models import Food, FoodLog
    from gwc.db.session import session_scope
    from gwc.web.components import describe

    upgrade()
    full, _when, rest = _review_data()
    data = {"items": [full["items"][3]], "message": None}  # just the Chipotle bowl
    *_, today = describe.render_review(data, {}, "ask", None)
    assert today["so_far"]["kcal"] == 0

    values = [[400], [True], [], [], [], ["rough"]]
    ids = [
        [{"type": "ai-grams", "index": 3}],
        [{"type": "ai-include", "index": 3}],
        [],
        [],
        [],
        [{"type": "ai-certainty", "index": 3}],
    ]
    *_, effect, _edits = describe.update_totals(*values, *ids, data, today)
    assert "Adds 800 kcal to the 0 you've logged today" in str(effect)

    monkeypatch.setattr(describe, "ctx", type("Ctx", (), {"triggered_id": "ai-save"})())
    out = describe.finish(None, 1, None, *values, *ids, data, "ask", None, None, 0)
    (row,) = out[0]["items"]
    assert row["source"] == "my_food" and row["food_id"] and row["grams"] == 400
    assert out[4].startswith(f"Saved 1 food to your library: {rest['item']}.")
    assert out[6] is describe.no_update  # still in the review, not logged

    monkeypatch.setattr(describe, "ctx", type("Ctx", (), {"triggered_id": "ai-confirm"})())
    out = describe.finish(1, None, None, *values, *ids, out[0], "ask", None, None, 0)
    assert out[4][0] == "Logged 1 item. "
    with session_scope() as s:
        (entry,) = s.query(FoodLog).all()
        assert entry.food_id == row["food_id"] and entry.kcal == pytest.approx(800)
        assert entry.certainty == "rough"  # kept after saving it to the library
        assert s.query(Food).count() == 1


def test_library_recipe_from_a_description(app, isolated_settings, monkeypatch):
    from gwc.db.migrate import upgrade
    from gwc.db.models import Food, FoodSource
    from gwc.db.session import session_scope
    from gwc.web.components import describe
    from gwc.web.pages import library

    upgrade()
    # The list is the page; Add food / Add recipe swap it for the add view.
    monkeypatch.setattr(library, "ctx", type("Ctx", (), {"triggered_id": "new-recipe"})())
    assert library.change_view(None, 1, None) == library.VIEW_RECIPE
    monkeypatch.setattr(library, "ctx", type("Ctx", (), {"triggered_id": "add-back"})())
    assert library.change_view(1, 1, 1) == library.VIEW_LIST
    header, listing, add, title, _text, by_hand, mode, _ph, help_text, go, save, build = (
        library.show_view(library.VIEW_RECIPE)
    )
    assert (header, listing, add) == ("none", "none", "flex")
    assert title == "Add a recipe" and by_hand == "Build by hand"
    assert mode == "recipe" and go == "Itemize" and "whole batch" in help_text
    assert (save, build) == ("none", "block")
    assert library.show_view(library.VIEW_FOOD)[6] == "library"
    assert library.show_view(library.VIEW_LIST)[:3] == ("block", "block", "none")
    # By hand opens the editor for what's being added, and only that one.
    monkeypatch.setattr(library, "ctx", type("Ctx", (), {"triggered_id": "add-by-hand"})())
    assert library.open_recipe_editor(1, [], library.VIEW_RECIPE)[0] is True
    with pytest.raises(library.PreventUpdate):
        library.open_food_editor(1, [], library.VIEW_RECIPE)
    assert library.open_food_editor(1, [], library.VIEW_FOOD)[0] is True

    data, _when, _rest = _review_data()
    data = {**data, "items": data["items"][:2]}  # rice (300 g) and a stew estimate
    values = [[150], [True, True], [], ["2"], [600, 30, 60, 15, 3, 6, 300], []]
    ids = [
        [{"type": "ai-grams", "index": 0}],
        [{"type": "ai-include", "index": i} for i in (0, 1)],
        [],
        [{"type": "ai-count", "index": 1}],
        [{"type": "ai-nut", "index": 1, "key": k} for k in describe.NUTRIENT_KEYS],
        [],  # ingredients aren't marked rough
    ]
    text = "Beef stew: rice and a bowl of stew. Serves 4."

    def editor(out):
        return dict(zip(library.EDITOR_FIELDS, out[2:], strict=True))

    out = library.build_recipe(1, *values, *ids, data, text)
    swapped, error = out[:2]
    fields = editor(out)
    assert error is None
    assert fields[("re-modal", "opened")] and fields[("re-name", "value")] == "Beef stew"
    assert fields[("re-servings", "value")] == 4
    assert fields[("re-source", "data")] == library.DESCRIBED
    rice, stew = fields[("re-items", "data")]
    assert (rice["name"], rice["grams"], rice["label"]) == ("Rice", 150, "150 g")  # changed
    assert (stew["grams"], stew["label"]) == (600, "2 × 1 bowl (600 g)")
    assert all(r["source"] == "my_food" for r in swapped["items"])
    with session_scope() as s:
        assert s.query(Food).count() == 2  # the ingredients joined the library

    # Building again reuses those foods.
    values2 = [[150, 600], [True, True], [], [], [], []]
    ids2 = [
        [{"type": "ai-grams", "index": i} for i in (0, 1)],
        [{"type": "ai-include", "index": i} for i in (0, 1)],
        [],
        [],
        [],
        [],
    ]
    again = editor(library.build_recipe(1, *values2, *ids2, swapped, text))
    assert [i["food_id"] for i in again[("re-items", "data")]] == [rice["food_id"], stew["food_id"]]
    with session_scope() as s:
        assert s.query(Food).count() == 2

    nothing = [[150], [False, False], [], ["2"], values[4], []]
    assert library.build_recipe(1, *nothing, *ids, data, text)[1] is not None

    # Saving the described recipe empties the panel and shows the list.
    monkeypatch.setattr(library, "ctx", type("Ctx", (), {"triggered_id": "re-save"})())
    items = fields[("re-items", "data")]
    out = library.save_recipe(1, None, None, "Beef stew", [], items, None, 4, 0, library.DESCRIBED)
    assert out[0] is False and out[4:] == (None, {}, "", None, library.VIEW_LIST, None)
    out = library.save_recipe(1, None, None, "Plain", [], items, None, None, 0, None)
    assert out[4:] == (library.no_update,) * 4 + (library.VIEW_LIST, library.no_update)
    with session_scope() as s:
        recipe = s.query(Food).filter(Food.name == "Beef stew").one()
        assert recipe.source is FoodSource.RECIPE and len(recipe.recipe_items) == 2
        assert recipe.servings[0].grams == pytest.approx(750 / 4)


def test_library_rows_share_one_actions_menu(app):
    from gwc.db.models import Food, FoodSource
    from gwc.web.components.log_modal import ALL_CATEGORIES, category_chips
    from gwc.web.pages import library

    def menu_ids(source):
        row = library._food_row(Food(id=7, name="Oats", source=source, is_favorite=False))
        text = str(row)
        return [t for t in ("food-edit", "food-remove") if t in text], "Actions for Oats" in text

    assert menu_ids(FoodSource.CUSTOM) == (["food-edit", "food-remove"], True)
    assert menu_ids(FoodSource.RECIPE) == (["food-edit", "food-remove"], True)
    assert menu_ids(FoodSource.USDA) == (["food-remove"], True)  # a USDA record isn't editable

    chips = category_chips(["Snack"], "hint", all_label="Any category")
    assert [(c.children, c.value) for c in chips] == [
        ("Any category", ALL_CATEGORIES),
        ("Snack", "Snack"),
    ]
    assert category_chips(["Snack"], "hint")[0].children == "All"  # Log keeps its label


@pytest.mark.parametrize(
    ("text", "name", "servings"),
    [
        ("Turkey chili: 1 lb turkey. Makes 6 servings.", "Turkey chili", 6),
        ("1 lb turkey: browned, serves 4", "", 4),
        ("oats, milk and 2 eggs", "", None),
        ("Overnight oats:\n1 cup oats\n8 servings", "Overnight oats", 8),
        (None, "", None),
    ],
)
def test_library_recipe_name_and_servings_from_text(text, name, servings):
    from gwc.web.pages import library

    assert library.recipe_name(text) == name
    assert library.recipe_servings(text) == servings


def test_ai_append_rows_keeps_keys_unique():
    from gwc.web.components.describe import append_rows

    data = append_rows(None, [{"key": 0, "origin": "scan"}, {"key": 1, "origin": "parse"}])
    assert [r["key"] for r in data["items"]] == [0, 1]
    data = append_rows(data, [{"key": 0, "origin": "parse"}], replace_origin="parse")
    assert [(r["key"], r["origin"]) for r in data["items"]] == [(0, "scan"), (2, "parse")]


def test_ai_parse_needs_text_or_photo(app, monkeypatch):
    from gwc.web.components import describe

    started = []
    jobs = type("Jobs", (), {"start": lambda self, kind, fn: started.append(kind) or NS(id="j")})
    monkeypatch.setattr(describe, "get_jobs", lambda: jobs())
    assert "add a photo" in str(describe.start_parse(1, "  ", None, None, None)[4])
    assert not started
    out = describe.start_parse(1, "", {"image": "data:image/jpeg;base64,/9j/AAAA"}, None, None)
    assert out[0] == {"id": "j", "kind": "parse"} and out[3] == "Looking at your photo…"
    assert started == ["parse"]


def test_boot_id_endpoint_and_reload_script(app):
    """Open pages compare this id to spot a restart and reload themselves."""
    from gwc.web.app import BOOT_ID, BOOT_PATH

    resp = app.server.test_client().get(BOOT_PATH)
    assert resp.status_code == 200
    assert resp.get_json()["boot"] == BOOT_ID
    assert resp.headers["Cache-Control"] == "no-store"
    page = app.server.test_client().get("/").get_data(as_text=True)
    assert "reload.js" in page
