"""Every gout factor, day by day, for the calendar on Trends.

Each food day gets a tone per factor. Triggers use daily cut-offs at half the
48-hour ones in triggers.py (purines) or the same as the 24-hour ones (alcohol,
sweet drinks); weight loss uses the 14-day trend pace as of that day; exercise
marks days with a long or very hard workout. Protective factors are partly met at
half their goal. Days with nothing logged show as no data for food factors.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from gwc.analysis.food_day import FoodDays
from gwc.analysis.trend import daily_weighins, weight_trend
from gwc.db.models import Activity, ManualActivity
from gwc.gout import flares, protection, triggers
from gwc.gout.profiles import Exposure, ProfileBook
from gwc.nutrition import log
from gwc.prefs import get_pref

DAY_PURINE_ELEVATED = triggers.PURINE_ELEVATED / 2  # weighted mg a day
DAY_PURINE_HIGH = triggers.PURINE_HIGH / 2

# none: nothing notable · nodata: nothing logged · elevated/high: triggers ·
# partial/met: protection · flare: a flare day
TONES = ("none", "nodata", "elevated", "high", "partial", "met", "flare")


@dataclass(frozen=True)
class Cell:
    tone: str
    note: str  # for the tooltip, e.g. "Purines 1,424 mg"


@dataclass(frozen=True)
class Row:
    key: str
    label: str
    kind: str  # flare | risk | protect
    cells: list[Cell]


def _risk(value: float, elevated: float, high: float | None) -> str:
    if high is not None and value >= high:
        return "high"
    return "elevated" if value >= elevated else "none"


def _paces(s: Session, tz: ZoneInfo, days: list[date]) -> dict[date, float]:
    """Weight-loss pace (% a week) as of each day, as triggers.weight_factor works it out."""
    alpha = float(get_pref("analysis.trend_alpha", session=s))
    weighins = daily_weighins(s, tz)
    if not weighins:
        return {}
    trend = {p.day: p.trend_kg for p in weight_trend(weighins, alpha, days[-1])}
    have = {w.day for w in weighins}
    out = {}
    for d in days:
        then = trend.get(d - timedelta(days=triggers.PACE_DAYS))
        recent = sum(1 for i in range(triggers.PACE_DAYS) if d - timedelta(days=i) in have)
        if then and d in trend and recent >= triggers.MIN_WEIGHINS:
            out[d] = (then - trend[d]) / then * 100 / (triggers.PACE_DAYS / 7)
    return out


def _hard_days(s: Session, fd: FoodDays, start: date, end: date) -> dict[date, list[str]]:
    lo, hi = fd.start_of(start), fd.end_of(end)[0]
    out: dict[date, list[str]] = {}
    for a in s.scalars(select(Activity).where(Activity.start_at >= lo, Activity.start_at < hi)):
        if (a.kcal or 0) >= triggers.HARD_WORKOUT_KCAL or (
            a.duration_s or 0
        ) >= triggers.HARD_WORKOUT_S:
            out.setdefault(fd.day_of(a.start_at), []).append(
                a.name or a.activity_type.replace("_", " ")
            )
    manual = select(ManualActivity).where(
        ManualActivity.food_day >= start, ManualActivity.food_day <= end
    )
    for m in s.scalars(manual):
        if m.kcal >= triggers.HARD_WORKOUT_KCAL:
            out.setdefault(m.food_day, []).append(m.name)
    return out


def factor_calendar(s: Session, tz: ZoneInfo, start: date, end: date) -> list[Row]:
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    book = ProfileBook(s)
    fd = FoodDays.load(s, tz, start, end)
    by_day = log.entries_by_day(s, start, end, fd)
    totals: dict[date, Exposure] = {}
    for day, entries in by_day.items():
        total = Exposure()
        for e in entries:
            x = book.exposure(e)
            if x is not None:
                total += x
        totals[day] = total
    prot = protection.daily(s, tz, start, end, book)
    paces = _paces(s, tz, days)
    hard = _hard_days(s, fd, start, end)
    flare_days = set()
    for f in flares.list_flares(s):
        flare_days |= set(flares.flare_dates(f, end))

    def food_row(key: str, label: str, rate) -> Row:
        cells = []
        for d in days:
            if d not in totals:
                cells.append(Cell("nodata", "Nothing logged"))
            else:
                cells.append(rate(totals[d]))
        return Row(key, label, "risk", cells)

    rows = [
        Row(
            "flare",
            "Flare",
            "flare",
            [
                Cell("flare", "Flare day") if d in flare_days else Cell("none", "No flare")
                for d in days
            ],
        ),
        food_row(
            "purines",
            "Purines",
            lambda x: Cell(
                _risk(triggers.weighted_purines(x), DAY_PURINE_ELEVATED, DAY_PURINE_HIGH),
                f"Purines {x.purine_mg:,.0f} mg ({x.animal_purine_mg:,.0f} meat & seafood)",
            ),
        ),
        food_row(
            "alcohol",
            "Alcohol",
            lambda x: Cell(
                _risk(x.drinks, triggers.DRINKS_ELEVATED, triggers.DRINKS_HIGH),
                f"Alcohol {x.drinks:.1f} drinks" if x.drinks >= 0.05 else "No alcohol",
            ),
        ),
        food_row(
            "sweet",
            "Sweet drinks",
            lambda x: Cell(
                _risk(x.sweet_sugar_g, triggers.SWEET_ELEVATED, None),
                f"Sweet drinks {x.sweet_sugar_g:,.0f} g sugar",
            ),
        ),
        Row(
            "weight",
            "Weight loss",
            "risk",
            [
                Cell(
                    _risk(paces[d], triggers.PACE_ELEVATED, triggers.PACE_HIGH),
                    f"Losing {paces[d]:.1f}% a week",
                )
                if d in paces
                else Cell("nodata", "Not enough weigh-ins")
                for d in days
            ],
        ),
        Row(
            "exercise",
            "Hard exercise",
            "risk",
            [
                Cell("elevated", ", ".join(hard[d]))
                if d in hard
                else Cell("none", "No hard workout")
                for d in days
            ],
        ),
    ]
    for key in protection.KEYS:
        cells = []
        for d in days:
            p = prot[d]
            pr = p.get(key)
            if not p.logged:
                cells.append(Cell("nodata", "Nothing logged"))
                continue
            note = f"{pr.label} {pr.text}" + (f" ({pr.goal_text})" if pr.goal else "")
            if pr.met:
                cells.append(Cell("met", note))
            elif pr.counts and pr.share >= 0.5:
                cells.append(Cell("partial", note))
            else:
                cells.append(Cell("none", note))
        rows.append(Row(key, protection.LABELS[key], "protect", cells))
    return rows
