"""Library: the foods and recipes the user logs from.

The page is the list: browse, favorite, edit and remove. Add food and Add recipe
swap the list for an add view (`library-view`: "list", "food" or "recipe") that
starts with describing or scanning it (components/describe.py, in "library" or
"recipe" mode) and offers the by-hand editor as the alternative.

Build recipe saves a described recipe's ingredients as foods and opens the recipe
editor with them. Recipes built by hand can pull ingredients from the library,
USDA or a scanned barcode.
"""

import re

import dash
import dash_mantine_components as dmc
from dash import ALL, Input, Output, State, callback, clientside_callback, ctx, dcc, no_update
from dash.exceptions import PreventUpdate

from gwc.coach.parse import save_items
from gwc.db.models import Food, FoodSource
from gwc.db.session import session_scope
from gwc.nutrition import barcode, foods
from gwc.nutrition.log import parse_amount, unit_label
from gwc.nutrition.nutrients import NUTRIENTS
from gwc.nutrition.service import get_off, get_usda
from gwc.nutrition.usda import UsdaError, UsdaHit
from gwc.web.components.common import (
    amount_input,
    amount_text,
    icon,
    page_header,
    triggered_click,
    unit_select_data,
)
from gwc.web.components.describe import (
    GO_LABELS,
    HELP,
    N_REVIEW,
    PLACEHOLDERS,
    REVIEW_VALUES,
    as_library_rows,
    chosen_rows,
    collect_edits,
    describe_panel,
)
from gwc.web.components.log_modal import (
    ALL_CATEGORIES,
    category_chips,
    category_input,
    preview_line,
    serving_summary,
)

BASIS_SERVING, BASIS_100G = "Per serving", "Per 100 g"
KIND_ALL = "all"
KIND_SOURCES = {
    KIND_ALL: None,
    "food": [FoodSource.CUSTOM, FoodSource.USDA],
    "recipe": [FoodSource.RECIPE],
}
SOURCE_BADGE = {FoodSource.USDA: "USDA", FoodSource.CUSTOM: "Mine", FoodSource.RECIPE: "Recipe"}
GRAMS_TEXT = re.compile(r"\d\s*(?:g|grams?)$", re.IGNORECASE)
VIEW_LIST, VIEW_FOOD, VIEW_RECIPE = "list", "food", "recipe"
ADD_VIEWS = {
    VIEW_FOOD: {
        "title": "Add a food",
        "mode": "library",
        "by_hand_text": "No barcode or label? Type the numbers in yourself.",
        "by_hand": "Enter by hand",
    },
    VIEW_RECIPE: {
        "title": "Add a recipe",
        "mode": "recipe",
        "by_hand_text": "Rather pick each ingredient yourself?",
        "by_hand": "Build by hand",
    },
}
DESCRIBED = "describe"  # re-source: the recipe in the editor came from the describe panel
SERVINGS_TEXT = re.compile(
    r"\b(?:makes|serves|yields?)\s+(?:about\s+)?(\d+)\b|\b(\d+)\s+servings\b", re.IGNORECASE
)


# --------------------------------------------------------------------------- layout


def _food_editor() -> dmc.Modal:
    nutrient_inputs = [
        dmc.NumberInput(
            id={"type": "fe-nutrient", "key": n.key},
            label=f"{n.label} ({n.unit})",
            min=0,
            decimalScale=2,
            hideControls=True,
            inputProps={"inputMode": "decimal"},
        )
        for n in NUTRIENTS
    ]
    return dmc.Modal(
        dmc.Stack(
            [
                dmc.TextInput(id="fe-name", label="Name", required=True),
                dmc.TextInput(id="fe-brand", label="Brand"),
                category_input("fe-cats"),
                dmc.SegmentedControl(
                    id="fe-basis",
                    data=[BASIS_SERVING, BASIS_100G],
                    value=BASIS_SERVING,
                    fullWidth=True,
                ),
                dmc.Group(
                    [
                        dmc.TextInput(
                            id="fe-serving-label", label="Serving", placeholder="1 scoop", flex=1
                        ),
                        dmc.NumberInput(
                            id="fe-serving-grams",
                            label="Serving size (g)",
                            min=0,
                            decimalScale=1,
                            w=150,
                            hideControls=True,
                            inputProps={"inputMode": "decimal"},
                        ),
                    ],
                    wrap="nowrap",
                    align="flex-end",
                ),
                dmc.Text(id="fe-basis-hint", size="xs", c="dimmed"),
                dmc.SimpleGrid(nutrient_inputs, cols=2, spacing="xs"),
                dmc.Text(id="fe-error", c="red", size="sm"),
                dmc.Group(
                    [
                        dmc.Button(
                            "Remove", id="fe-archive", color="red", variant="subtle", display="none"
                        ),
                        dmc.Button("Save food", id="fe-save"),
                    ],
                    justify="space-between",
                ),
            ]
        ),
        id="fe-modal",
        title="Custom food",
        centered=True,
        size="lg",
    )


