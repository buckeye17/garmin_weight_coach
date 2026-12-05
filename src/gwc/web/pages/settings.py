import dash
import dash_mantine_components as dmc
from dash import ALL, Input, Output, State, callback, dcc, no_update
from dash_iconify import DashIconify

from gwc.analysis.exercise import EAT_BACK_PREF, STEPS_PREF
from gwc.analysis.snapshot import build_snapshot
from gwc.analysis.targets import (
    TDEE_METHOD_PREF,
    day_targets,
    goal_kg_per_month,
    manual_targets,
    refreeze_today,
    set_goal,
    set_manual_targets,
)
from gwc.analysis.units import (
    ML_PER_FL_OZ,
    fluid_oz,
    food_unit,
    kg_to,
    set_fluid_unit,
    set_units,
    to_kg,
    weight_unit,
)
from gwc.db.models import SyncKind, SyncStatus
from gwc.db.session import session_scope
from gwc.db.types import utcnow
from gwc.garmin.client import LoginState
from gwc.garmin.service import get_auth, get_runner, get_sync_service
from gwc.garmin.status import GarminOverview, get_overview
from gwc.gout.protection import Goals
from gwc.nutrition.nutrients import NUTRIENTS
from gwc.prefs import get_pref, set_pref
from gwc.web.components.analysis_text import flag_messages, plan_summary
from gwc.web.components.coach_settings import coach_card
from gwc.web.components.common import page_header, tz
from gwc.web.format import fmt_day, fmt_duration, fmt_when

FAST_POLL_MS = 2_000
SLOW_POLL_MS = 15_000

STATUS_COLORS = {
    SyncStatus.SUCCESS: "brand",
    SyncStatus.RUNNING: "blue",
    SyncStatus.FAILED: "red",
    SyncStatus.RATE_LIMITED: "red",
    SyncStatus.AUTH_REQUIRED: "orange",
}


def _icon(name: str, size: int = 18) -> DashIconify:
    return DashIconify(icon=name, width=size, height=size)


def _row(label: str, value_id: str) -> dmc.Group:
    return dmc.Group(
        [dmc.Text(label, c="dimmed", size="sm"), dmc.Text(id=value_id, size="sm", ta="right")],
        justify="space-between",
        wrap="nowrap",
    )


def _connection_card() -> dmc.Card:
    return dmc.Card(
        dmc.Stack(
            [
                dmc.Group(
                    [
                        dmc.Group(
                            [_icon("tabler:watch", 22), dmc.Title("Garmin Connect", order=4)],
                            gap="xs",
                        ),
                        dmc.Badge(id="garmin-conn-badge", variant="light"),
                    ],
                    justify="space-between",
                ),
                dmc.Text(id="garmin-conn-text", size="sm"),
                dmc.Alert(
                    "Add GARMIN_EMAIL and GARMIN_PASSWORD to the .env file in the project "
                    "folder, then restart the app.",
                    id="garmin-creds-alert",
                    color="yellow",
                    variant="light",
                    icon=_icon("tabler:key"),
                    display="none",
                ),
                dmc.Group(
                    [
                        dmc.Button(
                            "Connect",
                            id="garmin-connect-btn",
                            leftSection=_icon("tabler:plug-connected"),
                        ),
                        dmc.Button(
                            "Disconnect",
                            id="garmin-disconnect-btn",
                            variant="subtle",
                            color="gray",
                            display="none",
                        ),
                    ]
                ),
                dmc.Text(
                    "Logging in counts toward a limit of 3 login attempts per 24 hours. "
                    "After connecting, the saved login refreshes itself.",
                    size="xs",
                    c="dimmed",
                ),
                dmc.Alert(id="garmin-connect-feedback", display="none", variant="light"),
            ],
            gap="sm",
        ),
        withBorder=True,
    )


