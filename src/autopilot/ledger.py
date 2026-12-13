"""Read-only views over data/*.jsonl, shared by the report and the dashboard (hard rule 9: built from logs, never memory)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Mapping, Sequence

from .logs import JsonlLog, Redactor

STREAMS = ("news", "positions", "trades", "equity", "marks", "trust", "proposals", "costs", "runs", "inbox", "conditions", "orders")


def parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value)


@dataclass(frozen=True)
class Cite:
    source: str
    url: str
    headline: str


@dataclass(frozen=True)
class OpenPosition:
    symbol: str
    sector: str
    qty: float
    entry_price: float
    entry_time: datetime
    entry_date: date
    reason: str
    score: float | None
    cites: tuple[Cite, ...]
    sell_by: date | None
    last_price: float | None

    @property
    def pnl_pct(self) -> float | None:
        return None if self.last_price is None else round((self.last_price / self.entry_price - 1) * 100, 4)

    @property
    def pnl_usd(self) -> float | None:
        return None if self.last_price is None else round((self.last_price - self.entry_price) * self.qty, 2)


@dataclass(frozen=True)
class Trade:
    trade_id: str
    symbol: str
    sector: str
    qty: float
    entry_price: float
    exit_price: float
    entry_time: datetime
    exit_time: datetime
    entry_date: date
    exit_date: date
    rule: str
    pnl_usd: float
    pnl_pct: float
    spy_pct: float | None
    win: bool | None
    reason: str
    score: float | None
    cites: tuple[Cite, ...]


@dataclass(frozen=True)
class EquityPoint:
    time: datetime
    run_id: str
    equity: float
    cash: float
    spy: float | None


def _cites(rows: Sequence[Mapping], headlines: Mapping[str, str]) -> tuple[Cite, ...]:
    return tuple(Cite(c.get("source", ""), c.get("url", ""), c.get("headline") or headlines.get(c.get("url", ""), "")) for c in rows or ())


class Ledger:
    """Every stream read once, with the joins the report and dashboard need."""

    def __init__(self, data_dir: Path):
        log = JsonlLog(data_dir, Redactor({}))
        self.data_dir = data_dir
        self.rows: dict[str, list[dict]] = {s: log.read(s) for s in STREAMS}
        self.headlines = {r["url"]: r["headline"] for r in self.rows["news"] if r.get("url")}

    def open_positions(self) -> list[OpenPosition]:
        last_price = {}
        for m in sorted(self.rows["marks"], key=lambda r: r["ts"]):
            if m.get("symbol") != "SPY":
                last_price[m["symbol"]] = m["close"]
        held: dict[str, dict] = {}
        for r in self.rows["positions"]:
            sym = r["symbol"]
            if r["event"] == "open":
                held[sym] = dict(r)
            elif r["event"] == "close":
                held.pop(sym, None)
            elif r["event"] == "reduce" and sym in held:
                held[sym]["qty"] = held[sym]["qty"] - r["qty"]
        return [OpenPosition(
            r["symbol"], r.get("sector", ""), r["qty"], r["entry_price"], parse_ts(r["entry_time"]), date.fromisoformat(r["entry_date"]),
            r.get("reason", ""), r.get("score"), _cites(r.get("citations", ()), self.headlines),
            date.fromisoformat(r["sell_by"]) if r.get("sell_by") else None, last_price.get(r["symbol"])) for r in held.values()]

    def trades(self) -> list[Trade]:
        return [Trade(
            r["trade_id"], r["symbol"], r.get("sector", ""), r["qty"], r["entry_price"], r["exit_price"], parse_ts(r["entry_time"]),
            parse_ts(r["exit_time"]), date.fromisoformat(r["entry_date"]), date.fromisoformat(r["exit_date"]), r.get("rule", ""),
            r["pnl_usd"], r["pnl_pct"], r.get("spy_pct"), r.get("win"), r.get("reason", ""), r.get("score"),
            _cites(r.get("citations", ()), self.headlines)) for r in self.rows["trades"]]

    def equity(self) -> list[EquityPoint]:
        return [EquityPoint(parse_ts(r["time"]), r["run_id"], r["equity"], r["cash"], r.get("spy_price")) for r in self.rows["equity"]]

    def in_window(self, stream: str, since: datetime | None, until: datetime) -> list[dict]:
        return [r for r in self.rows[stream] if (since is None or parse_ts(r["ts"]) > since) and parse_ts(r["ts"]) <= until]
