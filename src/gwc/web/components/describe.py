"""Describe or scan food: how new food comes in, on the Log, Ask and Library pages.

Claude itemizes a description (and an optional plate photo), matching each item to
the user's library, USDA or a chain's published nutrition. A barcode, scanned or
typed into the description box, is looked up in the library, USDA's branded foods
and Open Food Facts; a Nutrition Facts photo is read by Claude. Each adds rows to
one review list, and the page's mode decides what its buttons do with them:

- "log": log the included rows; each can also be added to the library (off by default).
- "ask": show how the rows would change today's totals, then log or save them.
- "library": save the included rows to the library.
- "recipe": the included rows become a recipe's ingredients (pages/library.py builds it).
- "measure": the included rows join a meal weighed before and after eating, their amounts
  being what's there at the start (components/measured.py adds them).

The user can reply to what Claude found: question a number, change an item or answer
a question it asked. Claude returns only what changes, and nothing is logged until
they press Log. Any published row can also take the user's own numbers, and the
entry's note keeps both.

Rows matched to a record scale with their grams input. Rows without one (Claude's
estimates, restaurant items it couldn't find, labels) show nutrient inputs for one
portion, times a portion count. Edits are kept in `ai-edits`, so adding a row
re-renders the list without losing them.

assets/scanner.js does the camera and photo work: a plate photo, taken with the camera
or picked from the gallery, is downscaled into `ai-photo` and only goes to the server
when Itemize is pressed; a scanned code goes to `ai-scan-code` and a label photo to
`ai-label-photo`.
"""

import re
from datetime import date, datetime
from urllib.parse import urlparse

import dash_mantine_components as dmc
from dash import ALL, Input, Output, State, callback, clientside_callback, ctx, dcc, no_update
from dash.exceptions import PreventUpdate

from gwc.analysis.food_day import current_food_day, food_days_around
from gwc.analysis.targets import day_targets
from gwc.coach.jobs import get_jobs
from gwc.coach.label import read_label
from gwc.coach.parse import (
    confirm_items,
    default_eaten_at,
    first_eaten_at,
    item_nutrients,
    label_row,
    library_row,
    match_row,
    override_row,
    parse_description,
    reply_to_review,
    retime,
    save_items,
)
from gwc.db.session import session_scope
from gwc.nutrition import barcode, certainty, foods, log
from gwc.nutrition.nutrients import BY_KEY, NUTRIENT_KEYS, add, per100_of, zero
from gwc.nutrition.service import get_off, get_usda
from gwc.web.components.common import (
    chat_bubble,
    from_picker,
    icon,
    now,
    to_picker,
    triggered_click,
    tz,
    when_inputs,
)
from gwc.web.components.nutrient_bars import nutrient_bars

POLL_MS = 1000
SOURCE_LABELS = {
    "my_food": "Library",
    "usda": "USDA",
    "restaurant": "Restaurant",
    "estimate": "Estimate",
    "barcode": "Barcode",
    "label": "Label",
    "user": "Your numbers",
}
SOURCE_COLORS = {
    "my_food": "brand",
    "usda": "blue",
    "restaurant": "violet",
    "estimate": "orange",
    "barcode": "cyan",
    "label": "teal",
    "user": "grape",
}
SHORT_LABELS = {"kcal": "Calories", "sodium_mg": "Sodium (mg)"}
BARCODE_TEXT = re.compile(r"\d{8,14}")
WEIGHT_TEXT = re.compile(r"[\d.,]+ ?(g|oz)")  # an amount that's a weight, not a serving

PLACEHOLDERS = {
    "log": "e.g. 2 scrambled eggs in butter and a slice of sourdough at 1:30am, plus a large "
    "black coffee — or a Chipotle chicken burrito bowl, no cheese",
    "ask": "e.g. a Chick-fil-A spicy deluxe sandwich and medium fries — or 2 slices of "
    "pepperoni pizza",
    "library": "e.g. Fage 2% Greek yogurt, or a Panera broccoli cheddar soup in a bread bowl",
    "measure": "e.g. 60 g Honey Nut Cheerios and 300 g 2% milk",
    "recipe": "e.g. Turkey chili: 1 lb 93% lean ground turkey, 2 cans kidney beans (drained), "
    "1 can diced tomatoes, 1 onion, 1 tbsp olive oil, 2 tbsp chili powder. Makes 6 servings.",
}
HELP = {
    "log": "Claude matches each item to your library or USDA, and looks up chain restaurant "
    "items on the chain's site. For a place without published nutrition, take a photo of your "
    "plate, or pick one from your gallery. Food someone else made works the same way: guess, and "
    "mark how sure you are, rather than skipping it. For packaged food, scan the barcode (or type "
    "its number above) or photograph the Nutrition Facts. Nothing is logged until you confirm, "
    "and an item joins your library only if you tick Add to library.",
    "ask": "Look up food the same way as logging it: describe it, add a photo, scan the "
    "barcode or photograph the label. Nothing is logged or saved unless you choose to.",
    "library": "Describe a food, scan its barcode (or type its number above) or photograph its "
    "Nutrition Facts. Check the numbers, then save. Rename or categorize it in the list "
    "afterwards.",
    "measure": "Describe what you're about to eat, with the starting weights if you have them, or "
    "scan it. Check the items, then Add to meal: that saves them, and you can come back to enter "
    "what's left. An item joins your library only if you tick Add to library.",
    "recipe": "List the ingredients with the amounts for the whole batch, or scan their "
    "barcodes or photograph their labels. Claude matches each to your library or USDA. Check "
    "the amounts, then Build recipe to name it and set servings. Ingredients that aren't in "
    "your library yet are added to it.",
}
GO_LABELS = {
    "log": "Itemize",
    "ask": "Look up",
    "library": "Look up",
    "recipe": "Itemize",
    "measure": "Itemize",
}


def _input_button(label: str, id: str, icon_name: str) -> dmc.Button:
    return dmc.Button(
        label,
        id=id,
        variant="default",
        size="sm",
        px=10,
        leftSection=icon(icon_name, 16),
    )


