"""Log a meal from what was there before eating and what's left after (nutrition/open_meals.py).

Every change is saved as it's made, so the page can be closed between the two weighings;
Today and Log show the unfinished meal until it's logged. An ingredient can be entered as
the amount eaten instead. `?meal=ID` opens a given unfinished meal, and `?day=YYYY-MM-DD`
starts one on a past food day.

`mm-want` is the meal asked for (an id, NEW, or None for the last one started) and `mm-id`
the one shown. Amounts save without redrawing the list, which would take the focus out of
the box being typed in; `mm-rev` is bumped when the list itself changes.
"""

import json
from datetime import date

import dash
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

from gwc.analysis.units import food_unit
from gwc.coach.parse import default_eaten_at
from gwc.db.models import OpenMeal, OpenMealItem
from gwc.db.session import session_scope
from gwc.nutrition import foods, log, open_meals
from gwc.nutrition.nutrients import add, zero
from gwc.web.components.common import (
    amount_text,
    from_picker,
    icon,
    now,
    page_header,
    prefill_amount,
    to_picker,
    triggered_click,
    tz,
    unit_select_data,
    when_inputs,
)
from gwc.web.components.log_modal import preview_line
from gwc.web.components.open_meals import MEASURED, meal_summary, mode_switch
from gwc.web.format import fmt_day
from gwc.web.pages.log import past_day

NEW = "new"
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


def layout(day: str | None = None, meal: str | None = None, **_kwargs):
    filling = past_day(day)
    want = NEW if filling else None
    if meal and meal.isdigit():
        want = int(meal)
    subtitle = "Weigh it before you eat, then enter what's left."
    if filling:
        subtitle = f"Adding to {fmt_day(filling)}. {subtitle}"
    return dmc.Stack(
        [
            page_header("Log food", "tabler:circle-plus", subtitle),
            mode_switch(MEASURED, filling.isoformat() if filling else None),
            dmc.Alert(
                id="mm-result",
                color="brand",
                variant="light",
                display="none",
                withCloseButton=True,
                icon=icon("tabler:circle-check"),
            ),
            dmc.Card(
                dmc.Stack(
                    [
                        dmc.Stack(id="mm-items", gap="sm"),
                        dmc.Select(
                            id="mm-food",
                            label="Add an ingredient",
                            placeholder="Search your foods and recipes",
                            data=[],
                            searchable=True,
                            limit=100,
                            nothingFoundMessage="Not in your library",
                            leftSection=icon("tabler:search", 16),
                        ),
                        dmc.Text(
                            [
                                "Not there? ",
                                dmc.Anchor("Add it to your library", href="/library", size="xs"),
                                " first. This meal will still be here.",
                            ],
                            size="xs",
                            c="dimmed",
                        ),
                        dmc.Stack(
                            [
                                when_inputs("mm"),
                                dmc.Paper(
                                    dmc.Text(id="mm-total", size="sm"), p="xs", withBorder=True
                                ),
                                dmc.Text(SAVED, id="mm-saved", size="xs", c="dimmed"),
                                dmc.Text(id="mm-error", c="red", size="sm"),
                                dmc.Group(
                                    [
                                        dcc.ConfirmDialogProvider(
                                            dmc.Button("Discard", variant="subtle", color="red"),
                                            id="mm-discard",
                                            message="Discard this meal? Its saved amounts "
                                            "will be deleted.",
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
            ),
            dmc.Stack(id="mm-others", gap="xs"),
            dcc.Store(id="mm-want", data=want),
            dcc.Store(id="mm-id"),
            dcc.Store(id="mm-rev", data=0),
            dcc.Store(id="mm-day", data=filling.isoformat() if filling else None),
        ],
        gap="md",
    )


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


def _unit(kind: str, item: OpenMealItem, food, value: str) -> dmc.Select:
    options = unit_select_data(food)
    return dmc.Select(
        id={"type": kind, "index": item.id},
        label="Unit",
        data=options,
        value=value if any(o["value"] == value for o in options) else None,
        allowDeselect=False,
        flex=1.2,
        miw=0,
    )


def _line(item: OpenMealItem, food) -> str:
    result = open_meals.eaten(item, food)
    if result.problem:
        return result.problem
    return f"Ate {log.unit_label(result.amount, result.unit.label)}: {preview_line(result.totals)}"


def _item_card(item: OpenMealItem, food) -> dmc.Paper:
    if item.by_eaten:
        inputs = [
            _amount("mm-eaten", item.id, "Eaten", amount_text(item.eaten_amount)),
            _unit("mm-eaten-unit", item, food, item.eaten_unit),
        ]
    else:
        # Weights, so phones show the number pad.
        inputs = [
            _amount("mm-start", item.id, "Start", _weight(item.start_amount), inputMode="decimal"),
            _amount("mm-left", item.id, "Left", _weight(item.left_amount), inputMode="decimal"),
            _unit("mm-weighed-unit", item, food, item.weighed_unit),
        ]
    return dmc.Paper(
        dmc.Stack(
            [
                dmc.Group(
                    [
                        dmc.Text(food.name, size="sm", fw=500, flex=1, miw=0, lineClamp=2),
                        dmc.ActionIcon(
                            icon("tabler:x", 16),
                            id={"type": "mm-remove", "index": item.id},
                            variant="subtle",
                            color="gray",
                            **{"aria-label": f"Remove {food.name}"},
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
                    **{"aria-label": f"How to enter {food.name}"},
                ),
                dmc.Group(inputs, wrap="nowrap", gap="xs", align="flex-end"),
                dmc.Text(
                    _line(item, food),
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
    Output("mm-food", "data"),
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
        options = [
            {"value": str(f.id), "label": f.name + (f" ({f.brand})" if f.brand else "")}
            for f in foods.search_foods(s, "", limit=1000)
        ]
        others = _others(meals, shown)
        if shown is None:
            hint = "Add what you're about to eat, starting with the first ingredient."
            empty = [dmc.Text(hint, size="sm", c="dimmed")]
            return None, empty, others, options, no_update, no_update, "none", ""
        cards = [_item_card(i, foods.load_food(s, i.food_id)) for i in shown.items]
        when = to_picker(shown.eaten_at)
        return shown.id, cards, others, options, *when, "flex", ""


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


@callback(
    Output("mm-want", "data", allow_duplicate=True),
    Output("mm-rev", "data", allow_duplicate=True),
    Output("mm-food", "value"),
    Output("mm-result", "display", allow_duplicate=True),
    Input("mm-food", "value"),
    State("mm-id", "data"),
    State("mm-day", "data"),
    State("mm-rev", "data"),
    prevent_initial_call=True,
)
def add_food(food_id, meal_id, day, rev):
    if not food_id:
        raise PreventUpdate
    with session_scope() as s:
        food = foods.load_food(s, int(food_id))
        if food is None:
            raise PreventUpdate
        item = open_meals.add_item(
            s,
            meal_id,
            food.id,
            eaten_at=default_eaten_at(date.fromisoformat(day) if day else None, tz(), now()),
            weighed_unit=food_unit(),
            eaten_unit=prefill_amount(s, food)[0],
        )
        return item.meal_id, (rev or 0) + 1, None, "none"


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
            food = foods.load_food(s, item.food_id)
            lines.append(unreadable.get(item.id) or _line(item, food))
            result = open_meals.eaten(item, food)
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
            entries = open_meals.finish(s, meal_id, tz=str(tz()))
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


dash.register_page(
    __name__,
    path=MEASURED,
    name="Log before & after",
    title="Log food · Weight Coach",
    order=1,
    layout=layout,
)
