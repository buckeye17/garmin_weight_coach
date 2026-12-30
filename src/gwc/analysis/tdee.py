"""Daily expenditure (TDEE) estimates.

- Garmin: mean of Garmin's total kcal over the last 7 ended food days it has
  final numbers for.
- Adaptive: what you must have burned given what you ate and how your weight
  moved: mean intake on complete food days − ρ × weight slope. The slope is a
  least-squares fit to the daily weigh-ins in the window rather than the
  change in the smoothed trend, which takes weeks to settle on a new rate.
  Intake and weigh-ins come from the same days: from the first complete food
  day in the window, and when that's the start of logging after a break, from
  a week later, since the first days of a diet shed water and glycogen that
  would otherwise read as fat loss.

- Calibrated: Garmin's burn plus a correction learned from your weigh-ins by a
  Kalman filter. It tracks two unknowns day by day: your weight without water
  noise, which moves by (intake − Garmin's total − correction) ÷ ρ, and the
  correction itself, which starts at 0 ± CAL_PRIOR_SD (Garmin as the prior) and
  may drift CAL_DRIFT_SD a day. Each weigh-in nudges both, in proportion to how
  much more it says than the noise expected of it. Logged days are trusted to
  ±CAL_INTAKE_CV, less when some of the food was a rough guess
  (nutrition/certainty.py), and unlogged ones barely at all, so a gap in logging
  or weigh-ins leaves the correction where it was instead of moving it. With no
  weigh-ins yet it is simply Garmin's. Auto uses it.

Days marked sick are left out of the first two (the calibrated one skips their
weigh-ins and lets the weight level jump after them; see `run_calibration`):
illness swings appetite (down at first, often up while recovering), activity,
resting burn and water weight, none of which says much about the weeks ahead.
Garmin's average reaches back for 7 ordinary days. The adaptive fit drops their
intake and weigh-ins, and each stretch of them splits the weigh-ins into
segments that share one slope but each get their own level, so the water dip,
its rebound, and any real change while ill don't move the slope.

All three include whatever workouts you did. `exercise_kcal` is the average net
workout burn over the same days, and `base_kcal` is the estimate without it:
targets start from the base and add each day's own workouts (exercise.py).
Garmin's totals don't include workouts entered in the app, so its average leaves
them out; the adaptive and calibrated ones count them, since your weight
reflects them.

Steps likewise: `typical_step_kcal` is the median of Garmin's active kcal outside
workouts on the same days, and `step_kcal` the average amount above it. The base
leaves that out too, so a day that walks more than usual is credited on its own
day (targets.py) instead of again through the next week's average. Using the
median keeps one big day from raising "usual", which errs toward eating less.
"""

import math
import statistics
from dataclasses import dataclass
from datetime import date, timedelta

from gwc.analysis.days import DayRecord
from gwc.analysis.trend import Weighin

GARMIN_DAYS = 7
# Garmin's burn figures are known to run several percent off; this keeps the
# projection band from pretending 7 days of its own numbers pin TDEE down.
GARMIN_SYSTEMATIC_PCT = 0.05
ADAPTIVE_MIN_SPAN_DAYS = 14
ADAPTIVE_MIN_COMPLETE_DAYS = 10
ADAPTIVE_MIN_WEIGHINS = 4
# Logging that resumes after this many days without a complete food day is a new
# start, and the fit skips its first ADAPTIVE_SETTLE_DAYS.
ADAPTIVE_BREAK_DAYS = 7
ADAPTIVE_SETTLE_DAYS = 7
# Days with Garmin active kcal needed before steps are judged against "usual".
MIN_STEP_DAYS = 3