def describe_panel(mode: str, day: date | None = None) -> dmc.Stack:
    """The describe-or-scan input and its review list; `day` is a past food day to log into."""
    actions = [dmc.Button("Discard", id="ai-discard", variant="subtle", color="gray")]
    actions.append(
        dmc.Button(
            "Save to library",
            id="ai-save",
            variant="light" if mode == "ask" else "filled",
            leftSection=icon("tabler:books", 16),
            **({"display": "none"} if mode in ("log", "recipe", "measure") else {}),
        )
    )
    actions.append(
        dmc.Button(
            "Build recipe",
            id="ai-recipe",
            leftSection=icon("tabler:chef-hat", 16),
            **({"display": "none"} if mode != "recipe" else {}),
        )
    )
    actions.append(
        dmc.Button(
            "Add to meal",
            id="ai-meal",
            leftSection=icon("tabler:scale", 16),
            **({"display": "none"} if mode != "measure" else {}),
        )
    )
    actions.append(
        dmc.Button(
            "Log items",
            id="ai-confirm",
            leftSection=icon("tabler:check", 16),
            **({"display": "none"} if mode in ("library", "recipe", "measure") else {}),
        )
    )
    return dmc.Stack(
        [
            dmc.Alert(
                id="ai-result",
                color="brand",
                variant="light",
                display="none",
                withCloseButton=True,
                icon=icon("tabler:circle-check"),
            ),
            dmc.Textarea(
                id="ai-text",
                placeholder=PLACEHOLDERS[mode],
                autosize=True,
                minRows=3,
                maxRows=8,
            ),
            dmc.Group(
                [
                    dmc.Image(id="ai-photo-img", h=72, w="auto", radius="sm"),
                    dmc.Button(
                        "Remove photo",
                        id="ai-photo-clear",
                        variant="subtle",
                        color="gray",
                        size="xs",
                        leftSection=icon("tabler:x", 14),
                    ),
                ],
                id="ai-photo-preview",
                gap="xs",
                display="none",
            ),
            dmc.Text(id="ai-msg", size="sm", c="orange"),
            dmc.Group(
                [
                    dmc.Group(
                        [
                            dmc.Group(
                                [
                                    _input_button("Plate", "ai-photo-open", "tabler:camera"),
                                    dmc.ActionIcon(
                                        icon("tabler:photo", 18),
                                        id="ai-photo-gallery",
                                        variant="default",
                                        size=36,  # as tall as the buttons beside it
                                        **{"aria-label": "Choose a plate photo from the gallery"},
                                    ),
                                ],
                                gap=4,
                                wrap="nowrap",
                                # Not how a library food or a recipe comes in.
                                **(
                                    {} if mode in ("log", "ask", "measure") else {"display": "none"}
                                ),
                            ),
                            _input_button("Barcode", "ai-scan-open", "tabler:barcode"),
                            _input_button("Label", "ai-label-open", "tabler:file-description"),
                        ],
                        gap=6,
                    ),
                    dmc.Button(
                        GO_LABELS[mode],
                        id="ai-go",
                        leftSection=icon("tabler:sparkles", 16),
                        ml="auto",  # stays on the right when it wraps on a phone
                    ),
                ],
                justify="space-between",
                gap="xs",
            ),
            dmc.Text(HELP[mode], id="ai-help", size="xs", c="dimmed"),
            dmc.Stack(id="ai-review", gap="xs"),
            dmc.Stack(
                [
                    dmc.Stack(id="ai-thread", gap="xs"),
                    dmc.Group(id="ai-options", gap="xs"),
                    dmc.Group(
                        [
                            dmc.Textarea(
                                id="ai-reply",
                                placeholder="Question a number, change an item, or answer…",
                                autosize=True,
                                minRows=1,
                                maxRows=5,
                                flex=1,
                            ),
                            dmc.ActionIcon(
                                icon("tabler:send", 18),
                                id="ai-reply-send",
                                size="lg",
                                **{"aria-label": "Send reply"},
                            ),
                        ],
                        wrap="nowrap",
                        align="flex-end",
                        gap="xs",
                    ),
                ],
                id="ai-discuss",
                gap="xs",
                display="none",
            ),
            dmc.Group(
                [dmc.Loader(size="xs"), dmc.Text(id="ai-activity", size="sm", c="dimmed")],
                id="ai-status",
                gap="xs",
                display="none",
            ),
            dmc.Box(id="ai-error"),
            dmc.Box(when_inputs("ai"), id="ai-when", display="none"),
            dmc.Box(id="ai-effect"),
            dmc.Group(
                [
                    dmc.Text(
                        id="ai-total",
                        size="sm",
                        fw=600,
                        **({"display": "none"} if mode == "measure" else {}),
                    ),
                    dmc.Group(actions, gap="xs", justify="flex-end"),
                ],
                id="ai-actions",
                justify="space-between",
                display="none",
            ),
            dcc.Store(id="ai-mode", data=mode),
            dcc.Store(id="ai-day", data=day.isoformat() if day else None),
            dcc.Store(id="ai-job"),  # {"id", "kind": "parse" | "reply" | "label"}
            # {"items": [review rows], "message", "question", "thread" (for Claude), "chat"}
            dcc.Store(id="ai-items"),
            dcc.Store(id="ai-edits", data={}),  # {row key: what's entered in its inputs}
            dcc.Store(id="ai-first"),  # the earliest row's time, last put in the picker
            dcc.Store(id="ai-today"),  # {"so_far", "targets"}, for Ask's preview
            dcc.Store(id="ai-photo"),  # {"image": data URL, "nonce"}
            dcc.Store(id="ai-label-photo"),
            dcc.Store(id="ai-scan-code"),
            dcc.Store(id="ai-scan-target"),  # {"gtin", "hint"}: the code a label photo is for
            dcc.Store(id="ai-js"),
            dcc.Store(id="ai-done", data=0),  # bumped after logging or saving
            dcc.Interval(id="ai-poll", interval=POLL_MS, disabled=True),
        ],
        gap="sm",
    )


# --------------------------------------------------------------------------- review cards