def _recipe_editor() -> dmc.Modal:
    return dmc.Modal(
        dmc.Stack(
            [
                dmc.TextInput(id="re-name", label="Recipe name", required=True),
                category_input("re-cats"),
                dmc.Divider(label="Add ingredient", labelPosition="left"),
                dmc.Select(
                    id="re-food",
                    placeholder="Search your foods…",
                    data=[],
                    searchable=True,
                    clearable=True,
                    nothingFoundMessage="Not in your foods — search USDA below",
                ),
                dmc.Group(
                    [
                        dmc.TextInput(id="re-usda-q", placeholder="…or search USDA", flex=1),
                        dmc.Button("Search", id="re-usda-btn", variant="default"),
                        dmc.ActionIcon(
                            icon("tabler:barcode", 20),
                            id="re-scan",
                            variant="light",
                            size="input-sm",
                            **{"aria-label": "Scan an ingredient's barcode"},
                        ),
                    ],
                    wrap="nowrap",
                    gap="xs",
                ),
                dmc.Text(id="re-scan-msg", size="sm"),
                dmc.Select(id="re-usda-hit", placeholder="USDA results", data=[], display="none"),
                dmc.Group(
                    [
                        amount_input("re-amount"),
                        dmc.Select(
                            id="re-unit", label="Unit", data=[], flex=1, allowDeselect=False
                        ),
                        dmc.Button("Add", id="re-add", leftSection=icon("tabler:plus", 16)),
                    ],
                    align="flex-end",
                    wrap="nowrap",
                ),
                dmc.Stack(id="re-items-list", gap=4),
                dmc.Paper(dmc.Text(id="re-totals", size="sm"), p="xs", withBorder=True),
                dmc.Group(
                    [
                        dmc.NumberInput(
                            id="re-yield",
                            label="Finished weight (g)",
                            description="Optional — weigh it after cooking",
                            min=0,
                            hideControls=True,
                            flex=1,
                        ),
                        dmc.NumberInput(
                            id="re-servings",
                            label="Servings",
                            description="Optional",
                            min=0,
                            hideControls=True,
                            flex=1,
                        ),
                    ],
                    grow=True,
                ),
                dmc.Text(id="re-error", c="red", size="sm"),
                dmc.Group(
                    [
                        dmc.Button(
                            "Remove", id="re-archive", color="red", variant="subtle", display="none"
                        ),
                        dmc.Button("Save recipe", id="re-save"),
                    ],
                    justify="space-between",
                ),
            ]
        ),
        id="re-modal",
        title="Recipe",
        centered=True,
        size="lg",
    )


def _browse_tab() -> dmc.Stack:
    return dmc.Stack(
        [
            dmc.Group(
                [
                    dmc.TextInput(
                        id="foods-filter",
                        placeholder="Search your library",
                        leftSection=icon("tabler:search", 16),
                        debounce=300,
                        flex=1,
                        miw=180,
                    ),
                    dmc.SegmentedControl(
                        id="foods-kind",
                        data=[
                            {"value": KIND_ALL, "label": "All"},
                            {"value": "food", "label": "Foods"},
                            {"value": "recipe", "label": "Recipes"},
                        ],
                        value=KIND_ALL,
                    ),
                ],
                gap="xs",
            ),
            dmc.ChipGroup(
                dmc.Group(id="foods-cat-chips", gap=6),
                id="foods-cat",
                value=ALL_CATEGORIES,
                multiple=False,
            ),
            dmc.Stack(id="foods-list", gap="xs"),
        ],
        gap="sm",
    )


def _add_view() -> dmc.Stack:
    """Adding a food or a recipe: describe or scan it, or switch to entering it by hand."""
    return dmc.Stack(
        [
            dmc.Group(
                [
                    dmc.ActionIcon(
                        icon("tabler:arrow-left", 20),
                        id="add-back",
                        variant="subtle",
                        color="gray",
                        size="lg",
                        **{"aria-label": "Back to the library"},
                    ),
                    dmc.Title(id="add-title", order=3),
                ],
                gap="xs",
                wrap="nowrap",
            ),
            describe_panel("library"),
            dmc.Paper(
                dmc.Group(
                    [
                        dmc.Text(id="add-by-hand-text", size="sm", c="dimmed", flex=1, miw=180),
                        dmc.Button(
                            id="add-by-hand",
                            variant="default",
                            size="xs",
                            leftSection=icon("tabler:pencil", 16),
                        ),
                    ],
                    gap="xs",
                ),
                p="sm",
                withBorder=True,
            ),
        ],
        id="library-add",
        gap="sm",
        display="none",
    )


