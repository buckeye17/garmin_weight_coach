"""How sure a logged entry's calories are.

Most entries come from a scale, a label or a published menu and carry no mark. One whose
portion or recipe is a guess (a friend's casserole, a plate photo) can be marked rough or
very rough instead of flagging the whole day as not fully logged: the day still counts,
and what uses it knows how much of it was guessed.

A mark's share is the typical error, one standard deviation, so "± 420 kcal" covers the
truth about two times in three. Guesses on the same day are assumed to miss in the same
direction, so their errors add up: a plate split into five entries is exactly as uncertain
as the same plate logged as one. Guesses on different days are independent.
"""

from collections.abc import Iterable
from typing import Any

NORMAL = "normal"  # stored as None
ROUGH = "rough"
VERY_ROUGH = "very_rough"

ERROR_SHARE = {ROUGH: 0.30, VERY_ROUGH: 0.60}
LABELS = {ROUGH: "Rough guess", VERY_ROUGH: "Very rough"}
OPTIONS = [
    {"value": NORMAL, "label": "Reliable numbers"},
    *({"value": k, "label": f"{LABELS[k]} (±{share:.0%})"} for k, share in ERROR_SHARE.items()),
]


def clean(value: str | None) -> str | None:
    """A mark as stored: None unless it's one of the rough ones."""
    return value if value in ERROR_SHARE else None


def error_kcal(kcal: float | None, certainty: str | None) -> float:
    """The typical error of one entry's calories beyond an ordinary entry's."""
    return ERROR_SHARE.get(certainty or NORMAL, 0.0) * (kcal or 0.0)


def day_error_kcal(entries: Iterable[Any]) -> float:
    """The typical error the rough guesses among one day's entries add to its total."""
    return sum(error_kcal(e.kcal, e.certainty) for e in entries)


def plus_minus(error: float) -> str:
    """' ± 420' for a total with guesses in it, else nothing. To the nearest 10 kcal."""
    rounded = round(error / 10) * 10
    return f" ± {rounded:,.0f}" if rounded else ""
