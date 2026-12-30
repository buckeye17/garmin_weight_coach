"""The notice about meals weighed before eating and not finished yet, on Today and Log."""

import dash_mantine_components as dmc
from dash import Input, Output, callback

from gwc.db.models import OpenMeal
from gwc.db.session import session_scope
from gwc.nutrition.open_meals import item_name, open_meals
from gwc.web.components.common import fmt_clock, icon, now, tz


def meal_summary(meal: OpenMeal) -> str:
    """'Cheerios, Milk · 8:10 AM'."""
    names = ", ".join(item_name(i) for i in meal.items)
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
                    href=f"/log?meal={meal.id}",
                ),
            ],
            wrap="nowrap",
            gap="sm",
        ),
        p="xs",
        withBorder=True,
    )