def _sync_card() -> dmc.Card:
    return dmc.Card(
        dmc.Stack(
            [
                dmc.Group(
                    [
                        dmc.Group(
                            [_icon("tabler:refresh", 22), dmc.Title("Sync", order=4)], gap="xs"
                        ),
                        dmc.Button(
                            "Sync now",
                            id="sync-now-btn",
                            leftSection=_icon("tabler:cloud-download"),
                            variant="light",
                        ),
                    ],
                    justify="space-between",
                ),
                dmc.Text(id="sync-now-hint", size="xs", c="dimmed", ta="right"),
                dmc.Alert(id="sync-feedback", display="none", variant="light"),
                dmc.Alert(
                    id="lockout-alert",
                    color="red",
                    variant="light",
                    icon=_icon("tabler:hand-stop"),
                    display="none",
                ),
                _row("Last successful sync", "sync-last"),
                _row("Next scheduled sync", "sync-next"),
                _row("Watch last uploaded", "sync-device"),
                _row("Provisional days", "sync-provisional"),
                dmc.Divider(label="Garmin usage (self-imposed limits)", labelPosition="left"),
                dmc.Stack(
                    [
                        dmc.Group(
                            [
                                dmc.Text("Requests, last 24 h", size="sm", c="dimmed"),
                                dmc.Text(id="usage-requests", size="sm"),
                            ],
                            justify="space-between",
                        ),
                        dmc.Progress(id="usage-requests-bar", value=0, size="sm"),
                    ],
                    gap=4,
                ),
                _row("Manual syncs today", "usage-manual"),
                _row("Login attempts, last 24 h", "usage-logins"),
            ],
            gap="sm",
        ),
        withBorder=True,
    )


def _runs_card() -> dmc.Card:
    return dmc.Card(
        dmc.Stack(
            [
                dmc.Title("Recent syncs", order=5),
                dmc.ScrollArea(
                    dmc.Table(id="runs-table", striped=True, fz="sm", verticalSpacing=4),
                    type="auto",
                ),
            ],
            gap="xs",
        ),
        withBorder=True,
    )


def _mfa_modal() -> dmc.Modal:
    return dmc.Modal(
        dmc.Stack(
            [
                dmc.Text("Garmin sent a verification code to your email or phone.", size="sm"),
                dmc.TextInput(
                    id="mfa-code",
                    label="Verification code",
                    placeholder="123456",
                    autoComplete="one-time-code",
                    inputProps={"inputMode": "numeric"},
                    debounce=True,
                ),
                dmc.Text(id="mfa-feedback", size="sm", c="red"),
                dmc.Group(
                    [
                        dmc.Button("Cancel", id="mfa-cancel-btn", variant="subtle", color="gray"),
                        dmc.Button("Verify", id="mfa-submit-btn"),
                    ],
                    justify="flex-end",
                ),
            ]
        ),
        id="mfa-modal",
        title="Two-factor verification",
        closeOnClickOutside=False,
        withCloseButton=False,
        centered=True,
    )


def _prefs_card() -> dmc.Card:
    return dmc.Card(
        dmc.Stack(
            [
                dmc.Group(
                    [_icon("tabler:adjustments", 22), dmc.Title("Preferences", order=4)], gap="xs"
                ),
                dmc.Group(
                    [
                        dmc.Text("Body weight", size="sm", c="dimmed"),
                        dmc.SegmentedControl(id="pref-weight-unit", data=["lb", "kg"], size="xs"),
                    ],
                    justify="space-between",
                ),
                dmc.Group(
                    [
                        dmc.Text("Food amounts", size="sm", c="dimmed"),
                        dmc.SegmentedControl(id="pref-food-unit", data=["g", "oz"], size="xs"),
                    ],
                    justify="space-between",
                ),
                dmc.Group(
                    [
                        dmc.Text("Drinks and water", size="sm", c="dimmed"),
                        dmc.SegmentedControl(id="pref-fluid-unit", data=["fl oz", "ml"], size="xs"),
                    ],
                    justify="space-between",
                ),
                dmc.NumberInput(
                    id="pref-fallback-hour",
                    label="Food day ends at (if Garmin has no sleep)",
                    description="Hour of day, 0–23. Normally the day ends when you fall asleep.",
                    min=0,
                    max=23,
                    allowDecimal=False,
                    w=260,
                ),
                dmc.Group(
                    [
                        dmc.Text(id="prefs-feedback", size="sm", c="brand"),
                        dmc.Button("Save preferences", id="prefs-save", size="xs"),
                    ],
                    justify="space-between",
                ),
            ],
            gap="sm",
        ),
        withBorder=True,
    )


