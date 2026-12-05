"""What counts toward protection on a food day, against daily goals.

- Fluids. Drinking more water in the prior 24 hours was linked to fewer recurrent
  attacks (Neogi et al., case-crossover), and dehydration concentrates uric acid.
  The goal is 2.5 L plus Garmin's sweat-loss estimate for the day's workouts. Water
  logged here and non-alcoholic drinks both count.
- Low-fat dairy. Linked to lower gout risk (Choi et al. 2004); milk proteins help the
  kidneys clear uric acid. Two servings (a cup of milk or yogurt each).
- Coffee. Linked to lower long-term risk (Choi et al. 2007). Advice is only "if you
  already drink it", so it has no goal: a cup counts, none doesn't count against you.
- Cherries. Two days of cherry intake was linked to about a third fewer attacks
  (Zhang et al. 2012). One serving of about 10–12 cherries.
- Vitamin C. 500 mg a day lowered uric acid modestly in a trial (Huang et al. 2005).

Goals live in prefs (gout.*), set on the Settings page; 0 turns one into "counts when
you have some", like coffee. Like the trigger load, this is a guide from published
findings, not a personal prediction.
"""

import statistics
from dataclasses import dataclass
from datetime import date
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from gwc.analysis.food_day import FoodDays
from gwc.analysis.units import fluid_oz, fmt_fluid
from gwc.db.models import Activity, FoodLog, WaterLog
from gwc.gout.profiles import Exposure, ProfileBook
from gwc.nutrition import log
from gwc.prefs import get_pref, set_pref

KEYS = ("fluids", "dairy", "coffee", "vitamin_c", "cherries")
LABELS = {
    "fluids": "Fluids",
    "dairy": "Low-fat dairy",
    "coffee": "Coffee",
    "vitamin_c": "Vitamin C",
    "cherries": "Cherries",
}
NO_GOAL = "no goal set"


# Goal field -> (pref key, most allowed). 0 means no goal: it counts only when you
# have some, like coffee.
GOAL_PREFS = {
    "fluid_ml": ("gout.fluid_goal_ml", 6000.0),
    "dairy": ("gout.dairy_goal", 4.0),
    "vitamin_c_mg": ("gout.vitamin_c_goal_mg", 2000.0),
    "cherries": ("gout.cherry_goal", 3.0),
}


@dataclass(frozen=True)
class Goals:
    fluid_ml: float
    dairy: float
    vitamin_c_mg: float
    cherries: float

    @classmethod
    def load(cls, s: Session) -> "Goals":
        def num(key: str) -> float:
            return max(0.0, float(get_pref(key, session=s) or 0))

        return cls(**{name: num(key) for name, (key, _) in GOAL_PREFS.items()})

    def save(self, s: Session) -> "Goals":
        """Store the goals, each kept between 0 and its most allowed."""
        out = {}
        for name, (key, most) in GOAL_PREFS.items():
            out[name] = min(most, max(0.0, float(getattr(self, name) or 0)))
            set_pref(key, out[name], session=s)
        return Goals(**out)


@dataclass(frozen=True)
class Protector:
    key: str
    label: str
    value: float  # ml, servings, cups or mg
    goal: float | None  # None: counts only when you have some (coffee, or no goal set)
    text: str  # e.g. "54 fl oz" or "1.6 L"
    goal_text: str  # e.g. "goal 85 fl oz"

    @property
    def counts(self) -> bool:
        """Part of the score: has a goal, or (coffee) you had some."""
        return bool(self.goal) or (self.goal is None and self.value > 0)

    @property
    def share(self) -> float:
        if self.goal is None:
            return 1.0 if self.value > 0 else 0.0
        return min(1.0, self.value / self.goal) if self.goal else 1.0

    @property
    def met(self) -> bool:
        return self.counts and self.share >= 1.0


@dataclass(frozen=True)
class Protection:
    protectors: list[Protector]
    water_ml: float  # logged water alone
    sweat_ml: float  # Garmin's estimate for the day's workouts
    unknown: int  # entries whose protective values aren't estimated yet
    logged: bool  # any food or water logged
    oz: bool = False  # fluids in fl oz rather than ml and L

    @property
    def score(self) -> float:
        """0–1: the average share of each goal met (coffee only when you had some)."""
        shares = [p.share for p in self.protectors if p.counts]
        return statistics.fmean(shares) if shares else 0.0

    def get(self, key: str) -> Protector:
        return next(p for p in self.protectors if p.key == key)

    def gaps(self) -> list[str]:
        """What's short of its goal, most important first: e.g. "47 fl oz of fluids"."""
        out = []
        f = self.get("fluids")
        if f.goal and f.goal - f.value >= 50:
            out.append(f"{fmt_fluid(f.goal - f.value, self.oz)} of fluids")
        d = self.get("dairy")
        if d.goal and d.value < d.goal - 0.25:
            n = d.goal - d.value
            out.append(
                "a cup of low-fat milk or yogurt" if n <= 1.25 else f"{n:.0f} cups of low-fat dairy"
            )
        c = self.get("cherries")
        if c.goal and c.value < c.goal - 0.25:
            out.append("a serving of cherries")
        v = self.get("vitamin_c")
        if v.goal and v.value < v.goal * 0.5:
            out.append(f"{v.goal - v.value:,.0f} mg of vitamin C")
        return out


def _fmt_servings(n: float) -> str:
    if n < 0.05:
        return "None"
    return f"{n:.1f}".rstrip("0").rstrip(".")


