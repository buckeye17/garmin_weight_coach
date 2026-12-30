"""Before & after: the Log page's other way of entering amounts (nutrition/open_meals.py).

`mode_switch` changes the page in place. The library list and the describe-or-scan panel
stay as they are, along with anything typed or found there; in this mode what's picked or
itemized goes into the meal card instead of being logged.

Every change to the meal is saved as it's made, so the page can be closed between the two
weighings; Today and Log show the unfinished meal until it's logged. An ingredient can be
entered as the amount eaten instead.

`mm-want` is the meal asked for (an id, NEW, or None for the last one started) and `mm-id`
the one shown. Amounts save without redrawing the list, which would take the focus out of
the box being typed in; `mm-rev` is bumped when the list itself changes.
"""

import json
import re
from datetime import date

import dash_mantine_components as dmc
from dash import (
    ALL,
    Input,
    Output,
    State,
    callback,
    clientside_callback,
    ctx,
    dcc,
    no_update,
)
from dash.exceptions import PreventUpdate

from gwc.analysis.units import food_unit, g_to
from gwc.coach.parse import default_eaten_at, first_eaten_at, save_items
from gwc.db.models import OpenMeal, OpenMealItem
from gwc.db.session import session_scope
from gwc.nutrition import certainty, foods, log, open_meals
from gwc.nutrition.nutrients import NUTRIENT_KEYS, add, scale, zero
from gwc.nutrition.open_meals import Ingredient
from gwc.web.components.common import (
    amount_text,
    from_picker,
    icon,
    now,
    prefill_amount,
    to_picker,
    triggered_click,
    tz,
    when_inputs,
)
from gwc.web.components.describe import (
    HELP,
    N_REVIEW,
    PLACEHOLDERS,
    REVIEW_VALUES,
    WEIGHT_TEXT,
    collect_edits,
)
from gwc.web.components.log_modal import preview_line
from gwc.web.components.open_meals import meal_summary, show_open_meals

LOG, MEASURE = "log", "measure"  # the switch's values, and the describe panel's modes
NEW = "new"
LEADING_WEIGHT = re.compile(r"^[\d.,]+ ?(g|grams|oz|ounces) (of )?", re.IGNORECASE)
WEIGHED, BY_EATEN = "weighed", "eaten"
# Long enough that one save finishes before the next digit's. Short enough that a number is
# saved before a tap elsewhere can redraw the list or log the meal without it.
TYPING_MS = 150
SAVED = "Saved. You can leave this page and come back to enter what's left."

# Component type -> the item column its value is stored in.
FIELDS = {
    "mm-start": "start_amount",
    "mm-left": "left_amount",
    "mm-weighed-unit": "weighed_unit",
    "mm-eaten": "eaten_amount",
    "mm-eaten-unit": "eaten_unit",
}


def mode_switch(measured: bool) -> dmc.SegmentedControl:
    return dmc.SegmentedControl(
        id="log-mode",
        data=[
            {"value": LOG, "label": "Amount eaten"},
            {"value": MEASURE, "label": "Before & after"},
        ],
        value=MEASURE if measured else LOG,
        fullWidth=True,
        **{"aria-label": "How to enter amounts"},
    )


