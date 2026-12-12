"""SPEC §8: send the gate's approved orders, sells first, wait for fills, and record positions.

submit() accepts only an ApprovedOrders issued by risk/gate.py, once, for its own run_id (hard rule 2).
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date, datetime
from typing import Callable, Mapping, Sequence

from .broker import Broker, BrokerOrder
from .halt import create_halt
from .logs import JsonlLog
from .risk.gate import ApprovedOrders, consume, is_issued
from .schedule import to_et
from .state import Holding, OrderIntent

EPS = 1e-9
TERMINAL = frozenset({"filled", "canceled", "expired", "rejected", "done_for_day", "stopped", "suspended", "replaced"})


class NotApproved(TypeError):
    """submit() was given something other than a fresh approval from the risk gate."""


@dataclass(frozen=True)
class SubmitReport:
    status: str                          # done | already_submitted | market_closed | nothing_to_do
    orders: tuple[BrokerOrder, ...] = ()
    skipped: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()
    halted: bool = False
    unsold: tuple[str, ...] = ()         # drawdown halt: symbols whose sell did not fully fill


def client_order_id(run_id: str, symbol: str, side: str) -> str:
    return f"ap-{run_id}-{symbol}-{side}"


@dataclass(frozen=True)
class _Ctx:
    run_id: str
    broker: Broker
    log: JsonlLog
    timeout_s: float
    poll_s: float
    sleep: Callable[[float], None]
    monotonic: Callable[[], float]
    cancel_grace_s: float

    def record(self, event: str, **fields) -> None:
        self.log.append("orders", {"run_id": self.run_id, "event": event, **fields})


def _lookup(ctx: _Ctx, coid: str) -> BrokerOrder | None:
    try:
        return ctx.broker.get_order_by_client_id(coid)
    except Exception:  # noqa: BLE001 - not found or unreachable: treated as not placed
        return None


def _place(ctx: _Ctx, intents: Sequence[OrderIntent]) -> tuple[dict[str, tuple[OrderIntent, BrokerOrder]], list[str]]:
    placed, errors = {}, []
    for o in intents:
        coid = client_order_id(ctx.run_id, o.symbol, o.side)
        try:
            order = ctx.broker.submit(symbol=o.symbol, side=o.side, client_order_id=coid, qty=o.qty, notional=o.notional)
        except Exception as exc:  # noqa: BLE001 - one failed order must not stop the others
            message = f"{o.side} {o.symbol}: {type(exc).__name__}: {exc}"
            order = _lookup(ctx, coid)  # a timeout can still mean Alpaca accepted it
            if order is None:
                errors.append(message)
                ctx.record("error", client_order_id=coid, symbol=o.symbol, side=o.side, rule=o.rule, error=message)
                continue
            ctx.record("recovered", client_order_id=coid, symbol=o.symbol, side=o.side, error=message)
        placed[coid] = (o, order)
        ctx.record("submitted", client_order_id=coid, order_id=order.id, symbol=o.symbol, side=o.side, rule=o.rule,
                   qty=o.qty, notional=o.notional, status=order.status)
    return placed, errors


def _refresh(ctx: _Ctx, order: BrokerOrder, errors: dict[str, None]) -> BrokerOrder:
    if order.status in TERMINAL:
        return order
    try:
        return ctx.broker.get_order(order.id)
    except Exception as exc:  # noqa: BLE001 - keep the last known state
        errors[f"poll {order.symbol}: {type(exc).__name__}: {exc}"] = None
        return order


def _cancel(ctx: _Ctx, order: BrokerOrder, errors: dict[str, None]) -> None:
    try:
        ctx.broker.cancel(order.id)
    except Exception as exc:  # noqa: BLE001 - it may have just filled; the re-poll shows which
        errors[f"cancel {order.symbol}: {type(exc).__name__}: {exc}"] = None


def _wait(ctx: _Ctx, placed: dict[str, tuple[OrderIntent, BrokerOrder]], errors: list[str]) -> dict[str, tuple[OrderIntent, BrokerOrder]]:
    """Poll until every order is final. At the timeout cancel what is left, then keep polling for a short grace
    period so a fill that lands during the cancel is still recorded. Never raises."""
    seen: dict[str, None] = {}
    current = dict(placed)
    deadline = ctx.monotonic() + ctx.timeout_s
    cancel_deadline = None
    while True:
        current = {k: (i, _refresh(ctx, o, seen)) for k, (i, o) in current.items()}
        pending = [o for _, o in current.values() if o.status not in TERMINAL]
        now = ctx.monotonic()
        if not pending or (cancel_deadline is not None and now >= cancel_deadline):
            break
        if cancel_deadline is None and now >= deadline:
            for o in pending:
                _cancel(ctx, o, seen)
            cancel_deadline = now + ctx.cancel_grace_s
            continue
        ctx.sleep(ctx.poll_s)
    for coid, (intent, order) in current.items():
        ctx.record("final", client_order_id=coid, order_id=order.id, symbol=order.symbol, side=order.side, rule=intent.rule,
                   status=order.status, filled_qty=order.filled_qty, filled_avg_price=order.filled_avg_price)
    errors.extend(seen)
    return current


def _record_sells(log: JsonlLog, run_id: str, filled, holdings: Mapping[str, Holding], now: datetime) -> float:
    proceeds, now_et = 0.0, to_et(now)
    for intent, order in filled.values():
        if order.filled_qty <= 0 or order.filled_avg_price is None:
            continue
        proceeds += order.filled_qty * order.filled_avg_price
        h = holdings.get(order.symbol)
        entry = h.entry_price if h else None
        closed = h is not None and order.filled_qty >= h.qty - EPS
        pnl = None if entry is None else round((order.filled_avg_price - entry) * order.filled_qty, 2)
        log.append("positions", {
            "event": "close" if closed else "reduce", "run_id": run_id, "symbol": order.symbol, "qty": order.filled_qty,
            "exit_price": order.filled_avg_price, "exit_time": now.isoformat(), "exit_date": now_et.date().isoformat(),
            "rule": intent.rule, "entry_price": entry, "sector": h.sector if h else intent.sector,
            "entry_date": h.entry_date.isoformat() if h else None, "proposal_id": h.proposal_id if h else "",
            "pnl_usd": pnl, "pnl_pct": None if not entry else round((order.filled_avg_price / entry - 1) * 100, 4),
            "spy_return": None,
        })
    return proceeds


def _record_buys(log: JsonlLog, run_id: str, filled, now: datetime) -> None:
    now_et = to_et(now)
    for intent, order in filled.values():
        if order.filled_qty <= 0 or order.filled_avg_price is None:
            continue
        log.append("positions", {
            "event": "open", "run_id": run_id, "symbol": order.symbol, "sector": intent.sector, "qty": order.filled_qty,
            "entry_price": order.filled_avg_price, "entry_time": now.isoformat(), "entry_date": now_et.date().isoformat(),
            "proposal_id": intent.proposal_id, "score": intent.score, "reason": intent.reason,
            "citations": [{"source": s, "url": u} for s, u in intent.citations],
            "sell_by": intent.sell_by.isoformat() if intent.sell_by else None,
        })


def _affordable(buys: Sequence[OrderIntent], budget: float) -> tuple[list[OrderIntent], list[str]]:
    keep, skipped = [], []
    for b in buys:
        cost = b.notional if b.notional is not None else b.qty * (b.ref_price or 0.0)
        if cost > budget + EPS:
            skipped.append(f"buy {b.symbol}: needs ${cost:,.2f}, ${budget:,.2f} available after sells")
            continue
        budget -= cost
        keep.append(b)
    return keep, skipped


def submit(approved: ApprovedOrders, *, run_id: str, broker: Broker, log: JsonlLog, holdings: Sequence[Holding], now: datetime,
           data_dir, timeout_s: float, poll_s: float = 2.0, sleep: Callable[[float], None] = time.sleep,
           monotonic: Callable[[], float] = time.monotonic, cancel_grace_s: float = 10.0) -> SubmitReport:
    if not is_issued(approved):
        raise NotApproved("orders.submit() accepts only an ApprovedOrders issued by the risk gate")
    consume(approved)  # used up by any attempt, even one refused below
    if approved.run_id != run_id:
        raise NotApproved(f"approval is for {approved.run_id}, not {run_id}")
    ctx = _Ctx(run_id, broker, log, timeout_s, poll_s, sleep, monotonic, cancel_grace_s)

    if any(r.get("run_id") == run_id and r.get("event") == "submitted" for r in log.read("orders")) or broker.orders_for_run(run_id):
        ctx.record("skipped", reason="orders already exist for this run_id")
        return SubmitReport("already_submitted")
    if not approved.sells and not approved.buys and not approved.create_halt:
        return SubmitReport("nothing_to_do")
    if not broker.market_is_open():
        ctx.record("skipped", reason="market closed")
        return SubmitReport("market_closed")

    held = {h.symbol: h for h in holdings}
    errors: list[str] = []
    sells, place_errors = _place(ctx, approved.sells)
    errors += place_errors
    sells = _wait(ctx, sells, errors)
    proceeds = _record_sells(log, run_id, sells, held, now)
    if approved.create_halt:
        sold = {o.symbol: o.filled_qty for _, o in sells.values()}
        unsold = tuple(o.symbol for o in approved.sells if sold.get(o.symbol, 0.0) < o.qty - EPS)
        create_halt(data_dir, f"drawdown halt in {run_id}: sold everything"
                    + (f"; NOT SOLD: {', '.join(unsold)} - sell these by hand" if unsold else ""))
        if unsold:
            ctx.record("alert", reason=f"drawdown halt: sells did not fully fill for {', '.join(unsold)}")
        return SubmitReport("done", tuple(o for _, o in sells.values()), (), tuple(errors), True, unsold)

    buys_to_send, skipped = _affordable(approved.buys, approved.cash_available + proceeds)
    for message in skipped:
        ctx.record("skipped", reason=message)
    buys, place_errors = _place(ctx, buys_to_send)
    errors += place_errors
    buys = _wait(ctx, buys, errors)
    _record_buys(log, run_id, buys, now)
    every = tuple(o for _, o in [*sells.values(), *buys.values()])
    return SubmitReport("done", every, tuple(skipped), tuple(errors))


# ---- positions.jsonl -> current holdings -------------------------------------------------------

def load_holdings(rows: Sequence[dict]) -> tuple[Holding, ...]:
    book: dict[str, Holding] = {}
    for r in rows:
        symbol, event = r.get("symbol"), r.get("event")
        if event == "open":
            prior = book.get(symbol)
            qty = r["qty"] + (prior.qty if prior else 0.0)
            price = r["entry_price"] if not prior else (prior.qty * prior.entry_price + r["qty"] * r["entry_price"]) / qty
            book[symbol] = Holding(symbol=symbol, sector=r.get("sector", ""), qty=qty, entry_price=price,
                                   entry_date=prior.entry_date if prior else date.fromisoformat(r["entry_date"]),
                                   proposal_id=r.get("proposal_id", ""))
        elif event in ("close", "reduce") and symbol in book:
            left = book[symbol].qty - r["qty"]
            if left <= EPS:
                del book[symbol]
            else:
                h = book[symbol]
                book[symbol] = Holding(h.symbol, h.sector, left, h.entry_price, h.entry_date, h.proposal_id)
    return tuple(book.values())


def last_sold(rows: Sequence[dict]) -> dict[str, date]:
    sold: dict[str, date] = {}
    for r in rows:
        if r.get("event") in ("close", "reduce"):
            day = date.fromisoformat(r["exit_date"])
            sold[r["symbol"]] = max(day, sold.get(r["symbol"], day))
    return sold


def reconcile(holdings: Sequence[Holding], broker_positions: Mapping[str, float], tolerance: float = 1e-6) -> tuple[str, ...]:
    """Differences between our holdings and Alpaca's; empty means they match."""
    ours = {h.symbol: h.qty for h in holdings}
    problems = []
    for symbol in sorted(set(ours) | set(broker_positions)):
        mine, theirs = ours.get(symbol, 0.0), broker_positions.get(symbol, 0.0)
        if abs(mine - theirs) > tolerance:
            problems.append(f"{symbol}: ours {mine:g}, Alpaca {theirs:g}")
    return tuple(problems)
