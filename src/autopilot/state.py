"""Frozen value types shared by exits, the gate and orders, plus trading-day arithmetic."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal, Sequence

Side = Literal["buy", "sell"]
Citation = tuple[str, str]  # (source, url)


@dataclass(frozen=True)
class Holding:
    symbol: str
    sector: str
    qty: float
    entry_price: float
    entry_date: date
    proposal_id: str = ""


@dataclass(frozen=True)
class Quote:
    latest: float | None
    prior_close: float | None


@dataclass(frozen=True)
class AccountState:
    equity: float
    cash: float
    last_equity: float   # equity at the previous close (Alpaca's last_equity)
    peak_equity: float
    is_paper: bool


@dataclass(frozen=True)
class AssetInfo:
    tradable: bool
    fractionable: bool


@dataclass(frozen=True)
class BuyCandidate:
    """A scored BUY from the proposer (S3). Code sized it; the gate decides."""
    proposal_id: str
    symbol: str
    score: float
    notional: float
    citations: tuple[Citation, ...]
    reason: str = ""


@dataclass(frozen=True)
class OrderIntent:
    symbol: str
    side: Side
    rule: str
    qty: float | None = None
    notional: float | None = None
    ref_price: float | None = None
    sector: str = ""
    proposal_id: str = ""
    score: float | None = None
    reason: str = ""
    citations: tuple[Citation, ...] = ()
    sell_by: date | None = None


def trading_days_after(start: date, end: date, calendar: Sequence[date]) -> int:
    """How many trading days fall after `start`, up to and including `end`."""
    return sum(1 for day in calendar if start < day <= end)


def nth_trading_day_after(start: date, n: int, calendar: Sequence[date]) -> date | None:
    later = sorted(day for day in calendar if day > start)
    return later[n - 1] if 0 < n <= len(later) else None


def sell_by_date(entry: date, max_hold_days: int, calendar: Sequence[date], pilot_end: date) -> date:
    due = nth_trading_day_after(entry, max_hold_days, calendar)
    return pilot_end if due is None or due > pilot_end else due
