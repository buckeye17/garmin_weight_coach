"""Shared by the two ways of logging: the switch between them, and the unfinished-meal notice."""

import dash_mantine_components as dmc
from dash import Input, Output, State, callback, dcc
from dash.exceptions import PreventUpdate

from gwc.db.models import OpenMeal
from gwc.db.session import session_scope
from gwc.nutrition.open_meals import open_meals
from gwc.web.components.common import fmt_clock, icon, now, tz

EATEN = "/log"
MEASURED = "/log/measured"


def mode_switch(current: str, day: str | None = None) -> dmc.Box:
    """Amount eaten (the usual Log page) or before & after; `day` is a past day being filled."""
    query = f"?day={day}" if day else ""
    return dmc.Box(
        [
            dmc.SegmentedControl(
                id="log-mode",
                data=[
                    {"value": EATEN + query, "label": "Amount eaten"},
                    {"value": MEASURED + query, "label": "Before & after"},
                ],
                value=current + query,
                fullWidth=True,
                **{"aria-label": "How to enter amounts"},
            ),
            dcc.Location(id="log-mode-nav", refresh="callback-nav"),
        ]
    )


@callback(
    Output("log-mode-nav", "href"),
    Input("log-mode", "value"),
    State("url", "pathname"),
    prevent_initial_call=True,
)
def switch_mode(value, pathname):
    if not value or value.partition("?")[0] == (pathname or "").rstrip("/"):
        raise PreventUpdate
    return value


def meal_summary(meal: OpenMeal) -> str:
    """'Cheerios, Milk · 8:10 AM'."""
    names = ", ".join(i.food.name for i in meal.items)
    return f"{names} · {fmt_clock(meal.eaten_at, now().astimezone(tz()).date())}"


def open_meal_notice() -> dmc.Stack:
    """Unfinished meals, each with a way back to it. Empty when there are none."""
    return dmc.Stack(id="open-meals", gap="xs", display="none")


@callback(
    Output("open-meals", "children"),
    Output("open-meals", "display"),
    Input("open-meals", "id"),
)
def show_open_meals(_id):
    with session_scope() as s:
        notices = [_notice(m) for m in open_meals(s)]
    return notices, "flex" if notices else "none"


def _notice(meal: OpenMeal) -> dmc.Paper:
    return dmc.Paper(
        dmc.Group(
            [
                dmc.ThemeIcon(icon("tabler:scale", 16), variant="light", size="lg"),
                dmc.Stack(
                    [
                        dmc.Text("Unfinished meal, not logged yet", size="sm", fw=500),
                        dmc.Text(meal_summary(meal), size="xs", c="dimmed", lineClamp=2),
                    ],
                    gap=0,
                    flex=1,
                    miw=0,
                ),
                dmc.Anchor(
                    dmc.Button("Finish", size="xs", variant="light"),
                    href=f"{MEASURED}?meal={meal.id}",
                ),
            ],
            wrap="nowrap",
            gap="sm",
        ),
        p="xs",
        withBorder=True,
    )
