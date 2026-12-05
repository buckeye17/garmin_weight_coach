"""Gout pieces shared by the Gout page, Today and Trends: the outlook (triggers against
protection), the 48-hour timeline, the factor calendar, sources and look-backs."""

import statistics
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import dash_mantine_components as dmc
from dash import ALL, Input, Output, State, callback, html, no_update
from dash.exceptions import PreventUpdate

from gwc.analysis.units import fluid_oz, fmt_fluid
from gwc.db.models import Activity, FoodLog, GoutDay, GoutFlare, WaterLog
from gwc.db.session import session_scope
from gwc.gout import flares, protection, water
from gwc.gout.factor_days import Row
from gwc.gout.profiles import Exposure
from gwc.gout.protection import Protection
from gwc.gout.tips import FLARE_TIPS
from gwc.gout.triggers import (
    DRINK_HOURS,
    HARD_WORKOUT_KCAL,
    HARD_WORKOUT_S,
    LEVEL_COLORS,
    LEVEL_LABELS,
    Factor,
    Level,
    Lookback,
    Report,
)
from gwc.web.components.common import fmt_clock, icon, now, triggered_click, tz
from gwc.web.format import fmt_day

RISK_VAR = "var(--mantine-color-orange-6)"
PROTECT_VAR = "var(--mantine-color-blue-6)"
TRACK_VAR = "var(--mantine-color-default-border)"

FOOD_KEYS = ("purines", "alcohol", "sweet")


def level_badge(level: Level | None, prefix: str = "") -> dmc.Badge:
    if level is None:
        return dmc.Badge(f"{prefix}No data", color="gray", variant="light")
    return dmc.Badge(f"{prefix}{LEVEL_LABELS[level]}", color=LEVEL_COLORS[level], variant="light")


def severity_badge(severity: int | None, assumed: bool = False) -> dmc.Badge:
    """A day's rating; an assumed one (carried from the day before) is outlined."""
    if not severity:
        return dmc.Badge("Not rated", color="gray", variant="outline", tt="none")
    label = flares.SEVERITY[severity][0]
    return dmc.Badge(
        f"{severity} · {label}",
        color=flares.SEVERITY_COLORS[severity],
        variant="outline" if assumed else "light",
        tt="none",
    )


def severity_data() -> list[dict[str, str]]:
    return [{"value": str(n), "label": str(n)} for n in flares.SEVERITY]


def assumed_note(flare: GoutFlare, day: date) -> str | None:
    """Says what an unrated day is counted as, or None if it was rated."""
    sev = flares.severity_on(flare, day)
    if sev is None or not sev[1]:
        return None
    n = sev[0]
    return f"Not rated, so counted as {n} ({flares.SEVERITY[n][0].lower()}) like the day before."


def severity_legend() -> dmc.Text:
    text = " · ".join(f"{n} {label.lower()}" for n, (label, _) in flares.SEVERITY.items())
    return dmc.Text(text, size="xs", c="dimmed")


def severity_guide() -> dmc.Stack:
    """What each point of the scale feels like, for the rating dialogs."""
    rows = [
        dmc.Group(
            [
                dmc.Badge(
                    str(n),
                    color=flares.SEVERITY_COLORS[n],
                    variant="light",
                    circle=True,
                    size="lg",
                ),
                dmc.Text(
                    [dmc.Text(label, span=True, fw=600), f" · {feels}"],
                    size="xs",
                    flex=1,
                    miw=0,
                ),
            ],
            gap="xs",
            wrap="nowrap",
            align="flex-start",
        )
        for n, (label, feels) in flares.SEVERITY.items()
    ]
    return dmc.Stack(rows, gap=6)


def flare_tips(opened: bool = False) -> dmc.Accordion:
    """Quick reminders of what helps during a flare, folded away unless `opened`."""
    sections = []
    for heading, name, color, tips in FLARE_TIPS:
        sections.append(
            dmc.Stack(
                [
                    dmc.Group(
                        [
                            dmc.ThemeIcon(icon(name, 14), color=color, variant="light", size="sm"),
                            dmc.Text(heading, size="sm", fw=600),
                        ],
                        gap=6,
                    ),
                    dmc.List(
                        [dmc.ListItem(t) for t in tips],
                        size="sm",
                        spacing=2,
                        withPadding=True,
                    ),
                ],
                gap=4,
            )
        )
    sections.append(
        dmc.Text("General advice; follow your doctor's if it differs.", size="xs", c="dimmed")
    )
    return dmc.Accordion(
        dmc.AccordionItem(
            [
                dmc.AccordionControl(
                    "Quick tips for a flare",
                    icon=icon("tabler:bulb", 16),
                    fz="sm",
                    fw=500,
                ),
                dmc.AccordionPanel(dmc.Stack(sections, gap="sm")),
            ],
            value="tips",
        ),
        value="tips" if opened else None,
        variant="contained",
        chevronPosition="right",
    )