def layout(**_kwargs):
    return dmc.Stack(
        [
            dmc.Box(
                page_header(
                    "Library",
                    "tabler:books",
                    "The foods and recipes you log from.",
                    dmc.Group(
                        [
                            dmc.Button(
                                "Add food",
                                id="new-food",
                                leftSection=icon("tabler:plus", 16),
                                size="xs",
                            ),
                            dmc.Button(
                                "Add recipe",
                                id="new-recipe",
                                leftSection=icon("tabler:chef-hat", 16),
                                size="xs",
                                variant="light",
                            ),
                        ],
                        gap="xs",
                    ),
                ),
                id="library-header",
            ),
            dmc.Box(_browse_tab(), id="library-list"),
            _add_view(),
            dcc.Store(id="library-view", data=VIEW_LIST),
            dcc.Store(id="fe-id"),
            dcc.Store(id="re-id"),
            dcc.Store(id="re-items", data=[]),
            dcc.Store(id="re-scan-code"),
            dcc.Store(id="re-scan-js"),
            dcc.Store(id="re-usda-hits"),
            dcc.Store(id="re-source"),  # DESCRIBED when the editor's recipe was described
            dcc.Store(id="foods-changed", data=0),
            _food_editor(),
            _recipe_editor(),
        ],
        gap="sm",
    )


# --------------------------------------------------------------------------- list


def _food_row(f: Food) -> dmc.Paper:
    details = [serving_summary(f), SOURCE_BADGE[f.source]]
    if f.brand:
        details.append(f.brand)
    details += f.category_names
    # The same menu on every row; USDA records can't be edited, only removed.
    items = []
    if f.source is not FoodSource.USDA:
        items.append(
            dmc.MenuItem(
                "Edit",
                id={"type": "food-edit", "index": f.id},
                leftSection=icon("tabler:pencil", 16),
            )
        )
    items.append(
        dmc.MenuItem(
            "Remove from library",
            id={"type": "food-remove", "index": f.id},
            leftSection=icon("tabler:trash", 16),
            color="red",
        )
    )
    actions = dmc.Menu(
        [
            dmc.MenuTarget(
                dmc.ActionIcon(
                    icon("tabler:dots-vertical"),
                    variant="subtle",
                    color="gray",
                    size="lg",
                    **{"aria-label": f"Actions for {f.name}"},
                )
            ),
            dmc.MenuDropdown(items),
        ],
        position="bottom-end",
        withinPortal=True,
    )
    return dmc.Paper(
        dmc.Group(
            [
                dmc.ActionIcon(
                    icon("tabler:star-filled" if f.is_favorite else "tabler:star"),
                    id={"type": "food-fav", "index": f.id},
                    variant="subtle",
                    color="yellow" if f.is_favorite else "gray",
                    **{"aria-label": "Toggle favorite"},
                ),
                dmc.Stack(
                    [
                        dmc.Text(f.name, size="sm", fw=500, lineClamp=1),
                        dmc.Text(" · ".join(details), size="xs", c="dimmed", lineClamp=1),
                    ],
                    gap=0,
                    flex=1,
                    miw=0,
                ),
                actions,
            ],
            wrap="nowrap",
            gap="xs",
        ),
        p="xs",
        withBorder=True,
    )


@callback(
    Output("foods-list", "children"),
    Output("foods-cat-chips", "children"),
    Output("foods-cat", "value"),
    Input("foods-kind", "value"),
    Input("foods-filter", "value"),
    Input("foods-cat", "value"),
    Input("foods-changed", "data"),
    Input("ai-done", "data"),
)
def render_list(kind, query, category, _changed, _added):
    with session_scope() as s:
        categories = foods.all_categories(s)
        if category not in categories:
            category = ALL_CATEGORIES  # e.g. its last food was recategorized
        items = foods.search_foods(
            s,
            query or "",
            sources=KIND_SOURCES.get(kind),
            category=None if category == ALL_CATEGORIES else category,
            limit=300,
        )
        rows = [_food_row(f) for f in items]
    chips = category_chips(
        categories,
        "Give foods categories like Snack or Restaurant, then filter by them here.",
        all_label="Any category",  # not a second "All" under All / Foods / Recipes
    )
    if rows:
        return rows, chips, category
    if query or category != ALL_CATEGORIES:
        empty = "No matching foods."
    elif kind == "recipe":
        empty = "No recipes yet. Use Add recipe to describe one or build it from ingredients."
    else:
        empty = "Nothing here yet. Use Add food to describe, scan or type one in."
    return [dmc.Text(empty, size="sm", c="dimmed")], chips, category


