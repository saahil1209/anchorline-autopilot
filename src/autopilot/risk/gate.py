"""SPEC §7: the deterministic risk gate. It has the final say on every order (hard rule 2).

evaluate() runs checks 1 to 17 in order and returns a GateResult. Its ApprovedOrders is the only
object orders.submit() accepts: it can only be built here, and submit() also checks it was issued here.
"""
from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from typing import Mapping, Sequence

from ..config import ActiveConditions, PilotConfig
from ..state import AccountState, AssetInfo, BuyCandidate, Holding, OrderIntent, Quote, sell_by_date, trading_days_after

EPS = 1e-9
_TOKEN = object()
_ISSUED: dict[int, "ApprovedOrders"] = {}


@dataclass(frozen=True)
class ApprovedOrders:
    run_id: str
    sells: tuple[OrderIntent, ...]
    buys: tuple[OrderIntent, ...]
    cash_available: float      # cash minus the cash floor, before any sell proceeds
    create_halt: bool
    mode: str
    _token: object = field(default=None, repr=False, compare=False)

    def __post_init__(self):
        if self._token is not _TOKEN:
            raise TypeError("ApprovedOrders can only be created by the risk gate")


def _issue(**kwargs) -> ApprovedOrders:
    approved = ApprovedOrders(**kwargs, _token=_TOKEN)
    _ISSUED[id(approved)] = approved
    return approved


def is_issued(obj: object) -> bool:
    return isinstance(obj, ApprovedOrders) and _ISSUED.get(id(obj)) is obj


def consume(approved: ApprovedOrders) -> None:
    """Each approval can be submitted once."""
    if not is_issued(approved):
        raise TypeError("not an approval issued by the risk gate")
    del _ISSUED[id(approved)]


@dataclass(frozen=True)
class Rejection:
    symbol: str
    side: str
    check: int
    reason: str


@dataclass(frozen=True)
class GateInput:
    run_id: str
    job: str
    today: date
    account: AccountState
    holdings: tuple[Holding, ...]
    quotes: Mapping[str, Quote]
    assets: Mapping[str, AssetInfo]
    universe: Mapping[str, str]            # symbol -> GICS sector
    benchmark: str
    conditions: ActiveConditions | None    # None: the conditions could not be read
    exits: tuple[OrderIntent, ...]
    buys: tuple[BuyCandidate, ...]
    halted: bool
    market_open: bool
    in_window: bool
    run_has_orders: bool
    reconciled: bool
    last_sold: Mapping[str, date]
    buys_today: int
    trading_days: Sequence[date]
    pilot_end: date


@dataclass(frozen=True)
class GateResult:
    approved: ApprovedOrders
    rejected: tuple[Rejection, ...]
    mode: str                      # normal | exits_only | blocked | drawdown_halt
    notes: tuple[str, ...] = ()

    def lines(self) -> list[str]:
        out = [f"gate mode: {self.mode}" + (f" ({'; '.join(self.notes)})" if self.notes else "")]
        for o in self.approved.sells + self.approved.buys:
            size = f"qty {o.qty:g}" if o.qty is not None else f"${o.notional:,.2f}"
            out.append(f"  APPROVED {o.side} {o.symbol} {size} [{o.rule}]")
        for r in self.rejected:
            out.append(f"  REJECTED {r.side} {r.symbol}: check {r.check}, {r.reason}")
        if len(out) == 1:
            out.append("  no orders")
        return out


def _all_rejected(inp: GateInput, check: int, reason: str) -> tuple[Rejection, ...]:
    return tuple(Rejection(o.symbol, "sell", check, reason) for o in inp.exits) + \
        tuple(Rejection(b.symbol, "buy", check, reason) for b in inp.buys)


def _run_blocker(inp: GateInput) -> tuple[int, str] | None:
    if inp.halted:
        return 1, "data/HALT exists"
    if not inp.account.is_paper:
        return 2, "not a paper account"
    if not inp.market_open:
        return 3, "market is closed"
    if not inp.in_window:
        return 3, "outside this job's window"
    if inp.run_has_orders:
        return 4, f"orders already exist for {inp.run_id}"
    return None


def _exits_only_reason(inp: GateInput, pilot: PilotConfig) -> tuple[int, str] | None:
    acct = inp.account
    if not inp.reconciled:
        return 5, "positions do not match Alpaca"
    if acct.last_equity > 0 and acct.equity < acct.last_equity * (1 - pilot.risk.daily_loss_stop_pct / 100) - EPS:
        return 7, f"daily loss beyond {pilot.risk.daily_loss_stop_pct:g}%"
    if inp.conditions is None:
        return 8, "conditions unreadable"
    if inp.conditions.pause_new_buys:
        return 8, "new buys paused by email"
    if inp.conditions.close_all_now:
        return 8, "close_all_now is in force: selling, not buying (D30)"
    return None