def factor_row(f: Factor) -> dmc.Group:
    color = "gray" if f.level is None else LEVEL_COLORS[f.level]
    return dmc.Group(
        [
            dmc.ThemeIcon(
                icon("tabler:point-filled", 14), color=color, variant="light", size="sm", mt=2
            ),
            dmc.Stack(
                [
                    dmc.Group(
                        [
                            dmc.Text(f.label, size="sm", fw=500),
                            dmc.Text(f.window, size="xs", c="dimmed"),
                        ],
                        gap=6,
                        align="baseline",
                    ),
                    dmc.Text(f.text, size="sm"),
                    dmc.Text(f.detail, size="xs", c="dimmed") if f.detail else None,
                ],
                gap=0,
                flex=1,
                miw=0,
            ),
            level_badge(f.level) if f.level is not None else None,
        ],
        gap="xs",
        wrap="nowrap",
        align="flex-start",
    )


def _source_line(x) -> str:
    parts = []
    if x.purine_mg >= 1:
        parts.append(f"{x.purine_mg:,.0f} mg purines")
    if x.alcohol_g >= 1:
        parts.append(f"{x.drinks:.1f} drinks")
    if x.sweet_sugar_g >= 1:
        parts.append(f"{x.sweet_sugar_g:,.0f} g sweet-drink sugar")
    return " · ".join(parts)


def sources_list(report: Report, today: date, clickable: bool) -> list:
    rows = []
    for src in report.sources:
        body = dmc.Paper(
            dmc.Group(
                [
                    dmc.Text(fmt_clock(src.eaten_at, today), size="xs", c="dimmed", w=72),
                    dmc.Stack(
                        [
                            dmc.Text(src.description, size="sm", fw=500, lineClamp=1),
                            dmc.Text(_source_line(src.exposure), size="xs", c="dimmed"),
                        ],
                        gap=0,
                        flex=1,
                        miw=0,
                    ),
                ],
                wrap="nowrap",
                gap="sm",
            ),
            p="xs",
            withBorder=True,
            className="gwc-entry" if clickable else None,
        )
        if clickable:
            body = dmc.UnstyledButton(
                body, id={"type": "gout-src", "index": src.entry_id}, w="100%"
            )
        rows.append(body)
    return rows


def _fmt_typical(key: str, value: float | None) -> str:
    if value is None:
        return "—"
    if key == "purines":
        return f"{value:,.0f} mg"
    if key == "alcohol":
        return "None" if value < 0.05 else f"{value:.1f} drinks"
    return "None" if value < 0.5 else f"{value:,.0f} g sugar"


def lookback_panel(lb: Lookback, today: date) -> dmc.Stack:
    rep = lb.report
    rows = []
    for f in rep.factors:
        typical = _fmt_typical(f.key, lb.typical.get(f.key)) if f.key in FOOD_KEYS else "—"
        rows.append(
            dmc.TableTr(
                [
                    dmc.TableTd(dmc.Text(f.label, size="sm", fw=500)),
                    dmc.TableTd(
                        dmc.Group(
                            [
                                dmc.Text(f.text, size="sm"),
                                level_badge(f.level) if f.level else None,
                            ],
                            gap=6,
                        )
                    ),
                    dmc.TableTd(dmc.Text(typical, size="sm", c="dimmed")),
                ]
            )
        )
    for key in protection.KEYS:
        before = lb.protect.get(key)
        if before is None:
            continue
        typical = lb.protect_typical.get(key)
        rows.append(
            dmc.TableTr(
                [
                    dmc.TableTd(dmc.Text(f"{protection.LABELS[key]}", size="sm", fw=500, c="blue")),
                    dmc.TableTd(dmc.Text(protection.fmt_value(key, before), size="sm")),
                    dmc.TableTd(
                        dmc.Text(
                            protection.fmt_value(key, typical) if typical is not None else "—",
                            size="sm",
                            c="dimmed",
                        )
                    ),
                ]
            )
        )
    table = dmc.Table(
        [
            dmc.TableThead(
                dmc.TableTr(
                    [dmc.TableTh("Factor"), dmc.TableTh("Before the flare"), dmc.TableTh("Typical")]
                )
            ),
            dmc.TableTbody(rows),
        ],
        verticalSpacing=4,
        fz="sm",
    )
    typical_note = (
        f"Typical: the median of {lb.samples} ordinary days at the same time of day, "
        "from the month before. Blue rows protect; they count the 24 hours before."
        if lb.samples
        else "Not enough logged days before this flare to show what's typical."
    )
    children = [
        dmc.Group(
            [dmc.Text("Trigger load when it started", size="sm"), level_badge(rep.level)],
            gap="xs",
        ),
        dmc.ScrollArea(table, type="auto"),
        dmc.Text(typical_note, size="xs", c="dimmed"),
    ]
    if not rep.logged:
        children.append(
            dmc.Text("No food was logged in the 48 hours before it.", size="xs", c="dimmed")
        )
    if rep.sources:
        children += [
            dmc.Text("Biggest sources in the 48 hours before", size="sm", fw=500, mt=4),
            *sources_list(rep, today, clickable=False),
        ]
    return dmc.Stack(children, gap=6)