def prefill(row: dict) -> dict[str, float | None]:
    """An editable row's starting values: one portion's numbers (a label, Claude's estimate)."""
    if row.get("per_serving"):
        return {k: row["per_serving"].get(k) for k in NUTRIENT_KEYS}
    if not row.get("per100"):
        return dict.fromkeys(NUTRIENT_KEYS)
    totals = item_nutrients(row)
    return {k: round(totals[k], BY_KEY[k].decimals) for k in NUTRIENT_KEYS}


def _host(url: str) -> str:
    return urlparse(url).netloc.removeprefix("www.") or "source"


def _override_line(row: dict) -> dmc.Text:
    override = row.get("override") or {}
    text = "Your numbers"
    if override.get("said_source"):
        text += f", from {override['said_source']}"
    text += "."
    if override.get("published_kcal"):
        text += f" Published: {override['published_kcal']:,.0f} kcal"
        if override.get("published_source"):
            text += f" ({override['published_source']})"
        text += "."
    return dmc.Text(text, size="xs", c="grape")


def _source_line(row: dict) -> dmc.Text | dmc.Group | None:
    rest = row.get("restaurant") or {}
    match = row.get("match") or {}
    if row.get("source") == "user":
        return _override_line(row)
    if row.get("source") == "restaurant" and rest.get("source_url"):
        official = rest.get("source_kind") == "official"
        parts = [
            dmc.Text(
                "Official nutrition:" if official else "Third-party nutrition:",
                size="xs",
                c="violet" if official else "orange",
            ),
            dmc.Anchor(
                _host(rest["source_url"]), href=rest["source_url"], target="_blank", size="xs"
            ),
        ]
        if not official and rest.get("official_url"):
            parts += [
                dmc.Text("· compare with the official", size="xs", c="dimmed"),
                dmc.Anchor(
                    _host(rest["official_url"]),
                    href=rest["official_url"],
                    target="_blank",
                    size="xs",
                ),
            ]
        return dmc.Group(parts, gap=4)
    if match.get("source") == "off":
        return dmc.Group(
            [
                dmc.Text(
                    "From Open Food Facts (crowd-sourced): check it against the package.",
                    size="xs",
                    c="orange",
                ),
                dmc.Anchor("View", href=match.get("url"), target="_blank", size="xs"),
            ],
            gap=6,
        )
    if match:
        return dmc.Text(
            "From USDA's branded foods. Not right? Photograph the label instead.",
            size="xs",
            c="dimmed",
        )
    if row.get("source") == "label":
        text = "Read from the label: check it against the package. Numbers are for one serving."
        if row.get("label_message"):
            text = f"{row['label_message']} {text}"
        return dmc.Text(text, size="xs", c="orange")
    if not row.get("editable"):
        return None
    if rest:
        text = f"Couldn't find published numbers from {rest['chain']}. "
        text += (
            "Check Claude's estimate below against the menu or receipt."
            if row.get("per100")
            else "Enter them from the menu or receipt."
        )
    elif row.get("per100"):
        text = "Claude's estimate (no matching food record). Correct anything that's off."
    else:
        text = "No matching food. Enter its nutrients, or leave it out."
    return dmc.Text(text, size="xs", c="orange")


def _nutrient_inputs(row: dict, entered: dict) -> dmc.SimpleGrid:
    values = {**prefill(row), **entered}
    return dmc.SimpleGrid(
        [
            dmc.NumberInput(
                id={"type": "ai-nut", "index": row["key"], "key": k},
                label=SHORT_LABELS.get(k, f"{BY_KEY[k].label} (g)"),
                value=values[k],
                min=0,
                size="xs",
                hideControls=True,
                inputProps={"inputMode": "decimal"},
            )
            for k in NUTRIENT_KEYS
        ],
        cols={"base": 2, "sm": 4},
        spacing="xs",
        verticalSpacing=4,
    )


def _later(when: datetime, first: datetime) -> str | None:
    """'45 min later', '1 h 30 min later': how long after the first item this one was eaten."""
    minutes = round((when - first).total_seconds() / 60)
    if minutes <= 0:
        return None
    hours, minutes = divmod(minutes, 60)
    parts = ([f"{hours} h"] if hours else []) + ([f"{minutes} min"] if minutes else [])
    return " ".join(parts) + " later"


def _checks(row: dict, mode: str, edit: dict, include: dmc.Checkbox) -> dmc.Group:
    """Include, plus Add to library when logging (a library food is already there)."""
    children = [include]
    if row.get("source") == "my_food":
        if mode != "ask":
            children.append(dmc.Text("In your library", size="xs", c="dimmed"))
    elif mode in ("log", "measure"):
        children.append(
            dmc.Checkbox(
                id={"type": "ai-save-row", "index": row["key"]},
                label="Add to library",
                checked=bool(edit.get("save")),
                size="xs",
            )
        )
    return dmc.Group(children, gap="md")


def _certainty_select(row: dict, edit: dict) -> dmc.Select:
    """How sure the row's calories are, starting from Claude's judgment."""
    return dmc.Select(
        id={"type": "ai-certainty", "index": row["key"]},
        data=certainty.OPTIONS,
        value=edit.get("certainty") or row.get("certainty") or certainty.NORMAL,
        allowDeselect=False,
        size="xs",
        w=178,  # leaves room for the button beside it on a phone
        **{"aria-label": "How sure are these calories?"},
    )


def portion_text(row: dict) -> str:
    """What an editable row's nutrients are for: '1 bowl (350 g)', '350 g', '1 serving'."""
    label, grams = row["amount_label"], row.get("grams")
    if not grams:
        return label
    return f"{grams:,.0f} g" if WEIGHT_TEXT.fullmatch(label) else f"{label} ({grams:,.0f} g)"