def _gout_card() -> dmc.Card:
    def goal(id: str, label: str, most: float, step: float, desc: str):
        return dmc.NumberInput(
            id=id,
            label=label,
            description=desc,
            min=0,
            max=most,
            step=step,
            decimalScale=2,
            allowNegative=False,
            thousandSeparator=",",
            inputProps={"inputMode": "decimal"},
        )

    return dmc.Card(
        dmc.Stack(
            [
                dmc.Group(
                    [_icon("tabler:shield-heart", 22), dmc.Title("Gout protection goals", order=4)],
                    gap="xs",
                ),
                dmc.Text(
                    "Daily goals for the protection side of the gout outlook. Set one to 0 "
                    "for no goal: it then counts when you have some and never against you, "
                    "like coffee.",
                    size="xs",
                    c="dimmed",
                ),
                dmc.SimpleGrid(
                    [
                        goal(
                            "gout-goal-fluid",
                            "Fluids",
                            200,
                            1,
                            "Plus Garmin's sweat estimate",
                        ),
                        goal(
                            "gout-goal-dairy",
                            "Low-fat dairy (cups)",
                            4,
                            0.5,
                            "Milk or yogurt, 240 g a cup",
                        ),
                        goal("gout-goal-vitc", "Vitamin C (mg)", 2000, 50, "From food or pills"),
                        goal(
                            "gout-goal-cherry",
                            "Cherries (servings)",
                            3,
                            0.5,
                            "About 10–12 cherries",
                        ),
                    ],
                    cols=2,
                    spacing="xs",
                ),
                dmc.Group(
                    [
                        dmc.Text(id="gout-goals-feedback", size="sm", c="brand"),
                        dmc.Button("Save gout goals", id="gout-goals-save", size="xs"),
                    ],
                    justify="space-between",
                ),
            ],
            gap="sm",
        ),
        withBorder=True,
    )