@callback(
    Output("foods-changed", "data", allow_duplicate=True),
    Input({"type": "food-fav", "index": ALL}, "n_clicks"),
    Input({"type": "food-remove", "index": ALL}, "n_clicks"),
    State("foods-changed", "data"),
    prevent_initial_call=True,
)
def toggle_fav_or_remove(_fav, _remove, changed):
    clicked = triggered_click()
    if clicked is None:
        raise PreventUpdate
    with session_scope() as s:
        if clicked["type"] == "food-fav":
            food = s.get(Food, clicked["index"])
            if food is not None:
                foods.set_favorite(s, food.id, not food.is_favorite)
        else:
            foods.archive_food(s, clicked["index"])
    return (changed or 0) + 1


# --------------------------------------------------------------------------- food editor


def _nutrient_outputs():
    return Output({"type": "fe-nutrient", "key": ALL}, "value")


@callback(
    Output("fe-modal", "opened", allow_duplicate=True),
    Output("fe-id", "data"),
    Output("fe-name", "value"),
    Output("fe-brand", "value"),
    Output("fe-cats", "data"),
    Output("fe-cats", "value"),
    Output("fe-basis", "value"),
    Output("fe-serving-label", "value"),
    Output("fe-serving-grams", "value"),
    _nutrient_outputs(),
    Output("fe-archive", "display"),
    Output("fe-error", "children", allow_duplicate=True),
    Output("fe-modal", "title"),
    Input("add-by-hand", "n_clicks"),
    Input({"type": "food-edit", "index": ALL}, "n_clicks"),
    State("library-view", "data"),
    prevent_initial_call=True,
)
def open_food_editor(_new, _edit, view=VIEW_FOOD):
    blank = [None] * len(NUTRIENTS)
    if ctx.triggered_id == "add-by-hand":
        if view != VIEW_FOOD:
            raise PreventUpdate
        with session_scope() as s:
            choices = foods.category_choices(s)
        return (
            True,
            None,
            "",
            "",
            choices,
            [],
            BASIS_SERVING,
            "1 serving",
            None,
            blank,
            "none",
            "",
            "New food",
        )
    clicked = triggered_click()
    if clicked is None:
        raise PreventUpdate
    with session_scope() as s:
        food = foods.load_food(s, clicked["index"])
        if food is None:
            raise PreventUpdate
        if food.source is FoodSource.RECIPE:
            raise PreventUpdate  # handled by the recipe editor
        serving = food.servings[0] if food.servings else None
        factor = serving.grams / 100 if serving else 1
        values = [
            None if getattr(food, n.key) is None else round(getattr(food, n.key) * factor, 2)
            for n in NUTRIENTS
        ]
        return (
            True,
            food.id,
            food.name,
            food.brand or "",
            foods.category_choices(s),
            food.category_names,
            BASIS_SERVING if serving else BASIS_100G,
            serving.label if serving else "",
            serving.grams if serving else None,
            values,
            "block",
            "",
            "Edit food",
        )


@callback(
    Output("fe-basis-hint", "children"),
    Input("fe-basis", "value"),
)
def basis_hint(basis):
    if basis == BASIS_SERVING:
        return "Copy the numbers from the nutrition label for one serving."
    return "Enter values per 100 g. The serving above is optional."