def _start_input(row: dict, edit: dict) -> dmc.Group:
    """Before & after: what's there at the start, blank unless the user said how much.

    A weight, or a number of portions when a portion's weight isn't known.
    """
    said = row.get("origin") == "parse" and row.get("amount_given", True)
    if row.get("editable") and not row.get("grams"):
        field = dmc.TextInput(
            id={"type": "ai-count", "index": row["key"]},
            value=edit.get("count", "1"),
            w=64,
            size="xs",
            inputProps={"autoComplete": "off", "aria-label": "Portions at the start"},
        )
        after = f"× {row['amount_label']}"
    else:
        grams = edit.get("grams", row["grams"])
        if not said and grams == row["grams"]:
            grams = None  # Claude's or the label's serving, not something weighed
        field = dmc.NumberInput(
            id={"type": "ai-grams", "index": row["key"]},
            value=grams,
            min=0,
            step=5,
            suffix=" g",
            w=96,
            size="xs",
            placeholder="? g",
            inputProps={"inputMode": "decimal", "aria-label": "Starting weight"},
        )
        after = None
    return dmc.Group(
        [
            dmc.Text("Start", size="xs", fw=500),
            field,
            *([dmc.Text(after, size="xs", c="dimmed")] if after else []),
        ],
        gap=6,
        wrap="nowrap",
    )


def _item_card(row: dict, first: datetime, mode: str, edit: dict) -> dmc.Paper:
    key, source, error = row["key"], row.get("source"), row.get("error")
    editable = row.get("editable")
    not_found = editable and not row.get("per100") and not row.get("per_serving")
    header = [
        dmc.Text(row["name"], size="sm", fw=600, lineClamp=2, flex=1),
        dmc.Badge(
            "No match" if error else "Not found" if not_found else SOURCE_LABELS.get(source, "?"),
            color="red" if error else SOURCE_COLORS.get(source, "red"),
            variant="light",
            size="sm",
        ),
    ]
    later = _later(datetime.fromisoformat(row["eaten_at"]), first)
    said = row.get("description")
    if said and row.get("origin") == "parse":
        said = f"“{said}”"
    detail = " · ".join(x for x in (said, row["amount_label"], later) if x)
    include = dmc.Checkbox(
        id={"type": "ai-include", "index": key},
        label="Include",
        checked=edit.get("include", not error and not not_found),
        disabled=bool(error),
        size="xs",
    )
    children = [dmc.Group(header, wrap="nowrap", gap="xs"), dmc.Text(detail, size="xs", c="dimmed")]
    if error:
        children.append(
            dmc.Text(f"{error} Describe it differently, or scan it instead.", size="xs", c="red")
        )
        children.append(dmc.Box(include, display="none"))
        return dmc.Paper(dmc.Stack(children, gap=4), p="xs", withBorder=True)
    line = _source_line(row)
    if line is not None:
        children.append(line)
    if row.get("basis"):
        children.append(dmc.Text(row["basis"], size="xs", c="dimmed"))
    logs = mode in (
        "log",
        "ask",
        "measure",
    )  # a library food or an ingredient has no guessed portion
    sure = _certainty_select(row, edit) if logs else None
    if editable:
        if mode == "measure":
            text = f"Nutrition for {portion_text(row)}:"
            children.append(dmc.Text(text, size="xs", c="dimmed"))
        children.append(_nutrient_inputs(row, edit.get("nuts") or {}))
        if mode == "measure":  # every weight input needs a line for update_totals to fill
            if row.get("grams"):
                line = dmc.Text(id={"type": "ai-kcal", "index": key}, display="none")
                children.append(line)
            portions = _start_input(row, edit)
        else:
            portions = dmc.Group(
                [
                    dmc.TextInput(
                        id={"type": "ai-count", "index": key},
                        value=edit.get("count", "1"),
                        w=64,
                        size="xs",
                        inputProps={"autoComplete": "off", "aria-label": "Portions"},
                    ),
                    dmc.Text(f"× {row['amount_label']}", size="xs", c="dimmed"),
                ],
                gap=6,
                wrap="nowrap",
            )
        checks = _checks(row, mode, edit, include)
        children.append(dmc.Group([portions, checks], justify="space-between"))
        if sure is not None:
            children.append(sure)
    else:
        children.append(dmc.Text(id={"type": "ai-kcal", "index": key}, size="xs", c="dimmed"))
        if mode == "measure":
            amount = _start_input(row, edit)
        else:
            amount = dmc.NumberInput(
                id={"type": "ai-grams", "index": key},
                value=row["grams"] if edit.get("grams") is None else edit["grams"],
                min=0,
                step=5,
                suffix=" g",
                w=120,
                size="xs",
                inputProps={"inputMode": "decimal"},
            )
        checks = _checks(row, mode, edit, include)
        children.append(dmc.Group([amount, checks], justify="space-between"))
        children.append(
            dmc.Group(
                [
                    *([sure] if sure is not None else []),
                    dmc.Button(
                        "Use my own numbers",
                        id={"type": "ai-override", "index": key},
                        variant="subtle",
                        color="gray",
                        size="compact-xs",
                        ml="auto",
                    ),
                ],
                gap="xs",
            )
        )
    return dmc.Paper(dmc.Stack(children, gap=4), p="xs", withBorder=True)


# --------------------------------------------------------------------------- inputs


clientside_callback(
    "function (n) { if (n) { window.gwcScanner.pickPhoto("
    "{store: 'ai-photo', msg: 'ai-msg', camera: true}); }"
    " return window.dash_clientside.no_update; }",
    Output("ai-js", "data"),
    Input("ai-photo-open", "n_clicks"),
    prevent_initial_call=True,
)

clientside_callback(
    "function (n) { if (n) { window.gwcScanner.pickPhoto("
    "{store: 'ai-photo', msg: 'ai-msg', camera: false}); }"
    " return window.dash_clientside.no_update; }",
    Output("ai-js", "data", allow_duplicate=True),
    Input("ai-photo-gallery", "n_clicks"),
    prevent_initial_call=True,
)

clientside_callback(
    "function (n) { if (n) { window.gwcScanner.open({code: 'ai-scan-code', msg: 'ai-msg'}); }"
    " return window.dash_clientside.no_update; }",
    Output("ai-js", "data", allow_duplicate=True),
    Input("ai-scan-open", "n_clicks"),
    prevent_initial_call=True,
)