# Calibrated (Kalman filter). Ended food days it runs over; older ones are forgotten.
CAL_HISTORY_DAYS = 120
CAL_PRIOR_SD = 300.0  # kcal/day: how far Garmin may be off before any weigh-ins
CAL_DRIFT_SD = 15.0  # kcal/day the correction may change per day
CAL_WEIGHIN_SD = 0.6  # kg: water, salt and timing on an ordinary morning
# Weigh-ins in the days after being sick, while water comes back, count for less.
CAL_RECOVERY_WEIGHIN_SD = 1.0
CAL_RECOVERY_DAYS = 3
# Weight can jump this much (kg) after a sick spell or at a new start without
# implying anything about burn: the water lost or regained.
CAL_LEVEL_RESET_SD = 3.0
CAL_INTAKE_CV = 0.12  # a logged day's intake is trusted to ±12%
CAL_UNLOGGED_SD = 900.0  # kcal: a day not fully logged is a guess from recent ones
CAL_GARMIN_DAY_SD = 150.0  # kcal: Garmin's day-to-day error beyond its steady offset
CAL_NO_GARMIN_SD = 400.0  # kcal: a day without Garmin's final total
CAL_RECENT_INTAKE_DAYS = 14  # complete days averaged to guess an unlogged one


@dataclass(frozen=True)
class TdeeEstimate:
    method: str  # "garmin" | "adaptive" | "calibrated"
    kcal: float | None
    se: float | None
    ready: bool
    note: str
    days_used: int = 0
    resting_kcal: float | None = None  # Garmin only: mean resting (BMR) kcal
    intake_kcal: float | None = None  # adaptive only: mean intake on complete days
    slope_kg_per_week: float | None = None  # adaptive only
    exercise_kcal: float | None = None  # mean net workout kcal/day over the same days
    typical_step_kcal: float | None = None  # median active kcal/day outside workouts
    step_kcal: float | None = None  # mean active kcal/day above that
    offset_kcal: float | None = None  # calibrated only: correction to Garmin's burn
    weighins_used: int = 0  # calibrated only

    @property
    def base_kcal(self) -> float | None:
        """Burn without workouts or above-usual steps."""
        if self.kcal is None:
            return None
        return self.kcal - (self.exercise_kcal or 0.0) - (self.step_kcal or 0.0)

    @property
    def label(self) -> str:
        return LABELS[self.method]


LABELS = {"garmin": "Garmin", "adaptive": "Trend-based", "calibrated": "Calibrated"}


def _sd(values: list[float]) -> float:
    return statistics.stdev(values) if len(values) > 1 else 0.0


def mean_guess_se(days: list[DayRecord]) -> float:
    """How far rough guesses may put the mean intake of `days` off (kcal/day)."""
    return math.hypot(*(d.guess_sd for d in days)) / len(days) if days else 0.0


def step_stats(days: list[DayRecord]) -> dict[str, float | None]:
    """Usual (median) active kcal outside workouts, and the mean amount above it."""
    values = [d.step_kcal for d in days if d.has_garmin and d.step_kcal is not None]
    if len(values) < MIN_STEP_DAYS:
        return {"typical_step_kcal": None, "step_kcal": None}
    typical = statistics.median(values)
    return {
        "typical_step_kcal": typical,
        "step_kcal": statistics.fmean(max(0.0, v - typical) for v in values),
    }


def _garmin_days(ended: list[DayRecord], n: int = GARMIN_DAYS) -> list[DayRecord]:
    return [d for d in ended if d.has_garmin and not d.sick][-n:]


def garmin_tdee(ended: list[DayRecord], n: int = GARMIN_DAYS) -> TdeeEstimate:
    """`ended` is food days before today, oldest first."""
    days = _garmin_days(ended, n)
    if not days:
        return TdeeEstimate("garmin", None, None, False, "No Garmin daily totals yet.")
    totals = [d.garmin_total for d in days]
    resting = [d.garmin_resting for d in days if d.garmin_resting]
    mean = statistics.fmean(totals)
    se = math.hypot(_sd(totals) / math.sqrt(len(totals)), GARMIN_SYSTEMATIC_PCT * mean)
    return TdeeEstimate(
        "garmin",
        mean,
        se,
        True,
        f"Mean of Garmin's total burn over {len(days)} day{'s' * (len(days) != 1)}.",
        days_used=len(days),
        resting_kcal=statistics.fmean(resting) if resting else None,
        exercise_kcal=statistics.fmean(d.garmin_exercise for d in days),
        **step_stats(days),
    )