def flare_title(flare: GoutFlare) -> str:
    first = flares.start_day(flare)
    when = f"{first:%a %b} {first.day}"
    if flare.ended_on and flare.ended_on != first:
        end = flare.ended_on
        when += f"–{end:%b} {end.day}" if end.month != first.month else f"–{end.day}"
    return when


def flare_summary(flare: GoutFlare) -> str:
    parts = [", ".join(flare.joints) or "Joint not noted"]
    top = flares.peak(flare)
    if top:
        parts.append(f"peak {top} ({flares.SEVERITY[top][0].lower()})")
    if flare.ended_on:
        n = (flare.ended_on - flares.start_day(flare)).days + 1
        parts.append(f"{n} day{'s' if n != 1 else ''}")
    return " · ".join(parts)


def day_entry(flare: GoutFlare, day: date) -> GoutDay | None:
    return next((d for d in flare.days if d.day == day), None)


def today_card(
    report: Report | None,
    active: GoutFlare | None,
    today: date,
    day: date | None,
    prot: Protection | None = None,
    live: bool = False,
) -> dmc.Card:
    """Today's version: triggers against protection, and the flare's severity on the day
    being viewed (`day`, a calendar date; None when it's outside the flare). `live`: the
    current food day, so water can be logged."""
    children: list = []
    head = [dmc.Title("Gout outlook", order=5)]
    if report is not None:
        head.append(level_badge(report.level))
    children.append(dmc.Group(head, justify="space-between", align="center"))
    if report is not None and prot is not None:
        children += outlook(report, prot, prefix="today", live=live)
    elif report is not None:
        notable = [f for f in report.factors if f.level]
        if notable:
            children += [factor_row(f) for f in notable]
        elif report.logged:
            children.append(
                dmc.Text("Nothing notable in the last day or two.", size="sm", c="dimmed")
            )
        else:
            children.append(dmc.Text("Nothing logged in the last 48 hours.", size="sm", c="dimmed"))
        if n := report.unestimated:
            children.append(
                dmc.Text(
                    f"{n} recent entr{'y is' if n == 1 else 'ies are'} waiting for an estimate.",
                    size="xs",
                    c="dimmed",
                )
            )
    if active is not None and day is not None and flares.start_day(active) <= day <= today:
        current = day_entry(active, day)
        n = flares.day_number(active, day)
        ask = (
            f"Flare day {n}: how bad is it today?"
            if day == today
            else f"Flare day {n} ({fmt_day(day)}): how bad was it?"
        )
        note = assumed_note(active, day)
        rows: list = [
            dmc.Group(
                [
                    dmc.Text(ask, size="sm", fw=500),
                    dmc.Button(
                        "It's over",
                        id={"type": "today-gout-end", "index": active.id},
                        size="compact-xs",
                        variant="light",
                    )
                    if day == today
                    else None,
                ],
                justify="space-between",
                align="center",
                wrap="nowrap",
            ),
            dmc.SegmentedControl(
                id={"type": "today-gout-sev", "index": active.id, "day": day.isoformat()},
                data=severity_data(),
                value=str(current.severity) if current else None,
                fullWidth=True,
                size="xs",
            ),
            dmc.Text(note, size="xs", c="dimmed") if note else None,
            severity_legend(),
        ]
        children.append(dmc.Paper(dmc.Stack(rows, gap=6), p="xs", withBorder=True))
        children.append(flare_tips())
    children.append(
        dmc.Anchor(
            dmc.Group([icon("tabler:flame", 14), "Flares and details"], gap=4),
            href="/gout",
            size="sm",
        )
    )
    return dmc.Card(dmc.Stack(children, gap="xs"), withBorder=True)


# --------------------------------------------------------------------------- outlook


def _section(text: str, color: str) -> dmc.Text:
    return dmc.Text(text, size="xs", fw=700, c=color, tt="uppercase", lts=0.6)


def _bar_row(label: str, sub: str, value: str, pct: float, color: str) -> html.Div:
    return html.Div(
        [
            dmc.Stack(
                [
                    dmc.Text(label, size="sm", fw=500, lh=1.25),
                    dmc.Text(sub, size="xs", c="dimmed", lh=1.25),
                ],
                gap=0,
            ),
            dmc.Progress(value=max(0.0, min(100.0, pct)), color=color, size=6, radius="xl"),
            dmc.Text(value, size="sm", ta="right", style={"whiteSpace": "nowrap"}),
        ],
        className="gwc-gout-row",
    )


