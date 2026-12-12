"""SPEC §6: which holdings to sell at this run, and why. All in code."""
from __future__ import annotations

import math
from datetime import date
from typing import Mapping, Sequence

from .config import ActiveConditions, PilotConfig
from .state import Holding, OrderIntent, Quote, trading_days_after

EPS = 1e-9
QTY_DECIMALS = 1_000_000  # Alpaca accepts fractional quantities to 9 places; 6 is plenty


def _blocked(h: Holding, cond: ActiveConditions) -> bool:
    if h.symbol in cond.blocked_symbols or h.sector in cond.blocked_sectors:
        return True
    return cond.allowed_sectors is not None and h.sector not in cond.allowed_sectors


def _price_rule(h: Holding, quote: Quote | None, cond: ActiveConditions) -> str | None:
    if quote is None or not quote.latest or h.entry_price <= 0:
        return None
    change_pct = (quote.latest / h.entry_price - 1) * 100
    if change_pct <= -cond.stop_loss_pct + EPS:
        return "stop_loss"
    if change_pct >= cond.take_profit_pct - EPS:
        return "take_profit"
    return None


def full_exit_rule(h: Holding, quote: Quote | None, cond: ActiveConditions, pilot: PilotConfig, *,
                   job: str, today: date, trading_days: Sequence[date], bad_news: frozenset[str]) -> str | None:
    if pilot.pilot.flat_by_end and job == "close" and today >= pilot.pilot.end:
        return "end_of_pilot"
    if cond.close_all_now:
        return "close_all"
    if _blocked(h, cond):
        return "blocked"
    if h.symbol in bad_news:
        return "bad_news"
    price_rule = _price_rule(h, quote, cond)
    if price_rule:
        return price_rule
    held = trading_days_after(h.entry_date, today, trading_days)
    if held > cond.max_hold_days or (held == cond.max_hold_days and job == "close"):
        return "max_hold"
    return None


def _round_up(qty: float, whole: bool) -> float:
    return float(math.ceil(qty - EPS)) if whole else math.ceil(qty * QTY_DECIMALS - EPS) / QTY_DECIMALS


def trim_qty(h: Holding, quote: Quote | None, cond: ActiveConditions, pilot: PilotConfig, equity: float, whole: bool) -> float:
    """D19: sell a holding above max_weight back down to trim_to_weight (scaled if the cap was tightened)."""
    if quote is None or not quote.latest or equity <= 0:
        return 0.0
    if h.qty * quote.latest / equity <= cond.max_weight + EPS:
        return 0.0
    target_weight = cond.max_weight * pilot.risk.trim_to_weight / pilot.risk.max_weight
    keep = target_weight * equity / quote.latest
    return min(h.qty, _round_up(h.qty - keep, whole))


def plan_exits(holdings: Sequence[Holding], quotes: Mapping[str, Quote], conditions: ActiveConditions, pilot: PilotConfig, *,
               job: str, today: date, trading_days: Sequence[date], equity: float,
               bad_news: frozenset[str] = frozenset(), whole_share_symbols: frozenset[str] = frozenset()) -> tuple[OrderIntent, ...]:
    intents = []
    for h in holdings:
        quote = quotes.get(h.symbol)
        rule = full_exit_rule(h, quote, conditions, pilot, job=job, today=today, trading_days=trading_days, bad_news=bad_news)
        if rule:
            intents.append(OrderIntent(symbol=h.symbol, side="sell", rule=rule, qty=h.qty, sector=h.sector,
                                       ref_price=quote.latest if quote else None))
            continue
        qty = trim_qty(h, quote, conditions, pilot, equity, h.symbol in whole_share_symbols)
        if qty > 0:
            intents.append(OrderIntent(symbol=h.symbol, side="sell", rule="trim", qty=qty, sector=h.sector, ref_price=quote.latest))
    return tuple(intents)