def _check_sells(intents: Sequence[OrderIntent], inp: GateInput, max_orders: int) -> tuple[list[OrderIntent], list[Rejection]]:
    held = {h.symbol: h.qty for h in inp.holdings}
    approved, rejected, seen = [], [], set()
    for o in intents:
        if o.symbol not in held:
            rejected.append(Rejection(o.symbol, "sell", 16, "not held"))
        elif o.symbol in seen:
            rejected.append(Rejection(o.symbol, "sell", 16, "duplicate sell in this run"))
        elif o.qty is None or o.qty <= 0 or o.qty > held[o.symbol] + EPS:
            rejected.append(Rejection(o.symbol, "sell", 16, f"quantity {o.qty} not covered by {held[o.symbol]:g} held"))
        elif len(approved) >= max_orders:
            rejected.append(Rejection(o.symbol, "sell", 17, "max_orders_per_run reached"))
        else:
            approved.append(o)
            seen.add(o.symbol)
    return approved, rejected


def _blocked_by_conditions(symbol: str, sector: str, cond: ActiveConditions) -> bool:
    if symbol in cond.blocked_symbols or sector in cond.blocked_sectors:
        return True
    return cond.allowed_sectors is not None and sector not in cond.allowed_sectors


def _valid_citations(c: BuyCandidate) -> bool:
    return bool(c.proposal_id) and bool(c.citations) and all(url.startswith("https://") for _, url in c.citations)


def _price_problem(quote: Quote | None, pilot: PilotConfig) -> str | None:
    if quote is None or not quote.latest or not quote.prior_close or quote.latest <= 0 or quote.prior_close <= 0:
        return "no usable latest price and prior close"
    gap = abs(quote.latest / quote.prior_close - 1) * 100
    if gap > pilot.risk.max_price_gap_pct + EPS:
        return f"price moved {gap:.1f}% from the prior close"
    if quote.latest > quote.prior_close * (1 + pilot.propose.max_chase_pct / 100) + EPS:
        return f"chase: more than {pilot.propose.max_chase_pct:g}% above the prior close"
    return None


@dataclass
class _BuyBook:
    """Running totals while buys are approved one by one (local to one evaluate() call)."""
    cash_budget: float
    open_symbols: set[str]
    sector_counts: Counter
    new_buys: int
    total_orders: int


def _check_one_buy(c: BuyCandidate, inp: GateInput, pilot: PilotConfig, book: _BuyBook) -> tuple[OrderIntent | None, Rejection | None]:
    cond, acct, risk = inp.conditions, inp.account, pilot.risk

    def reject(check: int, reason: str):
        return None, Rejection(c.symbol, "buy", check, reason)

    sector = inp.universe.get(c.symbol)
    asset = inp.assets.get(c.symbol)
    if sector is None or c.symbol == inp.benchmark:
        return reject(9, "not in the universe")
    if asset is None or not asset.tradable:
        return reject(9, "Alpaca does not show it active and tradable")
    if _blocked_by_conditions(c.symbol, sector, cond):
        return reject(9, "blocked by the active conditions")

    quote = inp.quotes.get(c.symbol)
    latest = quote.latest if quote and quote.latest and quote.latest > 0 else None
    qty = None if asset.fractionable or latest is None else float(math.floor(c.notional / latest + EPS))
    cost = c.notional if qty is None else qty * latest
    if cost > book.cash_budget + EPS:
        return reject(10, f"needs ${cost:,.2f}, cash above the floor is ${book.cash_budget:,.2f}")
    if cost > cond.max_weight * acct.equity + EPS:
        return reject(11, f"${cost:,.2f} is above {cond.max_weight:.1%} of equity")
    if qty is not None and qty < 1:
        return reject(11, "one share costs more than the buy size")
    if len(book.open_symbols) >= cond.max_open_positions:
        return reject(12, "max_open_positions reached")
    if book.sector_counts[sector] >= cond.max_per_sector:
        return reject(12, f"max_per_sector reached for {sector}")
    if not _valid_citations(c):
        return reject(13, "no cited item with a verified https link")
    problem = _price_problem(quote, pilot)
    if problem:
        return reject(14, problem)
    if c.symbol in {h.symbol for h in inp.holdings}:
        return reject(15, "already held")
    sold = inp.last_sold.get(c.symbol)
    if sold is not None and trading_days_after(sold, inp.today, inp.trading_days) < risk.no_rebuy_days:
        return reject(15, f"sold within {risk.no_rebuy_days} trading day(s)")
    if book.new_buys >= cond.max_new_per_run:
        return reject(17, "max_new_per_run reached")
    if inp.buys_today + book.new_buys >= cond.max_new_buys_per_day:
        return reject(17, "max_new_buys_per_day reached")
    if book.total_orders >= risk.max_orders_per_run:
        return reject(17, "max_orders_per_run reached")

    book.cash_budget -= cost
    book.open_symbols.add(c.symbol)
    book.sector_counts[sector] += 1
    book.new_buys += 1
    book.total_orders += 1
    order = OrderIntent(
        symbol=c.symbol, side="buy", rule="news", qty=qty, notional=None if qty is not None else round(c.notional, 2),
        ref_price=latest, sector=sector, proposal_id=c.proposal_id, score=c.score, reason=c.reason, citations=c.citations,
        sell_by=sell_by_date(inp.today, cond.max_hold_days, inp.trading_days, inp.pilot_end),
    )
    return order, None