clientside_callback(
    "function (n) { if (n) { window.gwcScanner.pickPhoto("
    "{store: 'ai-label-photo', msg: 'ai-msg', camera: true}); }"
    " return window.dash_clientside.no_update; }",
    Output("ai-js", "data", allow_duplicate=True),
    Input("ai-label-open", "n_clicks"),
    prevent_initial_call=True,
)

clientside_callback(
    "function (photo) { const src = photo && photo.image;"
    " return [src || null, src ? 'flex' : 'none']; }",
    Output("ai-photo-img", "src"),
    Output("ai-photo-preview", "display"),
    Input("ai-photo", "data"),
)

clientside_callback(
    "function (n) { return n ? null : window.dash_clientside.no_update; }",
    Output("ai-photo", "data", allow_duplicate=True),
    Input("ai-photo-clear", "n_clicks"),
    prevent_initial_call=True,
)


def _day(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


def _default_at(day_value: str | None) -> datetime:
    return default_eaten_at(_day(day_value), tz(), now())


def append_rows(
    data: dict | None, rows: list[dict], replace_origin: str | None = None
) -> dict[str, object]:
    """The review list plus `rows`, re-keyed so a key is never reused (edits are kept by key).

    `replace_origin` drops earlier rows from the same source, so itemizing again
    replaces what the last description gave rather than adding to it.
    """
    data = data or {"items": [], "message": None}
    old = data.get("items") or []
    kept = [r for r in old if not replace_origin or r.get("origin") != replace_origin]
    start = max((r["key"] for r in old), default=-1) + 1
    return {**data, "items": kept + [{**r, "key": start + i} for i, r in enumerate(rows)]}


def apply_reply(data: dict | None, result: dict) -> dict:
    """Claude's answer to a reply: replaced rows change in place, untouched rows stay as they are.

    New rows get new keys, so what the user entered for a replaced row doesn't carry over
    to different numbers, while edits to every other row are kept.
    """
    data = data or {"items": []}
    old = data.get("items") or []
    start = max((r["key"] for r in old), default=-1) + 1
    new = [{**r, "key": start + i} for i, r in enumerate(result.get("items") or [])]
    remove = set(result.get("remove_keys") or [])
    replaces = {r["replaces_key"]: r for r in new if r.get("replaces_key") is not None}
    items, placed = [], set()
    for row in old:
        if row["key"] in replaces:
            replacement = replaces[row["key"]]
            items.append(replacement)
            placed.add(replacement["key"])
        elif row["key"] not in remove:
            items.append(row)
    items += [r for r in new if r["key"] not in placed]
    return {
        **data,
        "items": items,
        "message": result.get("message"),
        "question": result.get("question"),
        "thread": result.get("thread"),
        "chat": result.get("chat"),
    }


def _note(text: str, color: str = "gray", title: str | None = None) -> dmc.Alert:
    return dmc.Alert(text, title=title, color=color, variant="light")


def lookup_barcode(raw: str, fmt: str | None, data: dict | None, day_value: str | None) -> tuple:
    """(new review data or no_update, a note for `ai-error`, the scan target)."""
    at = _default_at(day_value)
    with session_scope() as s:
        scan = barcode.resolve(s, raw, fmt, get_usda(), get_off())
        if scan.kind == "saved":
            row = library_row(foods.load_food(s, scan.food_id), at)
            return append_rows(data, [row]), None, None
    if scan.kind == "invalid":
        text = f"“{raw.strip()}” isn't a valid product barcode. Check the digits, or scan it again."
        return no_update, _note(text, "orange"), None
    if scan.kind == "store":
        text = (
            "This is the store's own label (deli, meat or bakery), so no database has it. "
            "Photograph the label, or describe the food."
        )
        return no_update, _note(text, "orange"), None
    result = scan.result
    target = {"gtin": scan.gtin, "hint": result.name_hint}
    problems = [dmc.Text(p, size="xs", c="dimmed") for p in result.problems]
    if result.match is None:
        found = f" ({result.name_hint})" if result.name_hint else ""
        note = _note(
            f"Neither USDA nor Open Food Facts has nutrition for barcode "
            f"{barcode.display(scan.gtin)}{found}. Photograph its Nutrition Facts with Label; "
            "if you add it to your library, this barcode will find it next time.",
            "orange",
            "Not found",
        )
        return no_update, dmc.Stack([note, *problems], gap=4), target
    note = dmc.Stack(problems, gap=4) if problems else None
    return append_rows(data, [match_row(result.match, at)]), note, target


@callback(
    Output("ai-job", "data"),
    Output("ai-poll", "disabled"),
    Output("ai-status", "display"),
    Output("ai-activity", "children"),
    Output("ai-error", "children"),
    Output("ai-items", "data", allow_duplicate=True),
    Output("ai-scan-target", "data"),
    Output("ai-text", "value", allow_duplicate=True),
    Input("ai-go", "n_clicks"),
    State("ai-text", "value"),
    State("ai-photo", "data"),
    State("ai-items", "data"),
    State("ai-day", "data"),
    State("ai-mode", "data"),
    prevent_initial_call=True,
)
def start_parse(_clicks, text, photo, data, day_value, mode=None):
    text = (text or "").strip()
    image = (photo or {}).get("image")
    if not text and not image:
        hint = "Describe the food, add a photo of it, or scan its barcode first."
        return (no_update, True, "none", "", dmc.Text(hint, size="sm"), *[no_update] * 3)
    if not image and BARCODE_TEXT.fullmatch(text):
        items, note, target = lookup_barcode(text, None, data, day_value)
        found = items is not no_update
        return no_update, True, "none", "", note, items, target, "" if found else no_update
    zone, at, day = tz(), now(), _day(day_value)
    recipe, measured = mode == "recipe", mode == "measure"
    job = get_jobs().start(
        "parse", lambda j: parse_description(text, zone, at, j, image, day, recipe, measured)
    )
    activity = "Looking at your photo…" if image else "Reading your description…"
    job_ref = {"id": job.id, "kind": "parse"}
    return job_ref, False, "flex", activity, None, no_update, no_update, no_update


@callback(
    Output("ai-job", "data", allow_duplicate=True),
    Output("ai-poll", "disabled", allow_duplicate=True),
    Output("ai-status", "display", allow_duplicate=True),
    Output("ai-activity", "children", allow_duplicate=True),
    Output("ai-error", "children", allow_duplicate=True),
    Input("ai-reply-send", "n_clicks"),
    Input({"type": "ai-option", "index": ALL}, "n_clicks"),
    State("ai-reply", "value"),
    State("ai-items", "data"),
    State("ai-edits", "data"),
    State("ai-photo", "data"),
    State("ai-day", "data"),
    State("ai-job", "data"),
    prevent_initial_call=True,
)
def start_reply(_send, _options, text, data, edits, photo, day_value, job_ref):
    """Send the user's reply, typed or a tapped answer, with the list as it stands now."""
    data = data or {}
    if ctx.triggered_id == "ai-reply-send":
        if not ctx.triggered[0].get("value"):
            raise PreventUpdate
    else:
        clicked = triggered_click()
        options = (data.get("question") or {}).get("options") or []
        if clicked is None or clicked["index"] >= len(options):
            raise PreventUpdate
        text = options[clicked["index"]]
    text = (text or "").strip()
    current = get_jobs().get((job_ref or {}).get("id"))
    if not text or not data.get("thread") or (current is not None and current.running):
        raise PreventUpdate
    zone, at, day = tz(), now(), _day(day_value)
    image = (photo or {}).get("image")
    job = get_jobs().start(
        "parse",
        lambda j: reply_to_review(
            data["thread"],
            data.get("chat") or [],
            text,
            data.get("items") or [],
            edits or {},
            zone,
            at,
            j,
            image,
            day,
        ),
    )
    return {"id": job.id, "kind": "reply"}, False, "flex", "Reading your reply…", None


@callback(
    Output("ai-items", "data", allow_duplicate=True),
    Input({"type": "ai-override", "index": ALL}, "n_clicks"),
    State("ai-items", "data"),
    State("ai-edits", "data"),
    prevent_initial_call=True,
)
def use_own_numbers(_clicks, data, edits):
    """Open a row's numbers for typing, remembering the published ones they replace."""
    clicked = triggered_click()
    if clicked is None or not data:
        raise PreventUpdate
    key = clicked["index"]
    grams = (edits or {}).get(str(key), {}).get("grams")
    items = [override_row(r, grams) if r["key"] == key else r for r in data.get("items") or []]
    return {**data, "items": items}


@callback(
    Output("ai-items", "data", allow_duplicate=True),
    Output("ai-error", "children", allow_duplicate=True),
    Output("ai-scan-target", "data", allow_duplicate=True),
    Input("ai-scan-code", "data"),
    State("ai-items", "data"),
    State("ai-day", "data"),
    prevent_initial_call=True,
)
def on_scan(scanned, data, day_value):
    if not scanned or not scanned.get("code"):
        raise PreventUpdate
    return lookup_barcode(scanned["code"], scanned.get("format"), data, day_value)


@callback(
    Output("ai-job", "data", allow_duplicate=True),
    Output("ai-poll", "disabled", allow_duplicate=True),
    Output("ai-status", "display", allow_duplicate=True),
    Output("ai-activity", "children", allow_duplicate=True),
    Output("ai-error", "children", allow_duplicate=True),
    Input("ai-label-photo", "data"),
    prevent_initial_call=True,
)
def start_label(photo):
    if not photo or not photo.get("image"):
        raise PreventUpdate
    image = photo["image"]
    job = get_jobs().start("label", lambda j: read_label(image, j))
    return {"id": job.id, "kind": "label"}, False, "flex", "Sending the photo to Claude…", None


@callback(
    Output("ai-activity", "children", allow_duplicate=True),
    Output("ai-poll", "disabled", allow_duplicate=True),
    Output("ai-status", "display", allow_duplicate=True),
    Output("ai-items", "data", allow_duplicate=True),
    Output("ai-error", "children", allow_duplicate=True),
    Output("ai-reply", "value"),
    Input("ai-poll", "n_intervals"),
    State("ai-job", "data"),
    State("ai-items", "data"),
    State("ai-scan-target", "data"),
    State("ai-day", "data"),
    prevent_initial_call=True,
)
def poll_job(_n, job_ref, data, target, day_value):
    job = get_jobs().get((job_ref or {}).get("id"))
    if job is None:
        return "", True, "none", no_update, no_update, no_update
    if job.running:
        return (
            f"{job.activity} ({job.elapsed:.0f}s)",
            False,
            "flex",
            no_update,
            no_update,
            no_update,
        )
    kind = job_ref.get("kind")
    is_label = kind == "label"
    if job.status == "error":
        titles = {"label": "Couldn't read the label", "reply": "Couldn't answer that"}
        alert = dmc.Alert(
            job.error, color="red", variant="light", title=titles.get(kind, "Couldn't itemize")
        )
        return "", True, "none", no_update, alert, no_update  # a typed reply stays in its box
    result = job.result or {}
    if is_label:
        if not result.get("readable") or (result.get("per_serving") or {}).get("kcal") is None:
            why = result.get("message") or "Claude couldn't read the calories in that photo."
            alert = dmc.Alert(
                f"{why} Try again with the label filling the frame and no glare.",
                color="orange",
                variant="light",
                title="Couldn't read the label",
            )
            return "", True, "none", no_update, alert, no_update
        target = target or {}
        row = label_row(result, target.get("gtin"), target.get("hint"), _default_at(day_value))
        return "", True, "none", append_rows(data, [row]), None, no_update
    if kind == "reply":
        return "", True, "none", apply_reply(data, result), None, ""
    merged = append_rows(data, result.get("items") or [], replace_origin="parse")
    merged.update(
        message=result.get("message"),
        question=result.get("question"),
        thread=result.get("thread"),
        chat=result.get("chat"),
    )
    if not result.get("items") and not merged["question"] and not merged["message"]:
        merged["message"] = "Claude didn't find any foods in that."
        merged["chat"] = [*(merged["chat"] or []), {"role": "assistant", "text": merged["message"]}]
    return "", True, "none", merged, None, ""


# --------------------------------------------------------------------------- review


def today_so_far() -> dict:
    """What's logged on the current food day so far, and its targets, for Ask's preview."""
    zone, at = tz(), now()
    with session_scope() as s:
        day = current_food_day(s, zone, at)
        so_far = log.totals(log.entries_for_day(s, day, food_days_around(s, zone, day)))
        targets = day_targets(s, zone, at, day).values
    return {"so_far": so_far, "targets": targets}


@callback(
    Output("ai-review", "children"),
    Output("ai-actions", "display"),
    Output("ai-when", "display"),
    Output("ai-date", "value"),
    Output("ai-clock", "value"),
    Output("ai-first", "data"),
    Output("ai-today", "data"),
    Input("ai-items", "data"),
    State("ai-edits", "data"),
    Input("ai-mode", "data"),
    State("ai-first", "data"),
)
def render_review(data, edits, mode, shown_first):
    children = []
    if data and data.get("message") and not data.get("thread"):  # else it's in the conversation
        children.append(
            dmc.Alert(
                data["message"], color="blue", variant="light", icon=icon("tabler:info-circle")
            )
        )
    items = (data or {}).get("items") or []
    if not items:
        return children, "none", "none", no_update, no_update, None, no_update
    first = first_eaten_at(items) or now()
    edits = edits or {}
    children += [_item_card(r, first, mode, edits.get(str(r["key"]), {})) for r in items]
    # The picker follows the meal's first item; adding a later scan leaves the user's choice.
    picker = to_picker(first) if first.isoformat() != shown_first else (no_update, no_update)
    when = "none" if mode in ("library", "recipe", "measure") else "block"  # nothing is logged
    today = today_so_far() if mode == "ask" else no_update
    return children, "flex", when, *picker, first.isoformat(), today


@callback(
    Output("ai-thread", "children"),
    Output("ai-options", "children"),
    Output("ai-discuss", "display"),
    Input("ai-items", "data"),
)
def render_discussion(data):
    """What Claude and the user have said about this list, and the way to answer."""
    data = data or {}
    if not data.get("thread"):
        return [], [], "none"
    bubbles = [chat_bubble(m["role"], m["text"]) for m in data.get("chat") or []]
    options = (data.get("question") or {}).get("options") or []
    buttons = [
        dmc.Button(
            option,
            id={"type": "ai-option", "index": i},
            variant="light",
            size="compact-sm",
            h="auto",
            py=4,
            styles={"label": {"whiteSpace": "normal", "textAlign": "left"}},
        )
        for i, option in enumerate(options)
    ]
    return bubbles, buttons, "flex"


REVIEW_VALUES = [
    ({"type": "ai-grams", "index": ALL}, "value"),
    ({"type": "ai-include", "index": ALL}, "checked"),
    ({"type": "ai-save-row", "index": ALL}, "checked"),
    ({"type": "ai-count", "index": ALL}, "value"),
    ({"type": "ai-nut", "index": ALL, "key": ALL}, "value"),
    ({"type": "ai-certainty", "index": ALL}, "value"),
]
N_REVIEW = len(REVIEW_VALUES)
REVIEW_FIELDS = {"grams": 0, "include": 1, "save": 2, "count": 3, "certainty": 5}


def collect_edits(values: list, ids: list) -> dict[str, dict]:
    """What's entered in each card, keyed by row key: REVIEW_FIELDS and nuts."""
    edits: dict[str, dict] = {}
    for field, n in REVIEW_FIELDS.items():
        for v, i in zip(values[n] or [], ids[n] or [], strict=False):
            edits.setdefault(str(i["index"]), {})[field] = v
    for v, i in zip(values[4] or [], ids[4] or [], strict=False):
        nuts = edits.setdefault(str(i["index"]), {}).setdefault("nuts", {})
        nuts[i["key"]] = None if v in (None, "") else float(v)
    return edits


def chosen_rows(data: dict | None, edits: dict[str, dict]) -> list[dict]:
    """The included rows with the amounts and nutrients entered in the review."""
    out = []
    for row in (data or {}).get("items", []):
        e = edits.get(str(row["key"]), {})
        if not e.get("include") or row.get("error"):
            continue
        save = bool(e.get("save"))
        row = {**row, "certainty": e.get("certainty") or row.get("certainty")}
        if row.get("editable"):
            values = e.get("nuts") or {}
            if not values.get("kcal"):
                continue
            try:
                count = float(log.parse_count(str(e.get("count") or "1")))
            except ValueError:
                continue
            # One portion's weight, if known, is only kept for the record and the library.
            portion = row.get("grams") or 100.0
            label = row["amount_label"]
            if count != 1:
                label = f"{log.fmt_count(count)} × {label}"
            out.append(
                {
                    **row,
                    "grams": portion * count,
                    "serving_grams": portion,
                    "serving_label": row["amount_label"],
                    "amount_label": label,
                    "totals": {k: (values.get(k) or 0.0) * count for k in NUTRIENT_KEYS},
                    "save": save,
                }
            )
        else:
            g = float(e.get("grams") or 0)
            if g > 0:
                out.append({**row, "grams": g, "totals": item_nutrients(row, g), "save": save})
    return out


def _effect(today: dict | None, chosen: list[dict]) -> dmc.Paper | None:
    """Ask's preview: today's totals with the chosen items added, against the targets."""
    if not today or not chosen:
        return None
    adds = zero()
    for row in chosen:
        adds = add(adds, row["totals"])
    so_far, targets = today["so_far"], today["targets"]
    after = add(so_far, adds)
    line = f"Adds {adds['kcal']:,.0f} kcal to the {so_far['kcal']:,.0f} you've logged today"
    if target := targets.get("kcal"):
        left = target - after["kcal"]
        line += f", leaving {left:,.0f} kcal." if left >= 0 else f": {-left:,.0f} kcal over target."
    else:
        line += "."
    return dmc.Paper(
        dmc.Stack(
            [
                dmc.Text("If you eat this today", fw=600, size="sm"),
                dmc.Text(line, size="sm", c="dimmed"),
                *nutrient_bars(after, targets),
            ],
            gap="xs",
        ),
        p="sm",
        withBorder=True,
    )


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'s' * (n != 1)}"