def _targets_card() -> dmc.Card:
    inputs = [
        dmc.NumberInput(
            id={"type": "target-input", "key": n.key},
            label=f"{n.label} ({n.unit})",
            description={"target": "target", "minimum": "at least", "limit": "at most"}[
                n.kind.value
            ],
            min=0,
            hideControls=True,
            allowDecimal=False,
            inputProps={"inputMode": "numeric"},
        )
        for n in NUTRIENTS
    ]
    advanced = dmc.SimpleGrid(
        [
            dmc.NumberInput(
                id="adv-weekly-pct",
                label="Max loss per week (% of weight)",
                min=0.1,
                max=2,
                step=0.1,
                decimalScale=2,
            ),
            dmc.NumberInput(
                id="adv-kcal-kg",
                label="Burn drop per kg lost (kcal/day)",
                min=0,
                max=60,
                step=1,
            ),
            dmc.NumberInput(
                id="adv-alpha",
                label="Trend smoothing (α)",
                description="Higher reacts faster",
                min=0.02,
                max=0.5,
                step=0.01,
                decimalScale=2,
            ),
            dmc.NumberInput(
                id="adv-window",
                label="Trend-based burn window (days)",
                min=14,
                max=56,
                allowDecimal=False,
            ),
        ],
        cols=2,
        spacing="xs",
    )
    return dmc.Card(
        dmc.Stack(
            [
                dmc.Group(
                    [_icon("tabler:target-arrow", 22), dmc.Title("Goal and targets", order=4)],
                    gap="xs",
                ),
                dmc.Group(
                    [
                        dmc.NumberInput(
                            id="goal-input",
                            label="Goal loss per month",
                            description="Negative to gain. Blank for maintenance.",
                            step=0.5,
                            decimalScale=1,
                            inputProps={"inputMode": "decimal"},
                        ),
                        dmc.Select(
                            id="tdee-method",
                            label="Burn estimate",
                            description="Auto: Garmin's, corrected by your weigh-ins",
                            data=[
                                {"value": "auto", "label": "Auto"},
                                {"value": "calibrated", "label": "Calibrated"},
                                {"value": "garmin", "label": "Garmin"},
                                {"value": "adaptive", "label": "Trend-based"},
                            ],
                            allowDeselect=False,
                        ),
                    ],
                    align="flex-start",
                    grow=True,
                ),
                dmc.NumberInput(
                    id="eat-back-pct",
                    label="Workout calories added back (%)",
                    description=(
                        "Share of each Garmin workout's calories above resting that's added "
                        "to that day's target after a sync. Base targets leave workouts out, "
                        "so 0 means you don't eat workouts back at all."
                    ),
                    min=0,
                    max=100,
                    step=5,
                    allowDecimal=False,
                    suffix="%",
                    inputProps={"inputMode": "numeric"},
                ),
                dmc.NumberInput(
                    id="steps-pct",
                    label="Extra steps added back (%)",
                    description=(
                        "Share of a day's active calories outside workouts, above your usual "
                        "amount, that's added to that day's target. Garmin's step calories run "
                        "high, so this is lower than for workouts and rounds down."
                    ),
                    min=0,
                    max=100,
                    step=5,
                    allowDecimal=False,
                    suffix="%",
                    inputProps={"inputMode": "numeric"},
                ),
                dmc.Alert(id="targets-summary", color="brand", variant="light", p="xs"),
                dmc.Text(
                    "Overrides: leave blank to use the suggestion shown in each box. Changes "
                    "apply to today; earlier days keep the targets they had.",
                    size="xs",
                    c="dimmed",
                ),
                dmc.SimpleGrid(inputs, cols=2, spacing="xs"),
                dmc.Accordion(
                    dmc.AccordionItem(
                        [dmc.AccordionControl("Advanced"), dmc.AccordionPanel(advanced)],
                        value="advanced",
                    ),
                    variant="contained",
                ),
                dmc.Group(
                    [
                        dmc.Text(id="targets-feedback", size="sm", c="brand"),
                        dmc.Button("Save goal and targets", id="targets-save", size="xs"),
                    ],
                    justify="space-between",
                ),
            ],
            gap="sm",
        ),
        withBorder=True,
    )


def layout(**_kwargs):
    return dmc.Stack(
        [
            page_header(
                "Settings",
                "tabler:settings",
                "Garmin connection, sync, goals and preferences.",
            ),
            dmc.SimpleGrid(
                [_connection_card(), _sync_card()],
                cols={"base": 1, "md": 2},
                spacing="md",
            ),
            dmc.SimpleGrid(
                [dmc.Stack([_prefs_card(), _gout_card(), coach_card()], gap="md"), _targets_card()],
                cols={"base": 1, "md": 2},
                spacing="md",
            ),
            _runs_card(),
            dcc.Store(id="prefs-load", data=0),
            dcc.Store(id="prefs-saved", data=0),
            _mfa_modal(),
            dcc.Store(id="settings-refresh", data=0),
            dcc.Interval(id="settings-poll", interval=SLOW_POLL_MS),
        ],
        gap="md",
    )