@callback(
    Output("fe-modal", "opened", allow_duplicate=True),
    Output("foods-changed", "data", allow_duplicate=True),
    Output("fe-error", "children", allow_duplicate=True),
    Output("library-view", "data", allow_duplicate=True),
    Input("fe-save", "n_clicks"),
    Input("fe-archive", "n_clicks"),
    State("fe-id", "data"),
    State("fe-name", "value"),
    State("fe-brand", "value"),
    State("fe-cats", "value"),
    State("fe-basis", "value"),
    State("fe-serving-label", "value"),
    State("fe-serving-grams", "value"),
    State({"type": "fe-nutrient", "key": ALL}, "value"),
    State("foods-changed", "data"),
    prevent_initial_call=True,
)
def save_food(
    _save, _archive, food_id, name, brand, categories, basis, s_label, s_grams, values, changed
):
    if ctx.triggered_id == "fe-archive":
        if food_id:
            with session_scope() as s:
                foods.archive_food(s, int(food_id))
        return False, (changed or 0) + 1, "", VIEW_LIST
    if not name or not name.strip():
        return no_update, no_update, "Give the food a name.", no_update
    entered = {
        n.key: (None if v in (None, "") else float(v))
        for n, v in zip(NUTRIENTS, values, strict=True)
    }
    grams = float(s_grams) if s_grams not in (None, "") else None
    servings = [(s_label or "1 serving", grams)] if grams else []
    if basis == BASIS_SERVING:
        if not grams:
            return (
                no_update,
                no_update,
                "Enter the serving size in grams (it's on the label).",
                no_update,
            )
        per100 = foods.per100_from_serving(entered, grams)
    else:
        per100 = entered
    try:
        with session_scope() as s:
            food = foods.save_custom_food(
                s,
                food_id=int(food_id) if food_id else None,
                name=name,
                brand=brand,
                per100=per100,
                servings=servings,
            )
            foods.set_categories(s, food.id, categories or [])
    except ValueError as e:
        return no_update, no_update, str(e), no_update
    return False, (changed or 0) + 1, "", VIEW_LIST


# --------------------------------------------------------------------------- recipe editor


def _ingredient_options(s) -> list[dict[str, str]]:
    items = foods.search_foods(s, "", sources=[FoodSource.CUSTOM, FoodSource.USDA], limit=500)
    return [
        {"value": str(f.id), "label": f.name + (f" ({f.brand})" if f.brand else "")} for f in items
    ]


EDITOR_FIELDS = [
    ("re-modal", "opened"),
    ("re-id", "data"),
    ("re-name", "value"),
    ("re-cats", "data"),
    ("re-cats", "value"),
    ("re-items", "data"),
    ("re-yield", "value"),
    ("re-servings", "value"),
    ("re-food", "data"),
    ("re-archive", "display"),
    ("re-error", "children"),
    ("re-modal", "title"),
    ("re-scan-msg", "children"),
    ("re-source", "data"),
]


def _editor_outputs() -> list[Output]:
    """What opening the recipe editor sets, in `_editor_values` order."""
    return [Output(i, p, allow_duplicate=True) for i, p in EDITOR_FIELDS]


def _editor_values(
    s,
    *,
    recipe_id: int | None = None,
    name: str = "",
    categories: list[str] | None = None,
    items: list[dict] | None = None,
    yield_g: float | None = None,
    servings: int | None = None,
    source: str | None = None,
) -> tuple:
    """The recipe editor, open: a new recipe unless `recipe_id` is given."""
    new = recipe_id is None
    return (
        True,
        recipe_id,
        name,
        foods.category_choices(s),
        categories or [],
        items or [],
        yield_g,
        servings,
        _ingredient_options(s),
        "none" if new else "block",
        "",
        "New recipe" if new else "Edit recipe",
        "",
        source,
    )


@callback(
    *_editor_outputs(),
    Input("add-by-hand", "n_clicks"),
    Input({"type": "food-edit", "index": ALL}, "n_clicks"),
    State("library-view", "data"),
    prevent_initial_call=True,
)
def open_recipe_editor(_new, _edit, view=VIEW_RECIPE):
    if ctx.triggered_id == "add-by-hand" and view != VIEW_RECIPE:
        raise PreventUpdate
    with session_scope() as s:
        if ctx.triggered_id == "add-by-hand":
            return _editor_values(s)
        clicked = triggered_click()
        if clicked is None:
            raise PreventUpdate
        recipe = foods.load_food(s, clicked["index"])
        if recipe is None or recipe.source is not FoodSource.RECIPE:
            raise PreventUpdate
        items = [
            {
                "food_id": it.ingredient_id,
                "name": it.ingredient.name,
                "grams": it.grams,
                "label": f"{it.grams:,.0f} g",
            }
            for it in recipe.recipe_items
        ]
        raw = sum(i["grams"] for i in items)
        yield_g = (
            recipe.recipe_yield_g
            if recipe.recipe_yield_g and abs(recipe.recipe_yield_g - raw) > 0.5
            else None
        )
        n_servings = (
            round(recipe.recipe_yield_g / recipe.servings[0].grams)
            if recipe.servings and recipe.recipe_yield_g
            else None
        )
        return _editor_values(
            s,
            recipe_id=recipe.id,
            name=recipe.name,
            categories=recipe.category_names,
            items=items,
            yield_g=yield_g,
            servings=n_servings,
        )


# --------------------------------------------------------------------------- described recipes