@callback(
    Output({"type": "ai-kcal", "index": ALL}, "children"),
    Output("ai-total", "children"),
    Output("ai-confirm", "children"),
    Output("ai-confirm", "disabled"),
    Output("ai-save", "children"),
    Output("ai-save", "disabled"),
    Output("ai-effect", "children"),
    Output("ai-edits", "data"),
    *(Input(i, p) for i, p in REVIEW_VALUES),
    *(State(i, "id") for i, _ in REVIEW_VALUES),
    State("ai-items", "data"),
    State("ai-today", "data"),
)
def update_totals(*args):
    values, ids = list(args[:N_REVIEW]), list(args[N_REVIEW : 2 * N_REVIEW])
    data, today = args[2 * N_REVIEW :]
    edits = collect_edits(values, ids)
    rows = {r["key"]: r for r in (data or {}).get("items", [])}
    lines = []
    for g, gid in zip(values[0] or [], ids[0] or [], strict=False):
        row = rows.get(gid["index"])
        if row is None:
            lines.append("")
            continue
        n = item_nutrients(row, float(g or 0))
        lines.append(
            f"{n['kcal']:,.0f} kcal · P {n['protein_g']:,.0f} · C {n['carbs_g']:,.0f} · "
            f"F {n['fat_g']:,.0f}"
        )
    chosen = chosen_rows(data, edits)
    total = sum(r["totals"]["kcal"] for r in chosen)
    error = sum(certainty.error_kcal(r["totals"]["kcal"], r["certainty"]) for r in chosen)
    savable = sum(1 for r in chosen if r.get("source") != "my_food")
    return (
        lines,
        f"{total:,.0f}{certainty.plus_minus(error)} kcal total",
        f"Log {_plural(len(chosen), 'item')}",
        not chosen,
        f"Save {savable} to library" if savable else "Save to library",
        savable == 0,
        _effect(today, chosen),
        edits,
    )