def _runs_table(ov: GarminOverview, fmt) -> list:
    body = []
    for r in ov.recent_runs:
        window = (
            f"{fmt_day(r.window_start)} – {fmt_day(r.window_end)}"
            if r.window_start and r.window_end
            else "—"
        )
        body.append(
            [
                fmt(r.started_at),
                r.kind.value,
                dmc.Text(
                    r.status.value.replace("_", " "),
                    c=STATUS_COLORS[r.status],
                    size="sm",
                    fw=600,
                    style={"whiteSpace": "nowrap"},
                ),
                str(r.requests_made),
                window,
                fmt_duration(r.started_at, r.finished_at),
                r.error or "",
            ]
        )
    head = ["Started", "Type", "Status", "Requests", "Window", "Took", "Note"]
    if body:
        rows = [dmc.TableTr([dmc.TableTd(cell) for cell in row]) for row in body]
    else:
        rows = [dmc.TableTr([dmc.TableTd("No syncs yet", c="dimmed")] + [dmc.TableTd("")] * 6)]
    return [
        dmc.TableThead(dmc.TableTr([dmc.TableTh(h) for h in head])),
        dmc.TableTbody(rows),
    ]


@callback(
    Output("garmin-conn-badge", "children"),
    Output("garmin-conn-badge", "color"),
    Output("garmin-conn-text", "children"),
    Output("garmin-creds-alert", "display"),
    Output("garmin-connect-btn", "children"),
    Output("garmin-connect-btn", "disabled"),
    Output("garmin-disconnect-btn", "display"),
    Output("sync-now-btn", "disabled"),
    Output("sync-now-hint", "children"),
    Output("lockout-alert", "children"),
    Output("lockout-alert", "display"),
    Output("sync-last", "children"),
    Output("sync-next", "children"),
    Output("sync-device", "children"),
    Output("sync-provisional", "children"),
    Output("usage-requests", "children"),
    Output("usage-requests-bar", "value"),
    Output("usage-manual", "children"),
    Output("usage-logins", "children"),
    Output("runs-table", "children"),
    Output("settings-poll", "interval"),
    Input("settings-poll", "n_intervals"),
    Input("settings-refresh", "data"),
)
def refresh(_n, _signal):
    ov = get_overview()
    service = get_sync_service()
    now = service.clock()

    def fmt(dt):
        return fmt_when(dt, service.tz, now)

    if ov.connected:
        badge = ("Connected", "brand")
        text = f"Signed in as {ov.display_name}." if ov.display_name else "Signed in."
    elif ov.mfa_pending:
        badge = ("Waiting for code", "blue")
        text = "Enter the verification code Garmin sent you."
    else:
        badge = ("Not connected", "gray")
        text = "Connect once to save a login token; syncs then run without your password."
    if ov.last_run is not None and ov.last_run.status is SyncStatus.AUTH_REQUIRED:
        badge = ("Reconnect needed", "orange")
        text = "Garmin rejected the saved login. Reconnect to resume syncing."

    lockout = ov.guard.lockout
    lockout_text = (
        f"Garmin rate-limited us ({lockout.reason}). All Garmin traffic is paused until "
        f"{fmt(lockout.until)}."
        if lockout
        else ""
    )
    if ov.running:
        hint = "Sync in progress…"
    elif ov.manual.allowed:
        hint = "Fetches today and the previous 3 days."
    else:
        hint = ov.manual.reason or ""
        if ov.manual.retry_at:
            hint += f" — available {fmt(ov.manual.retry_at)}"

    g = ov.guard
    provisional = ", ".join(fmt_day(d) for d in ov.provisional_days) or "None"
    return (
        badge[0],
        badge[1],
        text,
        "block" if not ov.has_credentials and not ov.connected else "none",
        "Reconnect" if ov.connected else "Connect",
        not ov.has_credentials or ov.mfa_pending,
        "block" if ov.connected else "none",
        ov.running or not ov.manual.allowed,
        hint,
        lockout_text,
        "block" if lockout else "none",
        fmt(ov.last_success.started_at) if ov.last_success else "Never",
        fmt(ov.next_sync),
        fmt(ov.last_device_sync) if ov.last_device_sync else "Unknown",
        provisional,
        f"{g.requests_24h} / {g.max_requests_24h}",
        min(100, 100 * g.requests_24h / g.max_requests_24h),
        f"{g.manual_today} / {g.max_manual_per_day}",
        f"{g.logins_24h} / {g.max_logins_24h}",
        _runs_table(ov, fmt),
        FAST_POLL_MS if ov.running else SLOW_POLL_MS,
    )