def window_values(x: Exposure, water_ml: float) -> dict[str, float]:
    """Protective amounts in a span, by key, in each one's own unit."""
    return {
        "fluids": x.fluid_ml + water_ml,
        "dairy": x.dairy_servings,
        "coffee": x.coffee_cups,
        "vitamin_c": x.vitamin_c_mg,
        "cherries": x.cherry_servings,
    }


def fmt_value(key: str, value: float, oz: bool | None = None) -> str:
    """One protector's amount; fluids in the setting's unit (`oz` None reads it)."""
    if key == "fluids":
        return fmt_fluid(value, oz)
    if key == "vitamin_c":
        return f"{value:,.0f} mg"
    if key == "coffee":
        n = _fmt_servings(value)
        return n if n == "None" else f"{n} cup{'' if n == '1' else 's'}"
    return _fmt_servings(value)


def build(
    x: Exposure,
    water_ml: float,
    sweat_ml: float,
    goals: Goals,
    unknown: int,
    logged: bool,
    oz: bool = False,
) -> Protection:
    v = window_values(x, water_ml)
    # A goal of 0 is no goal: like coffee, it counts only when you have some.
    fluid_goal = goals.fluid_ml + sweat_ml if goals.fluid_ml else None
    servings = "serving" if goals.cherries == 1 else "servings"

    def goal_or_none(g: float) -> float | None:
        return g or None

    return Protection(
        [
            Protector(
                "fluids",
                "Fluids",
                v["fluids"],
                fluid_goal,
                fmt_value("fluids", v["fluids"], oz),
                f"goal {fmt_fluid(fluid_goal, oz)}" if fluid_goal else NO_GOAL,
            ),
            Protector(
                "dairy",
                "Low-fat dairy",
                v["dairy"],
                goal_or_none(goals.dairy),
                fmt_value("dairy", v["dairy"]),
                f"goal {goals.dairy:g} cup{'' if goals.dairy == 1 else 's'}"
                if goals.dairy
                else NO_GOAL,
            ),
            Protector(
                "coffee",
                "Coffee",
                v["coffee"],
                None,
                fmt_value("coffee", v["coffee"]),
                "if you drink it",
            ),
            Protector(
                "vitamin_c",
                "Vitamin C",
                v["vitamin_c"],
                goal_or_none(goals.vitamin_c_mg),
                fmt_value("vitamin_c", v["vitamin_c"]),
                f"goal {goals.vitamin_c_mg:,.0f} mg" if goals.vitamin_c_mg else NO_GOAL,
            ),
            Protector(
                "cherries",
                "Cherries",
                v["cherries"],
                goal_or_none(goals.cherries),
                fmt_value("cherries", v["cherries"]),
                f"goal {goals.cherries:g} {servings}" if goals.cherries else NO_GOAL,
            ),
        ],
        water_ml,
        sweat_ml,
        unknown,
        logged,
        oz,
    )


def _sum(book: ProfileBook, entries: list[FoodLog]) -> tuple[Exposure, int]:
    total, unknown = Exposure(), 0
    for e in entries:
        p = book.for_entry(e)
        if p is None or not p.protect_known:
            unknown += 1
        x = book.exposure(e)
        if x is not None:
            total += x
    return total, unknown


def daily(
    s: Session, tz: ZoneInfo, start: date, end: date, book: ProfileBook | None = None
) -> dict[date, Protection]:
    """Protection for every food day from `start` through `end`."""
    book = book or ProfileBook(s)
    goals = Goals.load(s)
    oz = fluid_oz(s)
    fd = FoodDays.load(s, tz, start, end)
    lo, hi = fd.start_of(start), fd.end_of(end)[0]
    entries = log.entries_by_day(s, start, end, fd)
    water: dict[date, float] = {}
    for w in s.scalars(select(WaterLog).where(WaterLog.drunk_at >= lo, WaterLog.drunk_at < hi)):
        water[fd.day_of(w.drunk_at)] = water.get(fd.day_of(w.drunk_at), 0.0) + w.ml
    sweat: dict[date, float] = {}
    for a in s.scalars(select(Activity).where(Activity.start_at >= lo, Activity.start_at < hi)):
        if a.water_ml:
            day = fd.day_of(a.start_at)
            sweat[day] = sweat.get(day, 0.0) + a.water_ml
    out = {}
    day = start
    while day <= end:
        rows = entries.get(day, [])
        x, unknown = _sum(book, rows)
        out[day] = build(
            x,
            water.get(day, 0.0),
            sweat.get(day, 0.0),
            goals,
            unknown,
            bool(rows) or day in water,
            oz,
        )
        day = date.fromordinal(day.toordinal() + 1)
    return out


def for_day(s: Session, tz: ZoneInfo, day: date, book: ProfileBook | None = None) -> Protection:
    return daily(s, tz, day, day, book)[day]


def summary(x: Exposure, oz: bool | None = None) -> str:
    """What an entry adds toward protection, e.g. "1 cup low-fat dairy · 80 mg vitamin C"."""
    parts = []
    if x.dairy_servings >= 0.05:
        parts.append(f"{_fmt_servings(x.dairy_servings)} cup low-fat dairy")
    if x.coffee_cups >= 0.05:
        parts.append(f"{fmt_value('coffee', x.coffee_cups)} coffee")
    if x.cherry_servings >= 0.05:
        parts.append(f"{_fmt_servings(x.cherry_servings)} serving cherries")
    if x.vitamin_c_mg >= 1:
        parts.append(f"{x.vitamin_c_mg:,.0f} mg vitamin C")
    if x.fluid_ml >= 1:
        parts.append(f"{fmt_fluid(x.fluid_ml, oz)} fluids")
    return " · ".join(parts)
