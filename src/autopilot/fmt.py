"""One set of number formats, used by the report and the dashboard, so a figure reads the same everywhere."""
from __future__ import annotations

from datetime import date, datetime

from .schedule import ET, IST


def usd(value: float | None, places: int = 2) -> str:
    if value is None:
        return "n/a"
    return f"-${abs(value):,.{places}f}" if value < 0 else f"${value:,.{places}f}"


def pct(value: float | None, places: int = 2) -> str:
    return "n/a" if value is None else f"{value:+.{places}f}%"


def pts(value: float | None) -> str:
    return "n/a" if value is None else f"{value:+.2f} pts"


def day(value: date | datetime | None) -> str:
    return "" if value is None else value.strftime("%a %d %b")


def both_clocks(moment: datetime) -> str:
    return f"{moment.astimezone(IST):%a %d %b %H:%M} IST / {moment.astimezone(ET):%H:%M} ET"


FILTERS = {"usd": usd, "pct": pct, "pts": pts, "day": day, "usd0": lambda v: usd(v, 0)}