def balance_bar(load: float, score: float) -> html.Div:
    """Triggers pull left, protection right, from a centre line."""

    def side(share: float, color: str, align: str, radius: str) -> html.Div:
        fill = html.Div(
            style={"width": f"{100 * share:.0f}%", "background": color, "borderRadius": radius}
        )
        return html.Div(fill, style={"flex": 1, "display": "flex", "justifyContent": align})

    return html.Div(
        [
            side(load, RISK_VAR, "flex-end", "7px 0 0 7px"),
            html.Div(style={"width": "2px", "background": "var(--mantine-color-text)"}),
            side(score, PROTECT_VAR, "flex-start", "0 7px 7px 0"),
        ],
        role="img",
        style={
            "display": "flex",
            "height": "14px",
            "borderRadius": "7px",
            "background": TRACK_VAR,
            "overflow": "hidden",
        },
        **{"aria-label": f"Triggers {load:.0%}, protection {score:.0%}"},
    )


def _balance_text(load: float, prot: Protection, live: bool) -> str:
    diff = prot.score - load
    if diff > 0.15:
        lead = "Protection is ahead."
    elif diff < -0.15:
        lead = "Triggers are ahead."
    else:
        lead = "Triggers and protection are about even."
    gaps = prot.gaps()[:2]
    if not gaps:
        return lead + (" Every goal met today." if live else " Every goal met.")
    joined = " and ".join(gaps)
    return f"{lead} {'Still to go' if live else 'Fell short by'}: {joined}."


def outlook(report: Report, prot: Protection, *, prefix: str, live: bool) -> list:
    """Option A: the tug-of-war bar, what's pushing risk up, and what's holding it down.
    Water buttons have ids {"type": f"{prefix}-water", "oz": n}; oz 0 undoes the last.
    "Custom" is {"type": f"{prefix}-water-custom", "index": 0} and opens water_modal."""
    children: list = [
        dmc.Group(
            [
                dmc.Text("Triggers", size="xs", fw=700, c="orange"),
                dmc.Text("Protection", size="xs", fw=700, c="blue"),
            ],
            justify="space-between",
        ),
        balance_bar(report.load, prot.score),
        dmc.Text(_balance_text(report.load, prot, live), size="sm"),
        _section("Pushing up", "orange"),
    ]
    quiet, unknown = [], []
    for f in report.factors:
        if f.level is None:
            unknown.append(f.label.lower())
        elif f.load > 0:
            color = "red" if f.level is Level.HIGH else "orange"
            children.append(_bar_row(f.label, f.window, f.short or f.text, 100 * f.load, color))
        else:
            quiet.append(f.label if not quiet else f.label.lower())
    if quiet:
        names = ", ".join(quiet[:-1]) + (" and " if len(quiet) > 1 else "") + quiet[-1]
        children.append(dmc.Text(f"{names}: none in the window.", size="xs", c="dimmed"))
    if unknown:
        children.append(
            dmc.Text(f"Not enough data for {', '.join(unknown)}.", size="xs", c="dimmed")
        )
    children += [
        dmc.Divider(),
        _section("Holding down · today" if live else "Holding down · that day", "blue"),
    ]
    for pr in prot.protectors:
        children.append(_bar_row(pr.label, pr.goal_text, pr.text, 100 * pr.share, "blue"))
    if live:
        buttons = [
            dmc.Button(
                f"+{oz} oz",
                id={"type": f"{prefix}-water", "oz": oz},
                variant="light",
                color="blue",
                size="sm",
                px="sm",
            )
            for oz in water.QUICK_OZ
        ]
        buttons.append(
            dmc.Button(
                "Custom…",
                id={"type": f"{prefix}-water-custom", "index": 0},
                variant="light",
                color="blue",
                size="sm",
                px="sm",
            )
        )
        if prot.water_ml:
            buttons.append(
                dmc.Button(
                    "Undo",
                    id={"type": f"{prefix}-water", "oz": 0},
                    variant="subtle",
                    color="gray",
                    size="sm",
                )
            )
        children += [
            dmc.Text("Add water", size="xs", c="dimmed"),
            dmc.Group(buttons, gap="xs"),
        ]
    notes = []
    if prot.water_ml:
        notes.append(
            f"{fmt_fluid(prot.water_ml, prot.oz)} logged as water; other drinks count too."
        )
    if prot.sweat_ml:
        notes.append(
            f"The fluid goal includes {fmt_fluid(prot.sweat_ml, prot.oz)} for workouts "
            "(Garmin's sweat estimate)."
        )
    if prot.unknown:
        n = prot.unknown
        notes.append(f"{n} entr{'y' if n == 1 else 'ies'} not estimated for protection yet.")
    if notes:
        children.append(dmc.Text(" ".join(notes), size="xs", c="dimmed"))
    return children


# --------------------------------------------------------------------------- timeline


