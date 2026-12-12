"""Assemble the gate's input from the account, the logs and the calendar.

Used by dry-run now; the trading jobs use the same path from S5 on.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Sequence

from alpaca.trading.requests import GetCalendarRequest

from .broker import AlpacaBroker
from .config import ActiveConditions, AppConfig, base_conditions
from .exits import plan_exits
from .halt import is_halted
from .logs import JsonlLog, Redactor
from .orders import last_sold, load_holdings, reconcile
from .risk.gate import GateInput, GateResult, evaluate
from .schedule import to_et
from .state import AccountState, BuyCandidate, Quote

CALENDAR_LOOKBACK_DAYS = 14
CALENDAR_LOOKAHEAD_DAYS = 14


@dataclass(frozen=True)
class UniverseRow:
    symbol: str
    sector: str
    cik: int | None
    name: str = ""


def load_universe_rows(path: Path) -> tuple[UniverseRow, ...]:
    """Rows of universe.csv. A missing file means an empty universe: no buys are possible."""
    if not path.exists():
        return ()
    rows = []
    for r in csv.DictReader(path.read_text().splitlines()):
        if not r.get("symbol"):
            continue
        cik = (r.get("cik") or "").strip()
        rows.append(UniverseRow(r["symbol"].strip(), (r.get("gics_sector") or r.get("sector") or "").strip(), int(cik) if cik.isdigit() else None,
                                (r.get("name") or "").strip()))
    return tuple(rows)


def load_universe(path: Path) -> dict[str, str]:
    """symbol -> GICS sector."""
    return {row.symbol: row.sector for row in load_universe_rows(path)}


def peak_equity(equity_rows: Sequence[dict], starting: float, current: float) -> float:
    return max([starting, current, *(float(r["equity"]) for r in equity_rows if "equity" in r)])


def trading_calendar(client, today) -> tuple:
    request = GetCalendarRequest(start=today - timedelta(days=CALENDAR_LOOKBACK_DAYS), end=today + timedelta(days=CALENDAR_LOOKAHEAD_DAYS))
    return tuple(sorted(entry.date for entry in client.get_calendar(request)))


def buys_today(order_rows: Sequence[dict], today_iso: str) -> int:
    """Buy orders already sent today, from orders.jsonl (run_id starts with the ET date)."""
    return sum(1 for r in order_rows if r.get("event") == "submitted" and r.get("side") == "buy"
               and str(r.get("run_id", "")).startswith(today_iso))


def whole_share_symbols(broker, symbols) -> frozenset[str]:
    return frozenset(s for s in symbols if not broker.asset_info(s).fractionable)


def gate_preview(cfg: AppConfig, client, account, data_dir: Path, now: datetime, *, job: str, run_id: str,
                 conditions: ActiveConditions | None, in_window: bool, buys: tuple[BuyCandidate, ...] = ()) -> GateResult:
    """Run exits and the gate against the live account state. Read-only: nothing is submitted."""
    log = JsonlLog(data_dir, Redactor({}))
    broker = AlpacaBroker(client)
    today = to_et(now).date()
    rows = log.read("positions")
    holdings = load_holdings(rows)
    calendar = trading_calendar(client, today)
    quotes: dict[str, Quote] = {}  # live quotes arrive in S5; without them price rules and buys are skipped
    equity = float(account.equity)
    acct = AccountState(equity=equity, cash=float(account.cash), last_equity=float(account.last_equity or equity),
                        peak_equity=peak_equity(log.read("equity"), cfg.pilot.pilot.starting_equity, equity), is_paper=True)
    exit_conditions = conditions or base_conditions(cfg.pilot)
    exits = plan_exits(holdings, quotes, exit_conditions, cfg.pilot, job=job, today=today, trading_days=calendar, equity=equity,
                       whole_share_symbols=whole_share_symbols(broker, [h.symbol for h in holdings]))
    universe = load_universe(cfg.root / cfg.pilot.universe_file)
    inp = GateInput(
        run_id=run_id, job=job, today=today, account=acct, holdings=holdings, quotes=quotes,
        assets={b.symbol: broker.asset_info(b.symbol) for b in buys}, universe=universe, benchmark=cfg.pilot.benchmark,
        conditions=conditions, exits=exits, buys=buys, halted=is_halted(data_dir), market_open=broker.market_is_open(),
        in_window=in_window, run_has_orders=bool(broker.orders_for_run(run_id)),
        reconciled=not reconcile(holdings, broker.positions()), last_sold=last_sold(rows),
        buys_today=buys_today(log.read("orders"), today.isoformat()),
        trading_days=calendar, pilot_end=cfg.pilot.pilot.end,
    )
    return evaluate(inp, cfg.pilot)

