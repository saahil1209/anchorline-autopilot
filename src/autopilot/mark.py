"""The mark run (SPEC §3, §4, §8): closes finished trades in the ledger with SPY over the hold, updates source trust from them,
records closing prices and an equity row with SPY. Places no orders."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .config import AppConfig
from .ledger import Ledger
from .logs import JsonlLog
from .trust import TradeOutcome, update_rows

BENCHMARK_FALLBACK = "SPY"


@dataclass(frozen=True)
class MarkReport:
    trades_closed: int = 0
    trust_updates: int = 0
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


def _spy_by_run(led: Ledger) -> dict[str, float]:
    return {p.run_id: p.spy for p in led.equity() if p.spy}      # a later row of the same run wins


def _trade_id(close: dict) -> str:
    base = close.get("proposal_id") or f"{close['symbol']}-{close.get('entry_date', '')}"
    return f"{base}:{close['run_id']}"


def _open_row_for(led: Ledger, close: dict) -> dict:
    opens = [r for r in led.rows["positions"] if r["event"] == "open" and r["symbol"] == close["symbol"] and r["ts"] <= close["ts"]]
    match = [r for r in opens if r.get("proposal_id") and r.get("proposal_id") == close.get("proposal_id")]
    return (match or opens or [{}])[-1]


def close_trades(led: Ledger, log: JsonlLog, *, run_id: str, warnings: list[str]) -> tuple[int, int]:
    known = {r["trade_id"] for r in led.rows["trades"]}
    spy = _spy_by_run(led)
    closed = trust_rows = 0
    for close in (r for r in led.rows["positions"] if r["event"] == "close"):
        trade_id = _trade_id(close)
        if trade_id in known:
            continue
        opened = _open_row_for(led, close)
        s0, s1 = spy.get(opened.get("run_id", "")), spy.get(close["run_id"])
        spy_pct = round((s1 / s0 - 1) * 100, 4) if s0 and s1 else None
        if spy_pct is None:
            warnings.append(f"{close['symbol']}: no SPY price for the entry or exit run, so the trade cannot count for source trust")
        win = None if spy_pct is None else close["pnl_pct"] > spy_pct
        cites = [{**c, "headline": led.headlines.get(c.get("url", ""), "")} for c in opened.get("citations", ())]
        log.append("trades", {
            "trade_id": trade_id, "symbol": close["symbol"], "sector": close.get("sector", ""), "qty": close["qty"],
            "entry_price": close["entry_price"], "exit_price": close["exit_price"], "entry_time": opened.get("entry_time", close.get("entry_date")),
            "exit_time": close["exit_time"], "entry_date": close["entry_date"], "exit_date": close["exit_date"], "rule": close.get("rule", ""),
            "pnl_usd": close["pnl_usd"], "pnl_pct": close["pnl_pct"], "spy_pct": spy_pct, "win": win, "reason": opened.get("reason", ""),
            "score": opened.get("score"), "citations": cites, "mark_run_id": run_id})
        closed += 1
        if spy_pct is not None:
            outcome = TradeOutcome(trade_id, close["symbol"], close["pnl_pct"], spy_pct, tuple(c["source"] for c in cites))
            for row in update_rows(outcome, run_id=run_id):
                log.append("trust", row)
                trust_rows += 1
    return closed, trust_rows


def _quote_price(q: Any) -> float | None:
    return None if q is None else (q.latest if q.latest else q.prior_close)


def run_mark(cfg: AppConfig, *, run_id: str, now: datetime, log: JsonlLog, svc) -> MarkReport:
    errors, warnings = [], []
    led = Ledger(log.directory)
    closed, trust_rows = close_trades(led, log, run_id=run_id, warnings=warnings)

    held = [p.symbol for p in led.open_positions()]
    benchmark = cfg.pilot.benchmark or BENCHMARK_FALLBACK
    prices: dict[str, float] = {}
    try:
        for symbol, quote in svc.quotes([*held, benchmark]).items():
            price = _quote_price(quote)
            if price:
                prices[symbol] = price
    except Exception as exc:  # noqa: BLE001 - reported at the top of the next report; the ledger above still stands
        errors.append(f"closing prices: {type(exc).__name__}: {exc}")
    for symbol, price in prices.items():
        log.append("marks", {"run_id": run_id, "date": now.date().isoformat(), "symbol": symbol, "close": price})
    missing = [s for s in held if s not in prices]
    if missing and not errors:
        warnings.append(f"no closing price for {', '.join(missing)}")
    try:
        a = svc.account()
        log.append("equity", {"run_id": run_id, "time": now.isoformat(), "equity": float(a.equity), "cash": float(a.cash),
                              "last_equity": float(a.last_equity or a.equity), "spy_price": prices.get(benchmark)})
    except Exception as exc:  # noqa: BLE001
        errors.append(f"equity mark: {type(exc).__name__}: {exc}")
    return MarkReport(closed, trust_rows, tuple(errors), tuple(warnings))