def meal_panel(shown: bool, want: int | str | None, day: date | None) -> dmc.Stack:
    """The meal being weighed; `day` is a past food day being filled in."""
    card = dmc.Card(
        dmc.Stack(
            [
                dmc.Stack(id="mm-items", gap="sm"),
                dmc.Stack(
                    [
                        when_inputs("mm"),
                        dmc.Paper(dmc.Text(id="mm-total", size="sm"), p="xs", withBorder=True),
                        dmc.Text(SAVED, id="mm-saved", size="xs", c="dimmed"),
                        dmc.Text(id="mm-error", c="red", size="sm"),
                        dmc.Group(
                            [
                                dcc.ConfirmDialogProvider(
                                    dmc.Button("Discard", variant="subtle", color="red"),
                                    id="mm-discard",
                                    message="Discard this meal? Its saved amounts will be deleted.",
                                ),
                                dmc.Button(
                                    "Log what I ate",
                                    id="mm-finish",
                                    leftSection=icon("tabler:check"),
                                ),
                            ],
                            justify="space-between",
                        ),
                    ],
                    id="mm-actions",
                    gap="sm",
                    display="none",
                ),
            ],
            gap="sm",
        ),
        withBorder=True,
    )
    return dmc.Stack(
        [
            dmc.Alert(
                id="mm-result",
                color="brand",
                variant="light",
                display="none",
                withCloseButton=True,
                icon=icon("tabler:circle-check"),
            ),
            card,
            dmc.Stack(id="mm-others", gap="xs"),
            dcc.Store(id="mm-want", data=want),
            dcc.Store(id="mm-id"),
            dcc.Store(id="mm-rev", data=0),
            dcc.Store(id="mm-day", data=day.isoformat() if day else None),
            dcc.Store(id="mm-added"),  # changes when something joins the meal
            dcc.Store(id="mm-js"),
        ],
        id="mm-panel",
        gap="xs",
        display="flex" if shown else "none",
        style={"scrollMarginTop": 72},  # clear of the header
    )


# In the browser, so the switch and what the page does can't disagree while a request is
# out or after one fails.
clientside_callback(
    f"""function (mode) {{
        const measure = mode === '{MEASURE}';
        const text = {json.dumps({m: [PLACEHOLDERS[m], HELP[m]] for m in (LOG, MEASURE)})}[mode];
        return [measure ? 'flex' : 'none', measure ? 'none' : 'block', mode, text[0], text[1],
                measure ? 'none' : 'block', measure ? 'block' : 'none',
                measure ? 'none' : 'block'];
    }}""",
    Output("mm-panel", "display"),
    Output("open-meals-box", "display"),
    Output("ai-mode", "data", allow_duplicate=True),
    Output("ai-text", "placeholder", allow_duplicate=True),
    Output("ai-help", "children", allow_duplicate=True),
    Output("ai-confirm", "display"),
    Output("ai-meal", "display"),
    Output("ai-total", "display"),
    Input("log-mode", "value"),
    prevent_initial_call=True,
)

# The lists are below the meal, so go back up to it for the amounts.
clientside_callback(
    """function (added) {
        const panel = added && document.getElementById('mm-panel');
        if (panel) { setTimeout(() => panel.scrollIntoView({behavior: 'smooth'}), 50); }
        return window.dash_clientside.no_update;
    }""",
    Output("mm-js", "data"),
    Input("mm-added", "data"),
    prevent_initial_call=True,
)


@callback(
    Output("open-meals", "children", allow_duplicate=True),
    Output("open-meals", "display", allow_duplicate=True),
    Input("log-mode", "value"),
    prevent_initial_call=True,
)
def refresh_notice(mode):
    """Back to amounts eaten: show the meal that was just started, or drop one just logged."""
    if mode != LOG:
        raise PreventUpdate
    return show_open_meals(None)


# --------------------------------------------------------------------------- the list


def _weight(value: float | None) -> str:
    """'120.5', not amount_text's '120 1/2', which a scale never shows."""
    return "" if value is None else f"{round(value, 3):.10g}"


def _amount(kind: str, item_id: int, label: str, value: str, **props) -> dmc.TextInput:
    return dmc.TextInput(
        id={"type": kind, "index": item_id},
        label=label,
        value=value,
        debounce=TYPING_MS,
        flex=1,
        miw=0,
        inputProps={"autoComplete": "off", **props},
    )


def _unit(kind: str, item: OpenMealItem, what: Ingredient, value: str) -> dmc.Select:
    multiples = (foods.RECIPE_UNIT, open_meals.PORTION)
    options = [
        {"value": o.value, "label": f"× {o.label}" if o.value in multiples else o.label}
        for o in what.units
    ]
    return dmc.Select(
        id={"type": kind, "index": item.id},
        label="Unit",
        data=options,
        value=value if any(o["value"] == value for o in options) else None,
        allowDeselect=False,
        flex=1.2,
        miw=0,
    )


def _line(item: OpenMealItem, what: Ingredient) -> str:
    result = open_meals.eaten(item, what)
    if result.problem:
        return result.problem
    return f"Ate {log.unit_label(result.amount, result.unit.label)}: {preview_line(result.totals)}"