def _start_first_sync() -> None:
    service = get_sync_service()
    get_runner().start(SyncKind.CATCHUP if service.has_backfilled() else SyncKind.BACKFILL)


def _feedback(message: str | None, color: str) -> tuple:
    return message or "", color, "block" if message else "none"


@callback(
    Output("garmin-connect-feedback", "children"),
    Output("garmin-connect-feedback", "color"),
    Output("garmin-connect-feedback", "display"),
    Output("mfa-modal", "opened", allow_duplicate=True),
    Output("settings-refresh", "data", allow_duplicate=True),
    Input("garmin-connect-btn", "n_clicks"),
    State("settings-refresh", "data"),
    running=[(Output("garmin-connect-btn", "loading"), True, False)],
    prevent_initial_call=True,
)
def connect(_clicks, signal):
    result = get_auth().connect()
    if result.state is LoginState.CONNECTED:
        _start_first_sync()
        return *_feedback("Connected. Fetching your Garmin data…", "brand"), False, signal + 1
    if result.state is LoginState.NEEDS_MFA:
        return *_feedback(None, "blue"), True, signal + 1
    color = "red" if result.state is LoginState.BLOCKED else "orange"
    return *_feedback(result.message, color), False, signal + 1


@callback(
    Output("mfa-feedback", "children"),
    Output("mfa-modal", "opened", allow_duplicate=True),
    Output("mfa-code", "value"),
    Output("garmin-connect-feedback", "children", allow_duplicate=True),
    Output("garmin-connect-feedback", "color", allow_duplicate=True),
    Output("garmin-connect-feedback", "display", allow_duplicate=True),
    Output("settings-refresh", "data", allow_duplicate=True),
    Input("mfa-submit-btn", "n_clicks"),
    Input("mfa-code", "n_submit"),
    State("mfa-code", "value"),
    State("settings-refresh", "data"),
    running=[(Output("mfa-submit-btn", "loading"), True, False)],
    prevent_initial_call=True,
)
def submit_mfa(_clicks, _submits, code, signal):
    if not code or not code.strip():
        return "Enter the code first.", no_update, no_update, *([no_update] * 3), no_update
    result = get_auth().submit_mfa(code)
    if result.state is LoginState.CONNECTED:
        _start_first_sync()
        return (
            "",
            False,
            "",
            *_feedback("Connected. Fetching your Garmin data…", "brand"),
            signal + 1,
        )
    if result.state is LoginState.NEEDS_MFA:
        return result.message, True, "", *([no_update] * 3), signal + 1
    return "", False, "", *_feedback(result.message, "red"), signal + 1


@callback(
    Output("mfa-modal", "opened", allow_duplicate=True),
    Output("settings-refresh", "data", allow_duplicate=True),
    Input("mfa-cancel-btn", "n_clicks"),
    State("settings-refresh", "data"),
    prevent_initial_call=True,
)
def cancel_mfa(_clicks, signal):
    get_auth().cancel_mfa()
    return False, signal + 1


@callback(
    Output("settings-refresh", "data", allow_duplicate=True),
    Output("garmin-connect-feedback", "children", allow_duplicate=True),
    Output("garmin-connect-feedback", "color", allow_duplicate=True),
    Output("garmin-connect-feedback", "display", allow_duplicate=True),
    Input("garmin-disconnect-btn", "n_clicks"),
    State("settings-refresh", "data"),
    prevent_initial_call=True,
)
def disconnect(_clicks, signal):
    get_auth().disconnect()
    return signal + 1, *_feedback("Disconnected. Saved Garmin login removed.", "gray")


