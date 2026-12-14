"""Prices from Alpaca's market-data API on the free IEX feed (SPEC §4 of DESIGN). Read-only."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Mapping, Sequence

from alpaca.data.enums import DataFeed
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest, StockSnapshotRequest
from alpaca.data.timeframe import TimeFrame

from .clients import harden_session
from .config import ConfigError
from .schedule import ET
from .state import Quote

BATCH = 200
FIVE_DAY_BARS = 6
HISTORY_DAYS = 14


def make_data_client(env: Mapping[str, str]) -> StockHistoricalDataClient:
    for name in ("ALPACA_API_KEY", "ALPACA_SECRET_KEY"):
        if not env.get(name):
            raise ConfigError(f"{name} is not set (put it in .env or the environment)")
    client = StockHistoricalDataClient(env["ALPACA_API_KEY"], env["ALPACA_SECRET_KEY"])
    harden_session(client._session)
    return client


def parse_snapshots(snapshots: Mapping) -> dict[str, Quote]:
    quotes = {}
    for symbol, s in snapshots.items():
        latest = getattr(getattr(s, "latest_trade", None), "price", None)
        prior = getattr(getattr(s, "previous_daily_bar", None), "close", None)
        quotes[symbol] = Quote(latest=float(latest) if latest else None, prior_close=float(prior) if prior else None)
    return quotes


def five_day_changes(bars: Mapping[str, Sequence], latest: Mapping[str, float]) -> dict[str, float]:
    changes = {}
    for symbol, series in bars.items():
        if len(series) >= FIVE_DAY_BARS and latest.get(symbol):
            changes[symbol] = (latest[symbol] / float(series[-FIVE_DAY_BARS].close) - 1) * 100
    return changes


def stats_for(symbol: str, quotes: Mapping[str, Quote], five_day: Mapping[str, float]) -> dict:
    q = quotes.get(symbol)
    latest, prior = (q.latest, q.prior_close) if q else (None, None)
    day = (latest / prior - 1) * 100 if latest and prior else None
    return {"prior_close": prior, "latest": latest, "day_change_pct": day, "five_day_change_pct": five_day.get(symbol)}


def fetch_quotes(client: StockHistoricalDataClient, symbols: Sequence[str]) -> dict[str, Quote]:
    quotes: dict[str, Quote] = {}
    ordered = sorted(set(symbols))
    for i in range(0, len(ordered), BATCH):
        quotes.update(parse_snapshots(client.get_stock_snapshot(StockSnapshotRequest(symbol_or_symbols=ordered[i:i + BATCH], feed=DataFeed.IEX))))
    return quotes


def fetch_five_day(client: StockHistoricalDataClient, symbols: Sequence[str], quotes: Mapping[str, Quote], today: date) -> dict[str, float]:
    if not symbols:
        return {}
    start = datetime.combine(today - timedelta(days=HISTORY_DAYS), time.min, tzinfo=ET)
    bars = client.get_stock_bars(StockBarsRequest(symbol_or_symbols=sorted(set(symbols)), timeframe=TimeFrame.Day, start=start, feed=DataFeed.IEX))
    return five_day_changes(bars.data, {s: q.latest for s, q in quotes.items() if q.latest})