def _by_segment(
    points: list[tuple[float, float]], segments: list[int] | None
) -> list[list[tuple[float, float]]]:
    groups: dict[int, list[tuple[float, float]]] = {}
    for i, p in enumerate(points):
        groups.setdefault(segments[i] if segments else 0, []).append(p)
    return list(groups.values())


def _sxx(group: list[tuple[float, float]]) -> float:
    mx = statistics.fmean(x for x, _ in group)
    return sum((x - mx) ** 2 for x, _ in group)


def can_fit(points: list[tuple[float, float]], segments: list[int] | None = None) -> bool:
    """Whether some segment has weigh-ins on two different days."""
    return any(_sxx(g) > 0 for g in _by_segment(points, segments))


def linear_slope(
    points: list[tuple[float, float]], segments: list[int] | None = None
) -> tuple[float, float]:
    """Least-squares slope and its standard error.

    With `segments` (one label per point), each segment gets its own intercept and
    they share the slope: the pooled within-segment fit.
    """
    groups = _by_segment(points, segments)
    sxx = sxy = 0.0
    for g in groups:
        mx = statistics.fmean(x for x, _ in g)
        my = statistics.fmean(y for _, y in g)
        sxx += sum((x - mx) ** 2 for x, _ in g)
        sxy += sum((x - mx) * (y - my) for x, y in g)
    slope = sxy / sxx
    dof = len(points) - len(groups) - 1
    if dof <= 0:
        return slope, 0.0
    resid = 0.0
    for g in groups:
        mx = statistics.fmean(x for x, _ in g)
        my = statistics.fmean(y for _, y in g)
        resid += sum((y - my - slope * (x - mx)) ** 2 for x, y in g)
    return slope, math.sqrt(resid / dof / sxx)


def segments_of(days: list[DayRecord]) -> dict[date, int]:
    """Segment number of each day not sick: one more after each stretch of sick days."""
    out: dict[date, int] = {}
    seg, prev_sick = 0, False
    for d in days:
        if not d.sick:
            out[d.day] = seg
        elif not prev_sick:
            seg += 1
        prev_sick = d.sick
    return out


def adaptive_history_days(window: int) -> int:
    """Ended days `adaptive_tdee` needs to see a logging start that is still settling."""
    return window + ADAPTIVE_SETTLE_DAYS + ADAPTIVE_BREAK_DAYS


def fit_start(ended: list[DayRecord], window: int) -> tuple[date | None, bool]:
    """First day the adaptive fit uses, and whether it skips a new start's settling days.

    That's the first complete food day in the window, or a week after logging resumed
    following a break, whichever is later. History that doesn't reach back far enough
    to see a break counts as logging that's been going all along.
    """
    first = next((d.day for d in ended[-window:] if d.complete), None)
    if first is None:
        return None, False
    known = {d.day for d in ended}
    logged = {d.day for d in ended if d.complete}
    start = first
    while start + timedelta(days=ADAPTIVE_SETTLE_DAYS) > first:
        before = [start - timedelta(days=k) for k in range(1, ADAPTIVE_BREAK_DAYS + 1)]
        if not all(d in known for d in before):
            return first, False
        earlier = [d for d in before if d in logged]
        if not earlier:
            return start + timedelta(days=ADAPTIVE_SETTLE_DAYS), True
        start = max(earlier)
    return first, False