@callback(
    Output("library-view", "data"),
    Input("new-food", "n_clicks"),
    Input("new-recipe", "n_clicks"),
    Input("add-back", "n_clicks"),
    prevent_initial_call=True,
)
def change_view(*_clicks):
    return {"new-food": VIEW_FOOD, "new-recipe": VIEW_RECIPE}.get(ctx.triggered_id, VIEW_LIST)


@callback(
    Output("library-header", "display"),
    Output("library-list", "display"),
    Output("library-add", "display"),
    Output("add-title", "children"),
    Output("add-by-hand-text", "children"),
    Output("add-by-hand", "children"),
    Output("ai-mode", "data"),
    Output("ai-text", "placeholder"),
    Output("ai-help", "children"),
    Output("ai-go", "children"),
    Output("ai-save", "display"),
    Output("ai-recipe", "display"),
    Input("library-view", "data"),
)
def show_view(view):
    """The list, or the add view with the describe panel pointed at a food or a recipe."""
    add = ADD_VIEWS.get(view)
    if add is None:
        return "block", "block", "none", *[no_update] * 9
    mode = add["mode"]
    recipe = mode == "recipe"
    return (
        "none",
        "none",
        "flex",
        add["title"],
        add["by_hand_text"],
        add["by_hand"],
        mode,
        PLACEHOLDERS[mode],
        HELP[mode],
        GO_LABELS[mode],
        "none" if recipe else "block",
        "block" if recipe else "none",
    )


def recipe_name(text: str | None) -> str:
    """'Turkey chili' from 'Turkey chili: 1 lb ground turkey, …'; '' when there's no title."""
    first = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    title, colon, _rest = first.partition(":")
    title = title.strip()
    if not colon or not title or len(title) > 60 or title[0].isdigit():
        return ""
    return title


def recipe_servings(text: str | None) -> int | None:
    """6 from '… Makes 6 servings.' or 'serves 6'; None when the text doesn't say."""
    found = SERVINGS_TEXT.search(text or "")
    if not found:
        return None
    n = int(found.group(1) or found.group(2))
    return n if 0 < n <= 100 else None


def _ingredient_label(row: dict, original: dict | None, grams: float) -> str:
    """'2 cans (850 g)', or just the grams once the amount was changed in the review."""
    said = row.get("amount_label")
    unchanged = row.get("editable") or (
        original is not None and abs(float(original.get("grams") or 0) - grams) < 0.5
    )
    if said and unchanged and not GRAMS_TEXT.search(said):  # not '150 g (150 g)'
        return f"{said} ({grams:,.0f} g)"
    return f"{grams:,.0f} g"


@callback(
    Output("ai-items", "data", allow_duplicate=True),
    Output("ai-error", "children", allow_duplicate=True),
    *_editor_outputs(),
    Input("ai-recipe", "n_clicks"),
    *(State(i, p) for i, p in REVIEW_VALUES),
    *(State(i, "id") for i, _ in REVIEW_VALUES),
    State("ai-items", "data"),
    State("ai-text", "value"),
    prevent_initial_call=True,
)
def build_recipe(clicks, *args):
    """Save the reviewed ingredients as foods and open a new recipe made of them.

    The review stays (its rows now point at the saved foods, so building again
    doesn't add them twice) until the recipe is saved.
    """
    if not clicks:
        raise PreventUpdate
    values, ids = list(args[:N_REVIEW]), list(args[N_REVIEW : 2 * N_REVIEW])
    data, text = args[2 * N_REVIEW :]
    if not data:
        raise PreventUpdate
    chosen = chosen_rows(data, collect_edits(values, ids))
    if not chosen:
        note = dmc.Alert("Include at least one ingredient first.", color="orange", variant="light")
        return no_update, note, *[no_update] * len(EDITOR_FIELDS)
    originals = {r["key"]: r for r in data.get("items") or []}
    with session_scope() as s:
        saved = save_items(s, chosen)
        items = [
            {
                "food_id": saved[r["key"]].id,
                "name": saved[r["key"]].name,
                "grams": r["grams"],
                "label": _ingredient_label(r, originals.get(r["key"]), r["grams"]),
            }
            for r in chosen
            if r["key"] in saved
        ]
        swapped = as_library_rows(data, chosen, saved)
        editor = _editor_values(
            s,
            name=recipe_name(text),
            items=items,
            servings=recipe_servings(text),
            source=DESCRIBED,
        )
    return swapped, None, *editor