def water_modal(prefix: str) -> dmc.Modal:
    """Log a custom amount of water. Ids are f"{prefix}-wm-…"."""
    return dmc.Modal(
        dmc.Stack(
            [
                dmc.Group(
                    [
                        dmc.NumberInput(
                            id=f"{prefix}-wm-amount",
                            label="Amount",
                            min=0,
                            decimalScale=2,
                            allowNegative=False,
                            inputProps={"inputMode": "decimal"},
                            style={"flex": 1},
                        ),
                        dmc.Select(
                            id=f"{prefix}-wm-unit",
                            label="Unit",
                            data=list(water.UNITS),
                            value="fl oz",
                            allowDeselect=False,
                            comboboxProps={"withinPortal": True},
                            style={"flex": 1},
                        ),
                    ],
                    grow=True,
                    align="flex-start",
                ),
                dmc.Text(id=f"{prefix}-wm-note", size="xs", c="dimmed"),
                dmc.Text(id=f"{prefix}-wm-error", c="red", size="sm"),
                dmc.Group([dmc.Button("Add", id=f"{prefix}-wm-save")], justify="flex-end"),
            ]
        ),
        id=f"{prefix}-wm",
        title="Add water",
        centered=True,
    )


def water_note(amount, unit: str | None) -> str:
    """What a custom amount comes to, e.g. "About 355 ml (12 fl oz)"."""
    try:
        ml = water.to_ml(float(amount), unit or "")
    except (TypeError, ValueError):
        return ""
    if ml <= 0:
        return ""
    oz = ml / water.FL_OZ_ML
    return f"About {ml:,.0f} ml ({oz:,.1f} fl oz)".replace(".0 fl", " fl")


def water_callbacks(prefix: str, store: str) -> None:
    """Wire up the outlook's water buttons and water_modal(prefix) on a page. Each
    change bumps the `store` counter the page re-renders from."""

    @callback(
        Output(store, "data", allow_duplicate=True),
        Input({"type": f"{prefix}-water", "oz": ALL}, "n_clicks"),
        State(store, "data"),
        prevent_initial_call=True,
    )
    def quick_add(_clicks, n):
        """+8/16/32 oz, or (oz 0) undo the current food day's last."""
        clicked = triggered_click()
        if clicked is None:
            raise PreventUpdate
        with session_scope() as s:
            water.tap(s, tz(), now(), water.to_ml(clicked["oz"], "fl oz"))
        return (n or 0) + 1

    @callback(
        Output(f"{prefix}-wm", "opened", allow_duplicate=True),
        Output(f"{prefix}-wm-amount", "value"),
        Output(f"{prefix}-wm-error", "children", allow_duplicate=True),
        Input({"type": f"{prefix}-water-custom", "index": ALL}, "n_clicks"),
        prevent_initial_call=True,
    )
    def open_custom(_clicks):
        if triggered_click() is None:
            raise PreventUpdate
        return True, None, ""

    @callback(
        Output(f"{prefix}-wm-note", "children"),
        Input(f"{prefix}-wm-amount", "value"),
        Input(f"{prefix}-wm-unit", "value"),
    )
    def note(amount, unit):
        return water_note(amount, unit)

    @callback(
        Output(f"{prefix}-wm", "opened", allow_duplicate=True),
        Output(store, "data", allow_duplicate=True),
        Output(f"{prefix}-wm-error", "children", allow_duplicate=True),
        Input(f"{prefix}-wm-save", "n_clicks"),
        State(f"{prefix}-wm-amount", "value"),
        State(f"{prefix}-wm-unit", "value"),
        State(store, "data"),
        prevent_initial_call=True,
    )
    def save_custom(clicks, amount, unit, n):
        if not clicks:
            raise PreventUpdate
        if error := add_custom_water(amount, unit):
            return no_update, no_update, error
        return False, (n or 0) + 1, ""


def add_custom_water(amount, unit: str | None) -> str:
    """Log water from the dialog; returns what's wrong, or "" once it's saved."""
    if amount in (None, "") or float(amount) <= 0:
        return "Enter an amount"
    try:
        with session_scope() as s:
            water.add_water(s, now(), water.to_ml(float(amount), unit or ""))
    except ValueError as e:
        return str(e)
    return ""


def _pct(t: datetime, start: datetime, end: datetime) -> float:
    return max(0.0, min(100.0, 100 * (t - start) / (end - start)))


def _mark(entry_id: int, lane: str, title: str, style: dict) -> html.Button:
    """A tappable mark: opens the entry's gout numbers like a source row does."""
    return html.Button(
        id={"type": "gout-mark", "index": entry_id, "lane": lane},
        n_clicks=0,
        title=title,
        className="gwc-tl-mark",
        style={"position": "absolute", **style},
        **{"aria-label": title},
    )


def _lane(label: str, color: str, marks: list, lines: list[float], height: int) -> html.Div:
    grid = [html.Div(className="gwc-tl-line", style={"left": f"{x:.2f}%"}) for x in lines]
    return html.Div(
        [
            dmc.Text(label, size="xs", fw=600, c=color),
            html.Div(grid + marks, style={"position": "relative", "height": f"{height}px"}),
        ],
        className="gwc-tl-lane",
    )