def _logged_message(count: int, added: int, mode: str) -> list:
    text = f"Logged {_plural(count, 'item')}."
    if added:
        text += f" Added {added} to your library."
    if mode == "ask":
        return [text + " ", dmc.Anchor("See today", href="/")]
    return [text]


@callback(
    Output("ai-items", "data", allow_duplicate=True),
    Output("ai-edits", "data", allow_duplicate=True),
    Output("ai-text", "value"),
    Output("ai-photo", "data", allow_duplicate=True),
    Output("ai-result", "children"),
    Output("ai-result", "display"),
    Output("ai-done", "data"),
    Output("ai-error", "children", allow_duplicate=True),
    Input("ai-confirm", "n_clicks"),
    Input("ai-save", "n_clicks"),
    Input("ai-discard", "n_clicks"),
    *(State(i, p) for i, p in REVIEW_VALUES),
    *(State(i, "id") for i, _ in REVIEW_VALUES),
    State("ai-items", "data"),
    State("ai-mode", "data"),
    State("ai-date", "value"),
    State("ai-clock", "value"),
    State("ai-done", "data"),
    prevent_initial_call=True,
)
def finish(_log, _save, _discard, *args):
    values, ids = list(args[:N_REVIEW]), list(args[N_REVIEW : 2 * N_REVIEW])
    data, mode, day, clock, done = args[2 * N_REVIEW :]
    if not data:
        raise PreventUpdate
    unchanged = [no_update] * 8
    if ctx.triggered_id == "ai-discard":
        return None, {}, no_update, no_update, no_update, "none", no_update, None
    chosen = chosen_rows(data, collect_edits(values, ids))
    try:
        if ctx.triggered_id == "ai-save":
            return _save_to_library(data, chosen, mode, done)
        if mode != "log":
            chosen = [{**r, "save": False} for r in chosen]
        # The "Eaten at" picker moves the whole meal; items keep their gaps from the first.
        first = first_eaten_at(data.get("items", []))
        if first is not None:
            chosen = retime(chosen, first, from_picker(day, clock))
        with session_scope() as s:
            count = confirm_items(s, chosen, tz())
    except Exception as e:
        unchanged[-1] = dmc.Alert(f"Couldn't finish: {e}", color="red", variant="light")
        return tuple(unchanged)
    added = sum(1 for r in chosen if r.get("save"))
    message = _logged_message(count, added, mode)
    return None, {}, "", None, message, "block", (done or 0) + 1, None