def _item_card(item: OpenMealItem, what: Ingredient) -> dmc.Paper:
    if item.by_eaten:
        inputs = [
            _amount("mm-eaten", item.id, "Eaten", amount_text(item.eaten_amount)),
            _unit("mm-eaten-unit", item, what, item.eaten_unit),
        ]
    else:
        # Weights, so phones show the number pad.
        inputs = [
            _amount("mm-start", item.id, "Start", _weight(item.start_amount), inputMode="decimal"),
            _amount("mm-left", item.id, "Left", _weight(item.left_amount), inputMode="decimal"),
            _unit("mm-weighed-unit", item, what, item.weighed_unit),
        ]
    return dmc.Paper(
        dmc.Stack(
            [
                dmc.Group(
                    [
                        dmc.Text(what.name, size="sm", fw=500, flex=1, miw=0, lineClamp=2),
                        dmc.ActionIcon(
                            icon("tabler:x", 16),
                            id={"type": "mm-remove", "index": item.id},
                            variant="subtle",
                            color="gray",
                            **{"aria-label": f"Remove {what.name}"},
                        ),
                    ],
                    wrap="nowrap",
                    gap="xs",
                ),
                dmc.SegmentedControl(
                    id={"type": "mm-how", "index": item.id},
                    data=[
                        {"value": WEIGHED, "label": "Before & after"},
                        {"value": BY_EATEN, "label": "Amount eaten"},
                    ],
                    value=BY_EATEN if item.by_eaten else WEIGHED,
                    size="xs",
                    fullWidth=True,
                    **{"aria-label": f"How to enter {what.name}"},
                ),
                dmc.Group(inputs, wrap="nowrap", gap="xs", align="flex-end"),
                dmc.Text(
                    _line(item, what),
                    id={"type": "mm-line", "index": item.id},
                    size="xs",
                    c="dimmed",
                ),
            ],
            gap="xs",
        ),
        p="xs",
        withBorder=True,
    )


def _others(meals: list[OpenMeal], shown: OpenMeal | None) -> list:
    """The way to the other unfinished meals, and to a new one."""
    buttons = [
        dmc.Button(
            meal_summary(m),
            id={"type": "mm-open", "index": m.id},
            variant="default",
            size="xs",
            leftSection=icon("tabler:scale", 14),
            maw="100%",
        )
        for m in meals
        if m is not shown
    ]
    if shown is not None:
        buttons.append(
            dmc.Button(
                "Start another meal",
                id={"type": "mm-open", "index": NEW},
                variant="subtle",
                size="xs",
                leftSection=icon("tabler:plus", 14),
            )
        )
    return [dmc.Group(buttons, gap="xs")] if buttons else []


@callback(
    Output("mm-id", "data"),
    Output("mm-items", "children"),
    Output("mm-others", "children"),
    Output("mm-date", "value"),
    Output("mm-clock", "value"),
    Output("mm-actions", "display"),
    Output("mm-error", "children"),
    Input("mm-want", "data"),
    Input("mm-rev", "data"),
)
def render_meal(want, _rev):
    with session_scope() as s:
        meals = open_meals.open_meals(s)
        shown = None
        if want != NEW and meals:
            shown = next((m for m in meals if m.id == want), meals[0])
        others = _others(meals, shown)
        if shown is None:
            hint = (
                "Add what you're about to eat from the lists below, enter what each weighs, then "
                "come back for what's left."
            )
            empty = [dmc.Text(hint, size="sm", c="dimmed")]
            return None, empty, others, no_update, no_update, "none", ""
        cards = [_item_card(i, open_meals.ingredient(s, i)) for i in shown.items]
        when = to_picker(shown.eaten_at)
        return shown.id, cards, others, *when, "flex", ""


@callback(
    Output("mm-want", "data", allow_duplicate=True),
    Output("mm-result", "display", allow_duplicate=True),
    Input({"type": "mm-open", "index": ALL}, "n_clicks"),
    prevent_initial_call=True,
)
def show_meal(_clicks):
    clicked = triggered_click()
    if clicked is None:
        raise PreventUpdate
    return clicked["index"], "none"


def _eaten_at(day: str | None):
    return default_eaten_at(date.fromisoformat(day) if day else None, tz(), now())