def adaptive_tdee(
    ended: list[DayRecord],
    weighins: list[Weighin],
    rho: float,
    window: int = 21,
) -> TdeeEstimate:
    start, settling = fit_start(ended, window)
    days = [d for d in ended[-window:] if start is not None and d.day >= start]
    if not days:
        note = "settling after you started logging" if settling else "no food days yet"
        return TdeeEstimate("adaptive", None, None, False, f"Calibrating: {note}.")
    first = days[0].day
    seg = segments_of(days)
    ordinary = [d for d in days if not d.sick]
    off = len(days) - len(ordinary)
    complete = [d.kcal for d in ordinary if d.complete]
    used = [w for w in weighins if w.day in seg]
    points = [((w.day - first).days, w.weight_kg) for w in used]
    segments = [seg[w.day] for w in used]
    span = (points[-1][0] - points[0][0] + 1) if points else 0

    missing = []
    if len(complete) < ADAPTIVE_MIN_COMPLETE_DAYS:
        missing.append(f"{len(complete)} of {ADAPTIVE_MIN_COMPLETE_DAYS} complete food days")
    if span < ADAPTIVE_MIN_SPAN_DAYS or len(points) < ADAPTIVE_MIN_WEIGHINS:
        missing.append(f"weigh-ins spanning {span} of {ADAPTIVE_MIN_SPAN_DAYS} days")
    elif not can_fit(points, segments):
        missing.append("two weigh-in days between sick spells")
    if missing:
        return TdeeEstimate(
            "adaptive",
            None,
            None,
            False,
            "Calibrating: "
            + ", ".join(missing)
            + (f" since {first:%b} {first.day}" if settling else f" in the last {window}")
            + ".",
            days_used=len(complete),
        )

    intake = statistics.fmean(complete)
    slope, slope_se = linear_slope(points, segments)
    kcal = intake - rho * slope
    guess_se = mean_guess_se([d for d in ordinary if d.complete])
    se = math.hypot(_sd(complete) / math.sqrt(len(complete)), rho * slope_se, guess_se)
    return TdeeEstimate(
        "adaptive",
        kcal,
        se,
        True,
        f"From {len(complete)} complete food days and {len(points)} weigh-ins "
        f"in the last {window} days"
        + (f", leaving out {off} sick day{'s' * (off != 1)}." if off else "."),
        days_used=len(complete),
        intake_kcal=intake,
        slope_kg_per_week=slope * 7,
        exercise_kcal=statistics.fmean(d.garmin_exercise + d.manual_exercise for d in ordinary),
        **step_stats(ordinary),
    )


@dataclass
class CalibrationFilter:
    """Kalman filter over [weight without water noise (kg), correction to Garmin (kcal/day)].

    `p_*` are the covariances. The weight is unknown (None) until the first weigh-in.
    """

    weight: float | None = None
    offset: float = 0.0
    p_ww: float = 0.0
    p_wo: float = 0.0
    p_oo: float = CAL_PRIOR_SD**2

    def weigh(self, kg: float, sd: float, reset: bool = False) -> None:
        """A morning weigh-in. `reset` first lets the weight level jump (water)."""
        if self.weight is None:
            self.weight, self.p_ww, self.p_wo = kg, sd**2, 0.0
            return
        if reset:
            self.p_ww += CAL_LEVEL_RESET_SD**2
        s = self.p_ww + sd**2
        k_w, k_o = self.p_ww / s, self.p_wo / s
        err = kg - self.weight
        self.weight += k_w * err
        self.offset += k_o * err
        self.p_oo -= k_o * self.p_wo
        self.p_ww *= 1 - k_w
        self.p_wo *= 1 - k_w

    def eat(self, net_kcal: float, sd: float, rho: float) -> None:
        """A day's intake minus Garmin's burn (`net_kcal`, ± `sd`), then a day's drift."""
        if self.weight is None:
            return
        a = -1 / rho
        self.weight += (net_kcal - self.offset) / rho
        self.p_ww += 2 * a * self.p_wo + a * a * self.p_oo + (sd / rho) ** 2
        self.p_wo += a * self.p_oo
        self.p_oo += CAL_DRIFT_SD**2