def as_library_rows(data: dict, rows: list[dict], saved: dict) -> dict:
    """The review with each saved row (from `save_items`) swapped for its library food.

    Call it inside the session that saved them. Saving again then reuses the food.
    """
    grams = {r["key"]: r["grams"] for r in rows}
    swaps = {
        key: {
            "source": "my_food",
            "food_id": food.id,
            "name": food.name,
            "per100": per100_of(food),
            "editable": False,
            "hit": None,
            "match": None,
            "restaurant": None,
            "per_serving": None,
            "grams": round(grams[key], 1),
        }
        for key, food in saved.items()
    }
    items = [{**r, **swaps[r["key"]]} if r["key"] in swaps else r for r in data["items"]]
    return {**data, "items": items}


def _save_to_library(data: dict, chosen: list[dict], mode: str, done: int | None) -> tuple:
    """Add the chosen rows to the library. On Ask they stay in the review, ready to log."""
    rows = [r for r in chosen if r.get("source") != "my_food"]
    with session_scope() as s:
        saved = save_items(s, rows)
        names = [food.name for food in saved.values()]
        swapped = as_library_rows(data, rows, saved)
    message = f"Saved {_plural(len(names), 'food')} to your library: {', '.join(names)}."
    if mode != "ask":
        return None, {}, "", None, message, "block", (done or 0) + 1, None
    them = "it" if len(names) == 1 else "them"
    message += f" Log {them} below if you eat {them} now."
    return (
        swapped,
        no_update,
        no_update,
        no_update,
        message,
        "block",
        no_update,
        None,
    )