@callback(
    Output("sync-feedback", "children"),
    Output("sync-feedback", "color"),
    Output("sync-feedback", "display"),
    Output("settings-refresh", "data", allow_duplicate=True),
    Input("sync-now-btn", "n_clicks"),
    State("settings-refresh", "data"),
    prevent_initial_call=True,
)
def sync_now(_clicks, signal):
    result = get_runner().start(SyncKind.MANUAL)
    return *_feedback(result.message, "blue" if result.started else "orange"), signal + 1


@callback(
    Output("pref-weight-unit", "value"),
    Output("pref-food-unit", "value"),
    Output("pref-fluid-unit", "value"),
    Output("pref-fallback-hour", "value"),
    Output({"type": "target-input", "key": ALL}, "value"),
    Output("tdee-method", "value"),
    Output("eat-back-pct", "value"),
    Output("steps-pct", "value"),
    Output("adv-weekly-pct", "value"),
    Output("adv-kcal-kg", "value"),
    Output("adv-alpha", "value"),
    Output("adv-window", "value"),
    Input("prefs-load", "data"),
)
def load_prefs(_):
    targets = manual_targets()
    return (
        weight_unit(),
        food_unit(),
        "fl oz" if fluid_oz() else "ml",
        get_pref("food_day_fallback_hour"),
        [targets.get(n.key) for n in NUTRIENTS],
        get_pref(TDEE_METHOD_PREF),
        get_pref(EAT_BACK_PREF),
        get_pref(STEPS_PREF),
        get_pref("analysis.max_weekly_loss_pct"),
        get_pref("analysis.kcal_per_kg_lost"),
        get_pref("analysis.trend_alpha"),
        get_pref("analysis.adaptive_window_days"),
    )


@callback(
    Output("goal-input", "label"),
    Output("goal-input", "value"),
    Output("targets-summary", "children"),
    Output({"type": "target-input", "key": ALL}, "placeholder"),
    Input("prefs-load", "data"),
    Input("prefs-saved", "data"),
)
def load_plan(*_):
    """Goal in the current unit, today's targets, and what each blank box would get."""
    unit = weight_unit()
    zone, at = tz(), utcnow()
    with session_scope() as s:
        snap = build_snapshot(s, zone, at)
        plan = day_targets(s, zone, at, snap.today, snap=snap)
        goal = goal_kg_per_month(s)
    summary = [dmc.Text(plan_summary(plan, unit), size="sm")] + [
        dmc.Text(m, size="xs", c="dimmed") for m in flag_messages(plan, unit)
    ]
    placeholders = [
        f"Suggested {plan.suggested[n.key]:,.0f}"
        if plan.suggested.get(n.key) is not None
        else "No suggestion yet"
        for n in NUTRIENTS
    ]
    return (
        f"Goal loss per month ({unit})",
        None if goal is None else round(kg_to(goal, unit), 1),
        summary,
        placeholders,
    )


@callback(
    Output("prefs-feedback", "children"),
    Output("prefs-saved", "data", allow_duplicate=True),
    Input("prefs-save", "n_clicks"),
    State("pref-weight-unit", "value"),
    State("pref-food-unit", "value"),
    State("pref-fluid-unit", "value"),
    State("pref-fallback-hour", "value"),
    State("prefs-saved", "data"),
    prevent_initial_call=True,
)
def save_prefs(_clicks, weight, food, fluid, hour, saved):
    set_units(weight or "lb", food or "g")
    set_fluid_unit(fluid or "fl oz")
    if hour not in (None, ""):
        set_pref("food_day_fallback_hour", max(0, min(23, int(hour))))
    return "Saved.", (saved or 0) + 1


def _fluid_unit() -> tuple[float, str, float, float]:
    """ml per unit of the fluid goal box, its label, its step and its most."""
    if fluid_oz():
        return ML_PER_FL_OZ, "Fluids (fl oz)", 4, 200
    return 1000.0, "Fluids (L)", 0.25, 6