@callback(
    Output("re-usda-hit", "data"),
    Output("re-usda-hit", "display"),
    Output("re-usda-hits", "data"),
    Output("re-error", "children", allow_duplicate=True),
    Input("re-usda-btn", "n_clicks"),
    Input("re-usda-q", "n_submit"),
    State("re-usda-q", "value"),
    prevent_initial_call=True,
)
def recipe_usda_search(_c, _s, query):
    if not query:
        raise PreventUpdate
    try:
        hits = get_usda().search(query)
    except UsdaError as e:
        return [], "none", None, str(e)
    data = [{"value": str(h.fdc_id), "label": f"{h.name} ({h.data_type})"} for h in hits]
    return (
        data,
        "block" if data else "none",
        [h.to_dict() for h in hits],
        "" if data else "No USDA results.",
    )


@callback(
    Output("re-food", "data", allow_duplicate=True),
    Output("re-food", "value", allow_duplicate=True),
    Output("re-usda-hit", "display", allow_duplicate=True),
    Input("re-usda-hit", "value"),
    State("re-usda-hits", "data"),
    prevent_initial_call=True,
)
def recipe_pick_usda(fdc_id, hits):
    if not fdc_id or not hits:
        raise PreventUpdate
    hit_data = next((h for h in hits if str(h["fdc_id"]) == fdc_id), None)
    if hit_data is None:
        raise PreventUpdate
    hit = UsdaHit.from_dict(hit_data)
    with session_scope() as s:
        food = foods.cache_usda_food(s, hit, get_usda().servings_for(hit))
        food_id = food.id
        options = _ingredient_options(s)
    return options, str(food_id), "none"


clientside_callback(
    "function (n) { if (n) { window.gwcScanner.open({code: 're-scan-code', msg: 're-scan-msg'}); }"
    " return window.dash_clientside.no_update; }",
    Output("re-scan-js", "data"),
    Input("re-scan", "n_clicks"),
    prevent_initial_call=True,
)


def scan_message(scan: barcode.Scan) -> tuple[str, str]:
    """Text and color for the recipe builder's note on a scanned ingredient."""
    if scan.kind == "invalid":
        return "That isn't a valid product barcode. Try scanning it again.", "orange"
    shown = barcode.display(scan.gtin)
    if scan.kind == "saved":
        return f"{scan.food_name}: from your saved barcodes.", "dimmed"
    if scan.kind == "store":
        return (
            "That's the store's own label (deli, meat or bakery), so no database has it. "
            "Search for the food instead.",
            "orange",
        )
    match = scan.result.match
    if match is None:
        return (
            f"Neither USDA nor Open Food Facts has nutrition for barcode {shown}. Add it on "
            "Library › Describe or scan with Label, then pick it here.",
            "orange",
        )
    if match.source == "off":
        return (
            f"{match.name}: from Open Food Facts (crowd-sourced; check it against the package).",
            "dimmed",
        )
    return f"{match.name}: from USDA.", "dimmed"


@callback(
    Output("re-food", "data", allow_duplicate=True),
    Output("re-food", "value", allow_duplicate=True),
    Output("re-scan-msg", "children", allow_duplicate=True),
    Output("re-scan-msg", "c"),
    Input("re-scan-code", "data"),
    prevent_initial_call=True,
)
def recipe_scan(scanned):
    """Look up a scanned ingredient and select it; a new product is saved to the user's foods."""
    if not scanned or not scanned.get("code"):
        raise PreventUpdate
    with session_scope() as s:
        scan = barcode.resolve(s, scanned["code"], scanned.get("format"), get_usda(), get_off())
        text, color = scan_message(scan)
        food_id = scan.food_id
        match = scan.result.match if scan.result else None
        if match is not None:
            food_id = barcode.save_match(s, match, get_usda()).id
        if food_id is None:
            return no_update, no_update, text, color
        return _ingredient_options(s), str(food_id), text, color


@callback(
    Output("re-unit", "data"),
    Output("re-unit", "value"),
    Output("re-amount", "value"),
    Input("re-food", "value"),
    prevent_initial_call=True,
)
def recipe_food_units(food_id):
    if not food_id:
        return [], None, None
    with session_scope() as s:
        food = foods.load_food(s, int(food_id))
        if food is None:
            raise PreventUpdate
        unit, amount = foods.default_unit(food)
        return unit_select_data(food), unit, amount_text(amount)