@callback(
    Output("mm-want", "data", allow_duplicate=True),
    Output("mm-rev", "data", allow_duplicate=True),
    Output("mm-added", "data"),
    Output("mm-result", "display", allow_duplicate=True),
    Input({"type": "my-food", "index": ALL}, "n_clicks"),
    State("log-mode", "value"),
    State("mm-id", "data"),
    State("mm-day", "data"),
    State("mm-rev", "data"),
    prevent_initial_call=True,
)
def add_library_food(_clicks, mode, meal_id, day, rev):
    """A food tapped in the library list (outside this mode, pages/log.py opens the dialog)."""
    clicked = triggered_click()
    if clicked is None or mode != MEASURE:
        raise PreventUpdate
    with session_scope() as s:
        food = foods.load_food(s, clicked["index"])
        if food is None:
            raise PreventUpdate
        item = open_meals.add_item(
            s,
            meal_id,
            food_id=food.id,
            eaten_at=_eaten_at(day),
            weighed_unit=food_unit(),
            eaten_unit=prefill_amount(s, food)[0],
        )
        return item.meal_id, (rev or 0) + 1, item.id, "none"


def _typed_amount(value) -> float | None:
    """A starting amount from the review; None when it's blank or unreadable."""
    try:
        return log.parse_amount(str(value)) if value not in (None, "") else None
    except ValueError:
        return None


def reviewed_items(data: dict | None, edits: dict[str, dict]) -> list[dict]:
    """The included review rows as {"row", "start", "certainty", "save"}.

    A row whose nutrients are typed in (an estimate, a label) describes one portion. Its
    start is a weight when the portion's is known, else a number of portions.
    """
    out = []
    for row in (data or {}).get("items") or []:
        e = edits.get(str(row["key"]), {})
        if not e.get("include") or row.get("error"):
            continue
        # "300 g oat milk" would be logged as "180 g 300 g oat milk".
        name = LEADING_WEIGHT.sub("", row["name"]) or row["name"]
        row = {**row, "name": name, "portion": None}
        start = _typed_amount(e.get("grams"))
        if row.get("editable"):
            nuts = e.get("nuts") or {}
            if nuts.get("kcal") is None:
                continue
            weight = row.get("grams") or None
            if weight is None or not WEIGHT_TEXT.fullmatch(row["amount_label"]):
                row["portion"] = {"label": row["amount_label"], "grams": weight}
            per = weight or open_meals.NOMINAL_GRAMS
            row["per100"] = {k: (nuts.get(k) or 0) * 100 / per for k in NUTRIENT_KEYS}
            if weight is None:
                start = _typed_amount(e.get("count"))
        out.append(
            {
                "row": row,
                "start": start,
                "certainty": e.get("certainty") or row.get("certainty"),
                "save": bool(e.get("save")),
            }
        )
    return out