def run_calibration(
    days: list[DayRecord],
    weighins: list[Weighin],
    rho: float,
    garmin_kcal: float,
    today_sick: bool = False,
) -> tuple[CalibrationFilter, int, date | None]:
    """The filter after `days` (consecutive ended food days, oldest first) and the next
    morning's weigh-in, with how many weigh-ins it used and the first one's day.

    It starts at the first logged day. The first week after logging starts (or resumes
    after ADAPTIVE_BREAK_DAYS without it) sheds water and glycogen, so its weigh-ins are
    skipped and the weight level may jump after it. Sick days' weigh-ins are skipped too,
    the level may jump after a sick spell, and the few days after count for less.
    History that doesn't reach back far enough to see a break counts as ongoing logging.
    """
    f = CalibrationFilter()
    first = next((i for i, d in enumerate(days) if d.complete), None)
    if first is None:
        return f, 0, None
    kg_by_day = {w.day: w.weight_kg for w in weighins}
    recent: list[float] = []
    used, since = 0, None
    last_logged: date | None = None
    settle_until: date | None = None
    last_sick: date | None = None
    reset = False

    def weigh_in(day: date, sick: bool) -> None:
        nonlocal used, since, reset, last_sick
        if sick:
            last_sick, reset = day, True
            return
        kg = kg_by_day.get(day)
        if kg is None or (settle_until is not None and day < settle_until):
            return
        recovering = last_sick is not None and (day - last_sick).days <= CAL_RECOVERY_DAYS
        f.weigh(kg, CAL_RECOVERY_WEIGHIN_SD if recovering else CAL_WEIGHIN_SD, reset)
        reset = False
        used += 1
        since = since or day

    for d in days[first:]:
        if d.complete:
            gap = (d.day - last_logged).days - 1 if last_logged else first
            if gap >= ADAPTIVE_BREAK_DAYS:
                settle_until, reset = d.day + timedelta(days=ADAPTIVE_SETTLE_DAYS), True
            last_logged = d.day
        weigh_in(d.day, d.sick)

        burn = (d.garmin_total if d.has_garmin else garmin_kcal) + d.manual_exercise
        burn_sd = CAL_GARMIN_DAY_SD if d.has_garmin else CAL_NO_GARMIN_SD
        if d.complete:
            intake, intake_sd = d.kcal, math.hypot(CAL_INTAKE_CV * d.kcal, d.guess_sd)
            if not d.sick:
                recent = (recent + [d.kcal])[-CAL_RECENT_INTAKE_DAYS:]
        else:
            intake = statistics.fmean(recent) if recent else burn + f.offset
            intake_sd = CAL_UNLOGGED_SD
        f.eat(intake - burn, math.hypot(intake_sd, burn_sd), rho)
    weigh_in(days[-1].day + timedelta(days=1), today_sick)
    return f, used, since


def calibrated_tdee(
    ended: list[DayRecord],
    weighins: list[Weighin],
    rho: float | None,
    garmin: TdeeEstimate,
    today_sick: bool = False,
) -> TdeeEstimate:
    """Garmin's 7-day burn plus the correction your weigh-ins imply (see the module doc)."""
    if not garmin.ready or garmin.kcal is None:
        return TdeeEstimate("calibrated", None, None, False, garmin.note)
    days = _garmin_days(ended)
    totals = [d.garmin_total for d in days]
    history = ended[-CAL_HISTORY_DAYS:]
    f, used, since = run_calibration(history, weighins, rho or 7700.0, garmin.kcal, today_sick)
    if used and since is not None:
        sign = "+" if f.offset >= 0 else "−"
        note = (
            f"Garmin's burn {sign} {abs(f.offset):,.0f} kcal/day, the correction your "
            f"{used} weigh-in{'s' * (used != 1)} since {since:%b} {since.day} point to."
        )
    else:
        note = "Garmin's burn, until there are weigh-ins since you started logging to check it."
    return TdeeEstimate(
        "calibrated",
        garmin.kcal + statistics.fmean(d.manual_exercise for d in days) + f.offset,
        math.hypot(_sd(totals) / math.sqrt(len(totals)), math.sqrt(f.p_oo)),
        True,
        note,
        days_used=len(days),
        resting_kcal=garmin.resting_kcal,
        exercise_kcal=statistics.fmean(d.garmin_exercise + d.manual_exercise for d in days),
        typical_step_kcal=garmin.typical_step_kcal,
        step_kcal=garmin.step_kcal,
        offset_kcal=f.offset,
        weighins_used=used,
    )


def choose(
    method: str, garmin: TdeeEstimate, adaptive: TdeeEstimate, calibrated: TdeeEstimate
) -> TdeeEstimate:
    """The estimate that sets targets: `auto` is the calibrated one."""
    if method == "garmin":
        return garmin
    if method == "adaptive":
        return adaptive if adaptive.ready else garmin
    if calibrated.ready:
        return calibrated
    return adaptive if method == "auto" and adaptive.ready else garmin


def ended_days(records: list[DayRecord], today: date) -> list[DayRecord]:
    return [r for r in records if r.day < today]