@callback(
    Output("re-items", "data", allow_duplicate=True),
    Output("re-food", "value", allow_duplicate=True),
    Output("re-error", "children", allow_duplicate=True),
    Input("re-add", "n_clicks"),
    Input({"type": "re-rm", "index": ALL}, "n_clicks"),
    State("re-food", "value"),
    State("re-amount", "value"),
    State("re-unit", "value"),
    State("re-items", "data"),
    prevent_initial_call=True,
)
def recipe_items(_add, _rm, food_id, amount, unit, items):
    items = list(items or [])
    if ctx.triggered_id == "re-add":
        if not food_id or not amount or not unit:
            return no_update, no_update, "Pick an ingredient and amount first."
        try:
            amount = parse_amount(amount)
        except ValueError as e:
            return no_update, no_update, str(e)
        with session_scope() as s:
            food = foods.load_food(s, int(food_id))
            option = foods.resolve_unit(food, unit)
            grams = amount * option.grams
            label = unit_label(amount, option.label)
            items.append({"food_id": food.id, "name": food.name, "grams": grams, "label": label})
        return items, None, ""
    clicked = triggered_click()
    if clicked is None:
        raise PreventUpdate
    del items[clicked["index"]]
    return items, no_update, ""


@callback(
    Output("re-items-list", "children"),
    Output("re-totals", "children"),
    Input("re-items", "data"),
    Input("re-yield", "value"),
    Input("re-servings", "value"),
)
def recipe_preview(items, yield_g, n_servings):
    items = items or []
    rows = [
        dmc.Group(
            [
                dmc.Text(f"{it['name']} — {it['label']}", size="sm", flex=1, lineClamp=1),
                dmc.ActionIcon(
                    icon("tabler:x", 14),
                    id={"type": "re-rm", "index": i},
                    variant="subtle",
                    color="gray",
                    size="sm",
                ),
            ],
            wrap="nowrap",
        )
        for i, it in enumerate(items)
    ] or [dmc.Text("No ingredients yet.", size="sm", c="dimmed")]
    if not items:
        return rows, "Totals appear as you add ingredients."
    with session_scope() as s:
        totals, raw = foods.recipe_totals(s, [(it["food_id"], it["grams"]) for it in items])
    final = float(yield_g) if yield_g else raw
    text = f"Whole recipe ({final:,.0f} g): " + preview_line(totals)
    if n_servings:
        per = {k: v / float(n_servings) for k, v in totals.items()}
        text += f"  |  Per serving ({final / float(n_servings):,.0f} g): {per['kcal']:,.0f} kcal"
    return rows, text


CLEARED_REVIEW = 6  # outputs after the first four that empty the describe panel


@callback(
    Output("re-modal", "opened", allow_duplicate=True),
    Output("foods-changed", "data", allow_duplicate=True),
    Output("re-error", "children", allow_duplicate=True),
    Output("foods-kind", "value"),
    Output("ai-items", "data", allow_duplicate=True),
    Output("ai-edits", "data", allow_duplicate=True),
    Output("ai-text", "value", allow_duplicate=True),
    Output("ai-photo", "data", allow_duplicate=True),
    Output("library-view", "data", allow_duplicate=True),
    Output("re-source", "data", allow_duplicate=True),
    Input("re-save", "n_clicks"),
    Input("re-archive", "n_clicks"),
    State("re-id", "data"),
    State("re-name", "value"),
    State("re-cats", "value"),
    State("re-items", "data"),
    State("re-yield", "value"),
    State("re-servings", "value"),
    State("foods-changed", "data"),
    State("re-source", "data"),
    prevent_initial_call=True,
)
def save_recipe(
    _save, _archive, recipe_id, name, categories, items, yield_g, n_servings, changed, source=None
):
    keep = (no_update,) * CLEARED_REVIEW
    if ctx.triggered_id == "re-archive":
        if recipe_id:
            with session_scope() as s:
                foods.archive_food(s, int(recipe_id))
        return False, (changed or 0) + 1, "", "recipe", *keep  # removed from the list
    if not name or not name.strip():
        return no_update, no_update, "Give the recipe a name.", no_update, *keep
    try:
        with session_scope() as s:
            recipe = foods.save_recipe(
                s,
                food_id=int(recipe_id) if recipe_id else None,
                name=name,
                items=[(it["food_id"], it["grams"]) for it in items or []],
                yield_g=float(yield_g) if yield_g else None,
                servings=int(n_servings) if n_servings else None,
            )
            foods.set_categories(s, recipe.id, categories or [])
    except ValueError as e:
        return no_update, no_update, str(e), no_update, *keep
    # A described recipe is done with its review: empty the panel and show the new recipe.
    # Back to the list; a described recipe is also done with its review, so empty the panel.
    if source == DESCRIBED:
        after = (None, {}, "", None, VIEW_LIST, None)
    else:
        after = (no_update,) * 4 + (VIEW_LIST, no_update)
    return False, (changed or 0) + 1, "", "recipe", *after


dash.register_page(
    __name__,
    path="/library",
    redirect_from=["/foods"],
    name="Library",
    title="Library · Weight Coach",
    order=3,
    layout=layout,
)