def timeline(
    rows: list[tuple[FoodLog, Exposure | None]],
    glasses: list[WaterLog],
    workouts: list[Activity],
    start: datetime,
    end: datetime,
    zone: ZoneInfo,
) -> dmc.Stack:
    """Option C: every trigger and protector on one 48-hour clock, newest on the right."""
    cut = end - timedelta(hours=DRINK_HOURS)  # alcohol and sweet drinks look back 24 h
    first = start.astimezone(zone).date() + timedelta(days=1)
    midnights = []
    d = first
    while (m := datetime.combine(d, time(0), zone)) < end:
        midnights.append(m)
        d += timedelta(days=1)
    lines = [_pct(m, start, end) for m in midnights]

    def when(e: FoodLog) -> str:
        return f"{e.eaten_at.astimezone(zone):%a %-I:%M %p}"

    oz = fluid_oz()
    estimated = [(e, x) for e, x in rows if x is not None]
    top = max((x.purine_mg for _e, x in estimated), default=0.0) or 1.0
    purine, alcohol, sweet, fluids, protect = [], [], [], [], []
    for e, x in estimated:
        left = f"{_pct(e.eaten_at, start, end):.2f}%"
        faded = 0.45 if e.eaten_at < cut else 1.0
        if x.purine_mg >= 5:
            meat = x.animal_purine_mg >= x.purine_mg / 2
            purine.append(
                _mark(
                    e.id,
                    "purines",
                    f"{when(e)} · {e.description} · {x.purine_mg:,.0f} mg purines",
                    {
                        "left": left,
                        "bottom": 0,
                        "width": "8px",
                        "marginLeft": "-4px",
                        "height": f"{max(4, round(44 * x.purine_mg / top))}px",
                        "borderRadius": "2px 2px 0 0",
                        "background": RISK_VAR if meat else "var(--mantine-color-orange-3)",
                    },
                )
            )
        if x.drinks >= 0.1:
            size = 8 + round(4 * min(x.drinks, 3))
            alcohol.append(
                _mark(
                    e.id,
                    "alcohol",
                    f"{when(e)} · {e.description} · {x.drinks:.1f} drinks",
                    _dot(left, size, "var(--mantine-color-red-6)", faded),
                )
            )
        if x.sweet_sugar_g >= 1:
            sweet.append(
                _mark(
                    e.id,
                    "sweet",
                    f"{when(e)} · {e.description} · {x.sweet_sugar_g:,.0f} g sugar",
                    _dot(left, 10, RISK_VAR, faded),
                )
            )
        if x.fluid_ml >= 50:
            fluids.append(
                _mark(
                    e.id,
                    "fluids",
                    f"{when(e)} · {e.description} · {fmt_fluid(x.fluid_ml, oz)}",
                    _tick(left, x.fluid_ml, "var(--mantine-color-blue-3)"),
                )
            )
        if x.protective:
            protect.append(
                _mark(
                    e.id,
                    "protect",
                    f"{when(e)} · {e.description} · {protection.summary(x, oz)}",
                    {
                        "left": left,
                        "top": "6px",
                        "width": "12px",
                        "height": "12px",
                        "marginLeft": "-6px",
                        "borderRadius": "50%",
                        "background": "transparent",
                        "border": f"2px solid {PROTECT_VAR}",
                        "boxSizing": "border-box",
                    },
                )
            )
    for w in glasses:
        fluids.append(
            html.Div(
                title=f"{w.drunk_at.astimezone(zone):%a %-I:%M %p} · {fmt_fluid(w.ml, oz)} water",
                style={
                    "position": "absolute",
                    **_tick(f"{_pct(w.drunk_at, start, end):.2f}%", w.ml, PROTECT_VAR),
                },
            )
        )
    exercise = []
    for a in workouts:
        hard = (a.kcal or 0) >= HARD_WORKOUT_KCAL or (a.duration_s or 0) >= HARD_WORKOUT_S
        mins = (a.duration_s or 0) / 60
        exercise.append(
            html.Div(
                title=f"{a.start_at.astimezone(zone):%a %-I:%M %p} · "
                f"{a.name or a.activity_type.replace('_', ' ')} · {mins:,.0f} min",
                style={
                    "position": "absolute",
                    "left": f"{_pct(a.start_at, start, end):.2f}%",
                    "top": "7px",
                    "height": "10px",
                    "minWidth": "5px",
                    "width": f"{100 * (a.duration_s or 0) / (end - start).total_seconds():.2f}%",
                    "borderRadius": "2px",
                    "background": "var(--mantine-color-orange-8)"
                    if hard
                    else "var(--mantine-color-gray-6)",
                },
            )
        )

    def lane(label, color, marks, height=24):
        if not marks:
            marks = [
                html.Div(
                    "none",
                    className="gwc-tl-empty",
                    style={"position": "absolute", "left": 0, "top": "4px"},
                )
            ]
        return _lane(label, color, marks, lines, height)

    labels = [html.Span(f"{start.astimezone(zone):%a}", style={"position": "absolute", "left": 0})]
    labels += [
        html.Span(
            f"{m:%a}",
            style={"position": "absolute", "left": f"{x:.2f}%", "marginLeft": "4px"},
        )
        for m, x in zip(midnights, lines, strict=True)
        if x < 88
    ]
    labels.append(html.Span("now", style={"position": "absolute", "right": 0}))

    def key(color: str, text: str, round_: bool = False) -> dmc.Group:
        return dmc.Group(
            [
                html.Span(
                    className="gwc-tl-key",
                    style={"background": color, "borderRadius": "50%" if round_ else "2px"},
                ),
                dmc.Text(text, size="xs", c="dimmed"),
            ],
            gap=5,
        )

    return dmc.Stack(
        [
            lane("Purines", "orange", purine, 48),
            lane("Alcohol", "orange", alcohol),
            lane("Sweet", "orange", sweet),
            lane("Exercise", "orange", exercise),
            lane("Fluids", "blue", fluids),
            lane("Protect", "blue", protect),
            html.Div(
                [html.Div(), html.Div(labels, className="gwc-tl-axis")],
                className="gwc-tl-lane",
            ),
            dmc.Group(
                [
                    key(RISK_VAR, "meat & seafood"),
                    key("var(--mantine-color-orange-3)", "mostly plant"),
                    key(PROTECT_VAR, "water"),
                    key("var(--mantine-color-blue-3)", "other drinks"),
                    dmc.Group(
                        [
                            html.Span(className="gwc-tl-key gwc-tl-ring"),
                            dmc.Text(
                                "dairy · coffee · cherries · vitamin C", size="xs", c="dimmed"
                            ),
                        ],
                        gap=5,
                    ),
                ],
                gap="sm",
            ),
            dmc.Text(
                "Lines mark midnight. Alcohol and sweet drinks count only the last 24 hours, "
                "so older ones are faded.",
                size="xs",
                c="dimmed",
            ),
        ],
        gap=6,
    )


