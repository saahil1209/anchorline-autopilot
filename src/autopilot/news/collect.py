"""Fetch every source (one failing source never stops the rest) and format the dry-run report."""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Mapping, Sequence

import httpx

from ..config import AppConfig
from . import alpaca_news, fed, prnewswire
from .item import NewsItem
from .sec import fetch_sec
from .store import BuildResult, build_events, check_urls

MAX_LINES_PER_SOURCE = 12
SOURCE_ORDER = ("sec_filings", "prnewswire", "alpaca_news", "macro")


@dataclass(frozen=True)
class SourceError:
    source: str
    message: str


@dataclass(frozen=True)
class CollectResult:
    items: tuple[NewsItem, ...]
    errors: tuple[SourceError, ...]


def collect(cfg: AppConfig, http: httpx.Client, alpaca_client, universe_rows, now: datetime, *,
            sleep: Callable[[float], None] = time.sleep, monotonic: Callable[[], float] = time.monotonic) -> CollectResult:
    since = now - timedelta(hours=cfg.pilot.news.max_age_hours)
    cik_map = {row.cik: row.symbol for row in universe_rows if row.cik}
    symbols = [row.symbol for row in universe_rows]
    items: list[NewsItem] = []
    errors: list[SourceError] = []

    def run(source: str, fetch: Callable[[], Sequence[NewsItem]]) -> None:
        try:
            items.extend(fetch())
        except Exception as exc:  # noqa: BLE001 - a failing source is reported, the others carry on
            errors.append(SourceError(source, f"{type(exc).__name__}: {exc}"))

    def sec() -> Sequence[NewsItem]:
        found, problems = fetch_sec(http, cik_map, since=since, fetched_at=now, sleep=sleep, monotonic=monotonic)
        errors.extend(SourceError("sec_filings", p) for p in problems[:3])
        return found

    run("sec_filings", sec)
    run("prnewswire", lambda: prnewswire.fetch(http, fetched_at=now))
    run("alpaca_news", lambda: alpaca_news.fetch(alpaca_client, symbols, start=since, end=now, fetched_at=now))
    run("macro", lambda: fed.fetch(http, fetched_at=now))
    return CollectResult(tuple(items), tuple(errors))


def format_report(built: BuildResult, errors: Sequence[SourceError], trust: Mapping[str, float], *, hours: int) -> list[str]:
    lines = [f"news in the last {hours} hours:"]
    by_source: dict[str, list[tuple[str, NewsItem]]] = {}
    for event in built.events:
        for item in event.items:
            by_source.setdefault(item.source, []).append((",".join(item.symbols), item))
    for item in built.context:
        by_source.setdefault(item.source, []).append(("-", item))
    for source in [*SOURCE_ORDER, *sorted(set(by_source) - set(SOURCE_ORDER))]:
        rows = by_source.get(source, [])
        lines.append(f"  {source}: {len(rows)} items")
        for symbols, item in rows[:MAX_LINES_PER_SOURCE]:
            check = {True: "link ok", False: "LINK FAILED", None: "link unchecked"}[item.url_ok]
            lines.append(f"    {symbols:<10} {item.headline[:80]}  [{check}]")
        if len(rows) > MAX_LINES_PER_SOURCE:
            lines.append(f"    ... {len(rows) - MAX_LINES_PER_SOURCE} more")
    multi = sum(1 for e in built.events if len(e.sources) > 1)
    lines.append(f"  events: {len(built.events)} ({multi} reported by more than one source)")
    lines.append(f"  dropped: outside universe {built.dropped_outside_universe}, no symbol {built.dropped_no_symbol}, "
                 f"too old {built.too_old}, already seen {built.already_seen}")
    for error in errors:
        lines.append(f"  SOURCE ERROR {error.source}: {error.message}")
    lines.append("source trust (prior plus closed trades):")
    lines.extend(f"  {name:<12} {score:.2f}" for name, score in sorted(trust.items()))
    return lines


DRAFT_UNIVERSE = "config/universe.draft-wikipedia.csv"
DRY_RUN_HOURS = 24


def news_dry_run(cfg: AppConfig, env: Mapping[str, str], now: datetime, data_dir: Path) -> list[str]:
    """Read-only: fetch every source, build events, check links, print them with the trust table. Logs nothing."""
    from alpaca.data.historical.news import NewsClient
    from ..logs import JsonlLog, Redactor
    from ..trading import load_universe_rows
    from ..trust import counts_from_rows, trust_table
    from .store import check_event_urls

    user_agent = env.get("SEC_USER_AGENT", "")
    if "@" not in user_agent:
        return ["news: SEC_USER_AGENT is not set (a name and an email); news skipped"]
    path, label = cfg.root / cfg.pilot.universe_file, ""
    if not path.exists():
        path, label = cfg.root / DRAFT_UNIVERSE, "DRAFT universe (not approved; read-only preview)"
    rows = load_universe_rows(path)
    if not rows:
        return ["news: no universe file; news skipped"]
    news_cfg = cfg.pilot.news.model_copy(update={"max_age_hours": DRY_RUN_HOURS})
    cfg24 = cfg.model_copy(update={"pilot": cfg.pilot.model_copy(update={"news": news_cfg})})
    with httpx.Client(headers={"User-Agent": user_agent}, timeout=20, follow_redirects=True) as http:
        client = NewsClient(env["ALPACA_API_KEY"], env["ALPACA_SECRET_KEY"])
        result = collect(cfg24, http, client, rows, now)
        built = build_events(result.items, {r.symbol: r.sector for r in rows}, now, news_cfg)
        built = check_event_urls(built, http)
    counts = counts_from_rows(JsonlLog(data_dir, Redactor({})).read("trust"))
    table = trust_table(cfg.sources, counts, cfg.pilot.trust.prior_strength)
    lines = format_report(built, result.errors, table, hours=DRY_RUN_HOURS)
    return ([f"universe: {label} ({len(rows)} symbols)"] if label else []) + lines