def _check_buys(inp: GateInput, pilot: PilotConfig, sells: Sequence[OrderIntent]) -> tuple[list[OrderIntent], list[Rejection]]:
    acct = inp.account
    proceeds = sum(o.qty * inp.quotes[o.symbol].latest for o in sells
                   if inp.quotes.get(o.symbol) and inp.quotes[o.symbol].latest)
    held = {h.symbol: h.qty for h in inp.holdings}
    fully_sold = {o.symbol for o in sells if o.qty >= held[o.symbol] - EPS}
    remaining = [h for h in inp.holdings if h.symbol not in fully_sold]
    book = _BuyBook(
        cash_budget=acct.cash - inp.conditions.min_cash_weight * acct.equity + proceeds,
        open_symbols={h.symbol for h in remaining},
        sector_counts=Counter(h.sector for h in remaining),
        new_buys=0, total_orders=len(sells),
    )
    sold_now = {o.symbol for o in sells}
    approved, rejected = [], []
    for c in sorted(inp.buys, key=lambda b: (-b.score, b.symbol)):
        if c.symbol in sold_now:
            rejected.append(Rejection(c.symbol, "buy", 15, "sold in this run"))
            continue
        order, rejection = _check_one_buy(c, inp, pilot, book)
        if order:
            approved.append(order)
        else:
            rejected.append(rejection)
    return approved, rejected


def evaluate(inp: GateInput, pilot: PilotConfig) -> GateResult:
    acct = inp.account
    cash_floor = (inp.conditions.min_cash_weight if inp.conditions else pilot.risk.min_cash_weight) * acct.equity
    issue = dict(run_id=inp.run_id, cash_available=acct.cash - cash_floor)

    blocker = _run_blocker(inp)
    if blocker:
        approved = _issue(sells=(), buys=(), create_halt=False, mode="blocked", **issue)
        return GateResult(approved, _all_rejected(inp, *blocker), "blocked", (blocker[1],))

    if acct.equity < acct.peak_equity * (1 - pilot.risk.drawdown_halt_pct / 100) - EPS:
        sell_all = tuple(OrderIntent(symbol=h.symbol, side="sell", rule="drawdown_halt", qty=h.qty, sector=h.sector) for h in inp.holdings)
        sells, rejected = _check_sells(sell_all, inp, max(pilot.risk.max_orders_per_run, len(sell_all)))
        rejected += [Rejection(b.symbol, "buy", 6, "drawdown halt") for b in inp.buys]
        note = f"equity {acct.equity:,.2f} is more than {pilot.risk.drawdown_halt_pct:g}% below the peak {acct.peak_equity:,.2f}"
        approved = _issue(sells=tuple(sells), buys=(), create_halt=True, mode="drawdown_halt", **issue)
        return GateResult(approved, tuple(rejected), "drawdown_halt", (note,))

    sells, rejected = _check_sells(inp.exits, inp, pilot.risk.max_orders_per_run)
    exits_only = _exits_only_reason(inp, pilot)
    if exits_only:
        rejected += [Rejection(b.symbol, "buy", exits_only[0], exits_only[1]) for b in inp.buys]
        approved = _issue(sells=tuple(sells), buys=(), create_halt=False, mode="exits_only", **issue)
        return GateResult(approved, tuple(rejected), "exits_only", (exits_only[1],))

    buys, buy_rejections = _check_buys(inp, pilot, sells)
    approved = _issue(sells=tuple(sells), buys=tuple(buys), create_halt=False, mode="normal", **issue)
    return GateResult(approved, tuple(rejected + buy_rejections), "normal")