@callback(
    Output("mm-want", "data", allow_duplicate=True),
    Output("mm-rev", "data", allow_duplicate=True),
    Output("mm-added", "data", allow_duplicate=True),
    Output("mm-result", "display", allow_duplicate=True),
    Output("ai-items", "data", allow_duplicate=True),
    Output("ai-edits", "data", allow_duplicate=True),
    Output("ai-text", "value", allow_duplicate=True),
    Output("ai-photo", "data", allow_duplicate=True),
    Output("ai-error", "children", allow_duplicate=True),
    Output("ai-done", "data", allow_duplicate=True),
    Input("ai-meal", "n_clicks"),
    *(State(i, p) for i, p in REVIEW_VALUES),
    *(State(i, "id") for i, _ in REVIEW_VALUES),
    State("ai-items", "data"),
    State("ai-done", "data"),
    State("mm-id", "data"),
    State("mm-day", "data"),
    State("mm-rev", "data"),
    prevent_initial_call=True,
)
def add_reviewed(clicks, *args):
    """Move the itemized or scanned items into the meal, with their starting amounts."""
    if not clicks:
        raise PreventUpdate
    values, ids = list(args[:N_REVIEW]), list(args[N_REVIEW : 2 * N_REVIEW])
    data, done, meal_id, day, rev = args[2 * N_REVIEW :]
    items = reviewed_items(data, collect_edits(values, ids))
    if not items:
        note = dmc.Alert("Include at least one item first.", color="orange", variant="light")
        return *[no_update] * 8, note, no_update
    unit = food_unit()
    eaten_at = first_eaten_at([i["row"] for i in items]) or _eaten_at(day)
    try:
        with session_scope() as s:
            for i in items:
                row, start = i["row"], i["start"]
                food_id, eaten_unit = row.get("food_id"), unit
                if i["save"] and not food_id:
                    per = row.get("grams") or open_meals.NOMINAL_GRAMS
                    whole = {**row, "grams": per, "totals": scale(row["per100"], per)}
                    food_id = save_items(s, [whole])[row["key"]].id
                counted = bool(row["portion"]) and not row["portion"]["grams"]
                if counted and food_id:  # as a library food, its one serving is that portion
                    weighed_unit = foods.default_unit(foods.load_food(s, food_id))[0]
                elif counted:
                    weighed_unit = open_meals.PORTION
                else:
                    weighed_unit = unit
                    start = None if start is None else round(g_to(start, unit), 2)
                item = open_meals.add_item(
                    s,
                    meal_id,
                    food_id=food_id,
                    row=row,
                    eaten_at=eaten_at,
                    weighed_unit=weighed_unit,
                    eaten_unit=weighed_unit if counted else eaten_unit,
                    start=start,
                    eaten=start,
                    certainty=certainty.clean(i["certainty"]),
                )
                meal_id = item.meal_id
            added = item.id
    except Exception as e:
        note = dmc.Alert(f"Couldn't add these: {e}", color="red", variant="light")
        return *[no_update] * 8, note, no_update
    return meal_id, (rev or 0) + 1, added, "none", None, {}, "", None, None, (done or 0) + 1


@callback(
    Output("mm-rev", "data", allow_duplicate=True),
    Input({"type": "mm-remove", "index": ALL}, "n_clicks"),
    State("mm-rev", "data"),
    prevent_initial_call=True,
)
def remove_food(_clicks, rev):
    clicked = triggered_click()
    if clicked is None:
        raise PreventUpdate
    with session_scope() as s:
        open_meals.remove_item(s, clicked["index"])
    return (rev or 0) + 1


@callback(
    Output("mm-rev", "data", allow_duplicate=True),
    Input({"type": "mm-how", "index": ALL}, "value"),
    State({"type": "mm-how", "index": ALL}, "id"),
    State("mm-rev", "data"),
    prevent_initial_call=True,
)
def change_how(values, ids, rev):
    """Switch an ingredient between before & after and the amount eaten."""
    changed = False
    with session_scope() as s:
        for value, i in zip(values, ids, strict=True):
            item = s.get(OpenMealItem, i["index"])
            if item is not None and item.by_eaten != (value == BY_EATEN):
                item.by_eaten = value == BY_EATEN
                changed = True
    if not changed:  # also called when the list is drawn
        raise PreventUpdate
    return (rev or 0) + 1


# --------------------------------------------------------------------------- amounts


def _store(s, kind: str, item_id: int, value: str | None) -> None:
    """Save one input's value. Raises ValueError for an amount that can't be read."""
    item = s.get(OpenMealItem, item_id)
    if item is None:
        return
    column = FIELDS[kind]
    if column in open_meals.UNITS:
        if value:
            setattr(item, column, value)
        return
    setattr(item, column, None)
    if value and value.strip():
        setattr(item, column, log.parse_amount(value))


_INPUTS = [{"type": kind, "index": ALL} for kind in FIELDS]