@callback(
    Output("gout-goal-fluid", "value"),
    Output("gout-goal-fluid", "label"),
    Output("gout-goal-fluid", "step"),
    Output("gout-goal-fluid", "max"),
    Output("gout-goal-dairy", "value"),
    Output("gout-goal-vitc", "value"),
    Output("gout-goal-cherry", "value"),
    Input("prefs-load", "data"),
    Input("prefs-saved", "data"),
)
def load_gout_goals(*_):
    """The goals, with fluids in fl oz or L to match the drinks setting."""
    per, label, step, most = _fluid_unit()
    with session_scope() as s:
        g = Goals.load(s)
    fluid = round(g.fluid_ml / per, 0 if per < 1000 else 2)
    return fluid, label, step, most, g.dairy, g.vitamin_c_mg, g.cherries


@callback(
    Output("gout-goals-feedback", "children"),
    Output("gout-goal-fluid", "value", allow_duplicate=True),
    Output("gout-goal-dairy", "value", allow_duplicate=True),
    Output("gout-goal-vitc", "value", allow_duplicate=True),
    Output("gout-goal-cherry", "value", allow_duplicate=True),
    Input("gout-goals-save", "n_clicks"),
    State("gout-goal-fluid", "value"),
    State("gout-goal-dairy", "value"),
    State("gout-goal-vitc", "value"),
    State("gout-goal-cherry", "value"),
    prevent_initial_call=True,
)
def save_gout_goals(_clicks, fluid, dairy, vitamin_c, cherries):
    def num(v) -> float:
        return float(v) if v not in (None, "") else 0.0

    per = _fluid_unit()[0]
    with session_scope() as s:
        g = Goals(num(fluid) * per, num(dairy), num(vitamin_c), num(cherries)).save(s)
    fluid = round(g.fluid_ml / per, 0 if per < 1000 else 2)
    return "Saved.", fluid, g.dairy, g.vitamin_c_mg, g.cherries


def _clamp(value, lo: float, hi: float, default: float) -> float:
    if value in (None, ""):
        return default
    return max(lo, min(hi, float(value)))


@callback(
    Output("targets-feedback", "children"),
    Output("prefs-saved", "data", allow_duplicate=True),
    Input("targets-save", "n_clicks"),
    State("goal-input", "value"),
    State("tdee-method", "value"),
    State("eat-back-pct", "value"),
    State("steps-pct", "value"),
    State({"type": "target-input", "key": ALL}, "value"),
    State("adv-weekly-pct", "value"),
    State("adv-kcal-kg", "value"),
    State("adv-alpha", "value"),
    State("adv-window", "value"),
    State("prefs-saved", "data"),
    prevent_initial_call=True,
)
def save_targets(
    _clicks, goal, method, eat_back, steps, values, weekly, kcal_kg, alpha, window, saved
):
    set_goal(None if goal in (None, "") else to_kg(float(goal), weight_unit()))
    set_pref(TDEE_METHOD_PREF, method or "auto")
    set_pref(EAT_BACK_PREF, int(_clamp(eat_back, 0, 100, 75)))
    set_pref(STEPS_PREF, int(_clamp(steps, 0, 100, 50)))
    set_manual_targets({n.key: v for n, v in zip(NUTRIENTS, values, strict=True)})
    set_pref("analysis.max_weekly_loss_pct", _clamp(weekly, 0.1, 2.0, 1.0))
    set_pref("analysis.kcal_per_kg_lost", _clamp(kcal_kg, 0, 60, 22.0))
    set_pref("analysis.trend_alpha", _clamp(alpha, 0.02, 0.5, 0.1))
    set_pref("analysis.adaptive_window_days", int(_clamp(window, 14, 56, 21)))
    refreeze_today(tz(), utcnow())
    return "Saved. Today's targets were updated.", (saved or 0) + 1


dash.register_page(
    __name__,
    path="/settings",
    name="Settings",
    title="Settings · Weight Coach",
    order=6,
    layout=layout,
)