def _dot(left: str, size: int, color: str, opacity: float) -> dict:
    return {
        "left": left,
        "top": f"{(24 - size) / 2:.0f}px",
        "width": f"{size}px",
        "height": f"{size}px",
        "marginLeft": f"-{size / 2:.0f}px",
        "borderRadius": "50%",
        "background": color,
        "opacity": opacity,
    }


def _tick(left: str, ml: float, color: str) -> dict:
    h = 8 + round(14 * min(ml, 500) / 500)
    return {
        "left": left,
        "bottom": "2px",
        "width": "4px",
        "height": f"{h}px",
        "marginLeft": "-2px",
        "borderRadius": "2px",
        "background": color,
    }


# --------------------------------------------------------------------------- calendar

TONE_STYLE = {
    "none": {"background": TRACK_VAR},
    "nodata": {"background": "transparent", "boxShadow": f"inset 0 0 0 1px {TRACK_VAR}"},
    "elevated": {"background": "var(--mantine-color-orange-4)"},
    "high": {"background": "var(--mantine-color-orange-8)"},
    "partial": {"background": "var(--mantine-color-blue-3)"},
    "met": {"background": "var(--mantine-color-blue-7)"},
    "flare": {"background": "var(--mantine-color-red-8)"},
}
ROW_COLORS = {"flare": "red", "risk": "orange", "protect": "blue"}