@callback(
    Output({"type": "mm-line", "index": ALL}, "children"),
    Output("mm-total", "children"),
    Output("mm-saved", "children"),
    *(Input(i, "value") for i in _INPUTS),
    State({"type": "mm-line", "index": ALL}, "id"),
    State("mm-id", "data"),
)
def save_amounts(*args):
    """Save what was just typed. Only that: another device may have changed the rest."""
    line_ids, meal_id = args[-2:]
    unreadable = {}
    with session_scope() as s:
        for t in ctx.triggered:
            target = t["prop_id"].rpartition(".")[0]
            if not target.startswith("{"):
                continue
            target = json.loads(target)
            try:
                _store(s, target["type"], target["index"], t["value"])
            except ValueError as e:
                unreadable[target["index"]] = str(e)
        s.flush()
        lines, total, waiting = [], zero(), 0
        for i in line_ids:
            item = s.get(OpenMealItem, i["index"])
            if item is None:
                lines.append("This was logged or removed elsewhere.")
                continue
            what = open_meals.ingredient(s, item)
            lines.append(unreadable.get(item.id) or _line(item, what))
            result = open_meals.eaten(item, what)
            if result.problem:
                waiting += 1
            else:
                total = add(total, result.totals)
        if meal_id and s.get(OpenMeal, meal_id) is None:
            return lines, "This meal was already logged or discarded.", ""
    text = f"Eaten: {preview_line(total)}"
    if waiting:
        so_far = f" {text}" if waiting < len(line_ids) else ""
        text = f"{waiting} of {len(line_ids)} still to enter.{so_far}"
    return lines, text, SAVED


# Until the server answers, so a save that never got through doesn't read as saved.
clientside_callback(
    "function () { return 'Saving…'; }",
    Output("mm-saved", "children", allow_duplicate=True),
    *(Input(i, "value") for i in _INPUTS),
    prevent_initial_call=True,
)


@callback(
    Output("mm-others", "children", allow_duplicate=True),
    Input("mm-date", "value"),
    Input("mm-clock", "value"),
    State("mm-id", "data"),
    prevent_initial_call=True,
)
def save_time(day, clock, meal_id):
    if not meal_id or not day or not clock:
        raise PreventUpdate
    with session_scope() as s:
        meal = s.get(OpenMeal, meal_id)
        if meal is not None and to_picker(meal.eaten_at) != (day[:10], clock[:5]):
            meal.eaten_at = from_picker(day, clock)
    return no_update


# --------------------------------------------------------------------------- finishing


@callback(
    Output("mm-want", "data", allow_duplicate=True),
    Output("mm-rev", "data", allow_duplicate=True),
    Output("mm-result", "children"),
    Output("mm-result", "display"),
    Output("mm-error", "children", allow_duplicate=True),
    Input("mm-finish", "n_clicks"),
    State("mm-id", "data"),
    State("mm-date", "value"),
    State("mm-clock", "value"),
    State("mm-rev", "data"),
    *(State(i, "value") for i in _INPUTS),
    *(State(i, "id") for i in _INPUTS),
    prevent_initial_call=True,
    running=[(Output("mm-finish", "disabled"), True, False)],
)
def finish(clicks, meal_id, day, clock, rev, *args):
    if not clicks or not meal_id:
        raise PreventUpdate
    values, ids = args[: len(_INPUTS)], args[len(_INPUTS) :]
    try:
        with session_scope() as s:
            # The last box may not have saved itself yet.
            for column_values, column_ids in zip(values, ids, strict=True):
                for value, i in zip(column_values, column_ids, strict=True):
                    _store(s, i["type"], i["index"], value)
            meal = s.get(OpenMeal, meal_id)
            if meal is not None and day and to_picker(meal.eaten_at) != (day[:10], clock):
                meal.eaten_at = from_picker(day, clock)
            entries = open_meals.finish(s, meal_id, tz=tz())
            what = ", ".join(f"{e.unit_label} {e.description}" for e in entries)
            kcal = sum(e.kcal for e in entries)
    except ValueError as e:
        return no_update, no_update, no_update, no_update, str(e)
    message = [f"Logged {what} ({kcal:,.0f} kcal). ", dmc.Anchor("See today", href="/")]
    return None, (rev or 0) + 1, message, "block", ""


@callback(
    Output("mm-want", "data", allow_duplicate=True),
    Output("mm-rev", "data", allow_duplicate=True),
    Input("mm-discard", "submit_n_clicks"),
    State("mm-id", "data"),
    State("mm-rev", "data"),
    prevent_initial_call=True,
)
def discard(clicks, meal_id, rev):
    if not clicks or not meal_id:
        raise PreventUpdate
    with session_scope() as s:
        open_meals.discard(s, meal_id)
    return None, (rev or 0) + 1