def factor_calendar(rows: list[Row], days: list[date]) -> dmc.Stack:
    """Option D: one row per factor, one column per day, flares on top."""
    n = len(days)
    cols = {"gridTemplateColumns": f"repeat({n}, minmax(5px, 1fr))"}
    lines = []
    for i, row in enumerate(rows):
        gap = i > 0 and row.kind != rows[i - 1].kind
        cells = [
            html.Div(
                title=f"{fmt_day(d)} · {c.note}",
                className="gwc-cal-cell",
                style=TONE_STYLE[c.tone],
            )
            for d, c in zip(days, row.cells, strict=True)
        ]
        lines.append(
            html.Div(
                [
                    dmc.Text(row.label, size="xs", fw=600, c=ROW_COLORS[row.kind], truncate=True),
                    html.Div(cells, className="gwc-cal-cells", style=cols),
                ],
                className="gwc-cal-row",
                style={"marginTop": "6px"} if gap else None,
            )
        )
    ticks = [days[0], days[n // 2], days[-1]] if n > 2 else days
    lines.append(
        html.Div(
            [
                html.Div(),
                dmc.Group(
                    [dmc.Text(f"{d:%b} {d.day}", size="xs", c="dimmed") for d in ticks],
                    justify="space-between",
                ),
            ],
            className="gwc-cal-row",
        )
    )

    def key(tone: str, text: str) -> dmc.Group:
        return dmc.Group(
            [
                html.Span(className="gwc-tl-key", style=TONE_STYLE[tone]),
                dmc.Text(text, size="xs", c="dimmed"),
            ],
            gap=5,
        )

    legend = dmc.Group(
        [
            key("high", "high"),
            key("elevated", "elevated"),
            key("met", "goal met"),
            key("partial", "half way"),
            key("flare", "flare day"),
            key("nodata", "nothing logged"),
        ],
        gap="sm",
    )
    return dmc.Stack(
        [
            dmc.ScrollArea(html.Div(lines, style={"minWidth": f"{86 + 7 * n}px"}), type="auto"),
            legend,
        ],
        gap="xs",
    )


# Differences smaller than these read as "about the same", whatever the percentage.
SAME_WITHIN = {
    "purines": 50.0,
    "alcohol": 0.25,
    "sweet": 5.0,
    "fluids": 250.0,
    "dairy": 0.25,
    "coffee": 0.25,
    "vitamin_c": 25.0,
    "cherries": 0.25,
}
RISK_KEYS = (
    ("purines", "Purines · 48 h"),
    ("alcohol", "Alcohol · 24 h"),
    ("sweet", "Sweet drinks · 24 h"),
)


def _fmt_factor(key: str, value: float) -> str:
    if key == "purines":
        return f"{value:,.0f} mg"
    if key == "alcohol":
        return "None" if value < 0.05 else f"{value:.1f} drinks"
    return "None" if value < 0.5 else f"{value:,.0f} g"


def flare_comparison(lookbacks: list[Lookback]) -> dmc.Stack:
    """The hours before flares against ordinary days, averaged over every flare."""
    usable = [lb for lb in lookbacks if lb.samples and lb.report.logged]
    if not usable:
        return dmc.Stack(
            [
                dmc.Text("Before your flares vs ordinary days", size="sm", fw=600),
                dmc.Text(
                    "Shows up once a flare has food logged before it and on ordinary days "
                    "around it.",
                    size="xs",
                    c="dimmed",
                ),
            ],
            gap=2,
        )
    rows: list = []

    def add(key: str, label: str, before: float, typical: float, text, protective: bool) -> None:
        top = max(before, typical)
        if top <= 0:
            return
        same = abs(before - typical) < SAME_WITHIN[key] or (
            typical > 0 and abs(before / typical - 1) < 0.1
        )
        if same:
            verdict = "about the same"
        elif typical <= 0:
            verdict = "new"
        else:
            verdict = f"{before / typical - 1:+.0%}"
        worse = not same and (before < typical if protective else before > typical)
        color = "blue" if protective else "orange"
        rows.append(
            dmc.Stack(
                [
                    dmc.Group(
                        [
                            dmc.Text(label, size="sm", fw=500),
                            dmc.Text(verdict, size="sm", fw=600, c="orange" if worse else "dimmed"),
                        ],
                        justify="space-between",
                    ),
                    _compare_bar("Before", 100 * before / top, text(before), color),
                    _compare_bar("Typical", 100 * typical / top, text(typical), "gray"),
                ],
                gap=2,
            )
        )

    for key, label in RISK_KEYS:
        before = [f.value for lb in usable if (f := lb.report.factor(key)) and f.value is not None]
        typical = [lb.typical[key] for lb in usable if key in lb.typical]
        if before and typical:
            add(
                key,
                label,
                statistics.fmean(before),
                statistics.fmean(typical),
                lambda v, k=key: _fmt_factor(k, v),
                False,
            )
    for key in protection.KEYS:
        before = [lb.protect[key] for lb in usable if key in lb.protect]
        typical = [lb.protect_typical[key] for lb in usable if key in lb.protect_typical]
        if before and typical:
            add(
                key,
                f"{protection.LABELS[key]} · 24 h",
                statistics.fmean(before),
                statistics.fmean(typical),
                lambda v, k=key: protection.fmt_value(k, v),
                True,
            )
    n = len(usable)
    return dmc.Stack(
        [
            dmc.Text("Before your flares vs ordinary days", size="sm", fw=600),
            dmc.Text(
                f"The hours before {f'each of your {n} flares' if n > 1 else 'your flare'}, "
                "against the median of ordinary days in the month before"
                f"{' (averaged)' if n > 1 else ''}.",
                size="xs",
                c="dimmed",
            ),
            *rows,
            dmc.Text(
                "With this few flares, a pattern to watch rather than a finding.",
                size="xs",
                c="dimmed",
            ),
        ],
        gap="xs",
    )


def _compare_bar(label: str, pct: float, value: str, color: str) -> html.Div:
    return html.Div(
        [
            dmc.Text(label, size="xs", c="dimmed"),
            dmc.Progress(value=pct, color=color, size=6, radius="xl"),
            dmc.Text(value, size="xs", ta="right", style={"whiteSpace": "nowrap"}),
        ],
        className="gwc-cmp-row",
    )
