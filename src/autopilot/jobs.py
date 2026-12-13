"""SPEC §5 to §8: the open, midday and close runs, from news to filled orders.

Order of work: holdings and quotes, then news and proposals, then exits, then the gate, then orders.
Any error before the gate removes every buy (fail closed); the exits the rules require still go to the gate.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .config import ActiveConditions, AppConfig, base_conditions
from .exits import plan_exits
from .halt import is_halted
from .logs import JsonlLog
from .news.collect import CollectResult
from .news.sweep import stored_unproposed
from .news.store import BuildResult, build_events, write_items
from .orders import last_sold, load_holdings, reconcile, submit
from .propose import SymbolInput, load_prompt, run_proposals
from .risk.gate import GateInput, GateResult, evaluate
from .schedule import to_et
from .state import AccountState, BuyCandidate, Holding, Quote
from .trading import UniverseRow, buys_today, load_universe_rows, peak_equity, whole_share_symbols
from .trust import counts_from_rows, trust_table


@dataclass(frozen=True)
class Services:
    """Everything a run talks to. Tests pass fakes; build_services() makes the real ones."""
    broker: Any                                            # orders.Broker plus positions() and asset_info()
    calendar: Callable[[date], tuple[date, ...]]
    account: Callable[[], Any]
    quotes: Callable[[Sequence[str]], Mapping[str, Quote]]
    five_day: Callable[[Sequence[str], Mapping[str, Quote], date], Mapping[str, float]]
    news: Callable[[datetime], CollectResult]
    check_links: Callable[[BuildResult], BuildResult]
    llm: Any
    sleep: Callable[[float], None] = time.sleep
    monotonic: Callable[[], float] = time.monotonic


@dataclass(frozen=True)
class Proposed:
    buys: tuple[BuyCandidate, ...] = ()
    bad_news: frozenset[str] = frozenset()
    quotes: Mapping[str, Quote] | None = None
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class JobReport:
    status: str                               # done | error
    mode: str = ""                            # the gate's mode
    orders: tuple = ()
    errors: tuple[str, ...] = ()              # fail-closed causes; they go to the top of the report
    warnings: tuple[str, ...] = ()
    gate_lines: tuple[str, ...] = ()


def _err(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"[:300]


def _seen_ids(log: JsonlLog) -> frozenset[str]:
    """News already put to the model. Items from a failed proposal run stay unseen, so the next run retries them."""
    return frozenset(r["id"] for r in log.read("news") if r.get("proposed", True))


def _symbol_inputs(built: BuildResult, rows: Mapping[str, UniverseRow], held: set[str], quotes: Mapping[str, Quote],
                   five: Mapping[str, float]) -> list[SymbolInput]:
    items: dict[str, dict[str, Any]] = {}
    for event in built.events:
        for item in event.items:
            for symbol in item.symbols:
                items.setdefault(symbol, {})[item.id] = item
    inputs = []
    for symbol in sorted(items):
        q, row = quotes.get(symbol), rows[symbol]
        latest, prior = (q.latest, q.prior_close) if q else (None, None)
        day = (latest / prior - 1) * 100 if latest and prior else None
        inputs.append(SymbolInput(symbol, row.name or symbol, row.sector, symbol in held, tuple(items[symbol].values()), prior, latest, day, five.get(symbol)))
    return inputs


def gather_proposals(cfg: AppConfig, *, run_id: str, now: datetime, holdings: Sequence[Holding], equity: float,
                     conditions: ActiveConditions, log: JsonlLog, svc: Services, universe: Sequence[UniverseRow]) -> Proposed:
    try:
        collected = svc.news(now)
    except Exception as exc:  # noqa: BLE001 - fail closed: no buys this run
        return Proposed(errors=(f"news: {_err(exc)}",))
    warnings = tuple(f"news source {e.source}: {e.message}" for e in collected.errors)
    rows = {r.symbol: r for r in universe}
    live_ids = {i.id for i in collected.items}
    stored = [i for i in stored_unproposed(log, now, max_age_hours=cfg.pilot.news.max_age_hours) if i.id not in live_ids]   # D27 sweep, retries
    built = svc.check_links(build_events((*collected.items, *stored), {s: r.sector for s, r in rows.items()}, now, cfg.pilot.news, seen_ids=_seen_ids(log)))
    event_items = list({i.id: i for e in built.events for i in e.items}.values())
    if not event_items:
        write_items(log, built.context, run_id=run_id)
        return Proposed(warnings=warnings)
    symbols = sorted({s for i in event_items for s in i.symbols})
    try:
        quotes = dict(svc.quotes(symbols))
    except Exception as exc:  # noqa: BLE001
        _log_news(log, event_items, built, run_id, proposed=False)
        return Proposed(errors=(f"quotes for news symbols: {_err(exc)}",), warnings=warnings)
    try:
        five = dict(svc.five_day(symbols, quotes, to_et(now).date()))
    except Exception as exc:  # noqa: BLE001 - context only; the run carries on without it
        five, warnings = {}, warnings + (f"5-day changes: {_err(exc)}",)
    trust = trust_table(cfg.sources, counts_from_rows(log.read("trust")), cfg.pilot.trust.prior_strength)
    try:
        result = run_proposals(cfg.pilot, cfg.sources, svc.llm, _symbol_inputs(built, rows, {h.symbol for h in holdings}, quotes, five),
                               conditions, trust, holdings=holdings, equity=equity, run_id=run_id,
                               system_prompt=load_prompt(cfg.root, "propose"), log=log, now=now)
    except Exception as exc:  # noqa: BLE001 - anything unexpected in proposing means no buys, never a crash
        _log_news(log, event_items, built, run_id, proposed=False)
        return Proposed(quotes=quotes, errors=(f"proposals: {_err(exc)}",), warnings=warnings)
    _log_news(log, event_items, built, run_id, proposed=result.status != "failed")
    errors = (f"proposals: {result.error}",) if result.status == "failed" else ()
    return Proposed(result.buys, result.bad_news, quotes, errors, warnings)


def _log_news(log: JsonlLog, event_items, built: BuildResult, run_id: str, *, proposed: bool) -> None:
    for i in event_items:
        log.append("news", {"run_id": run_id, "id": i.id, "source": i.source, "published_at": i.published_at.isoformat(),
                            "fetched_at": i.fetched_at.isoformat(), "symbols": list(i.symbols), "headline": i.headline,
                            "summary": i.summary, "url": i.url, "url_ok": i.url_ok, "proposed": proposed})
    write_items(log, built.context, run_id=run_id)


def _gate_row(result: GateResult, run_id: str, job: str) -> dict:
    def order(o):
        return {"symbol": o.symbol, "side": o.side, "rule": o.rule, "qty": o.qty, "notional": o.notional, "score": o.score,
                "proposal_id": o.proposal_id}
    return {"run_id": run_id, "job": job, "mode": result.mode, "notes": list(result.notes),
            "approved": [order(o) for o in result.approved.sells + result.approved.buys],
            "rejected": [{"symbol": r.symbol, "side": r.side, "check": r.check, "reason": r.reason} for r in result.rejected]}


def _account_state(cfg: AppConfig, account, log: JsonlLog) -> AccountState:
    equity = float(account.equity)
    return AccountState(equity=equity, cash=float(account.cash), last_equity=float(account.last_equity or equity),
                        peak_equity=peak_equity(log.read("equity"), cfg.pilot.pilot.starting_equity, equity), is_paper=True)


def _benchmark_price(svc: Services, symbol: str) -> float | None:
    """SPY's latest price for the equity row (the report's vs-SPY numbers). Never blocks a run."""
    try:
        quote = svc.quotes([symbol]).get(symbol)
    except Exception:  # noqa: BLE001
        return None
    return None if quote is None else (quote.latest or quote.prior_close)


def _log_equity(log: JsonlLog, svc: Services, run_id: str, now: datetime, cfg_benchmark: str = "SPY") -> str | None:
    try:
        a = svc.account()
    except Exception as exc:  # noqa: BLE001
        return f"equity mark: {_err(exc)}"
    log.append("equity", {"run_id": run_id, "time": now.isoformat(), "equity": float(a.equity), "cash": float(a.cash),
                          "last_equity": float(a.last_equity or a.equity), "spy_price": _benchmark_price(svc, cfg_benchmark)})
    return None


def run_trading_job(cfg: AppConfig, *, job: str, run_id: str, now: datetime, account, conditions: ActiveConditions | None,
                    data_dir: Path, log: JsonlLog, svc: Services, in_window: bool) -> JobReport:
    today = to_et(now).date()
    rows = log.read("positions")
    holdings = load_holdings(rows)
    try:
        calendar = tuple(svc.calendar(today))
    except Exception as exc:  # noqa: BLE001 - without the calendar no exit date can be computed: place nothing
        return JobReport("error", errors=(f"calendar: {_err(exc)}",))
    errors: list[str] = []
    try:
        quotes = dict(svc.quotes([h.symbol for h in holdings])) if holdings else {}
    except Exception as exc:  # noqa: BLE001
        quotes, errors = {}, [f"quotes for holdings: {_err(exc)}"]
    acct = _account_state(cfg, account, log)
    universe = load_universe_rows(cfg.root / cfg.pilot.universe_file)
    last_close = job == "close" and today >= cfg.pilot.pilot.end
    proposed = Proposed()
    if conditions is not None and not last_close and not errors:
        proposed = gather_proposals(cfg, run_id=run_id, now=now, holdings=holdings, equity=acct.equity, conditions=conditions,
                                    log=log, svc=svc, universe=universe)
        errors += proposed.errors
        quotes.update(proposed.quotes or {})
    buys = () if errors else proposed.buys                                # fail closed: any error, no buys
    return gate_and_submit(cfg, job=job, run_id=run_id, now=now, today=today, rows=rows, holdings=holdings, quotes=quotes,
                            calendar=calendar, acct=acct, conditions=conditions, bad_news=proposed.bad_news, buys=buys,
                            universe=universe, data_dir=data_dir, log=log, svc=svc, in_window=in_window,
                            errors=errors, warnings=list(proposed.warnings))


def gate_and_submit(cfg: AppConfig, *, job, run_id, now, today, rows, holdings, quotes, calendar, acct, conditions, bad_news, buys,
                     universe, data_dir, log, svc, in_window, errors, warnings) -> JobReport:
    broker = svc.broker
    exits = plan_exits(holdings, quotes, conditions or base_conditions(cfg.pilot), cfg.pilot, job=job, today=today,
                       trading_days=calendar, equity=acct.equity, bad_news=bad_news,
                       whole_share_symbols=whole_share_symbols(broker, [h.symbol for h in holdings]))
    try:
        reconciled = not reconcile(holdings, broker.positions())
    except Exception as exc:  # noqa: BLE001 - unknown positions count as a mismatch: exits only
        reconciled, errors = False, errors + [f"positions: {_err(exc)}"]
    inp = GateInput(
        run_id=run_id, job=job, today=today, account=acct, holdings=holdings, quotes=quotes,
        assets={b.symbol: broker.asset_info(b.symbol) for b in buys}, universe={r.symbol: r.sector for r in universe},
        benchmark=cfg.pilot.benchmark, conditions=conditions, exits=exits, buys=buys, halted=is_halted(data_dir),
        market_open=broker.market_is_open(), in_window=in_window, run_has_orders=bool(broker.orders_for_run(run_id)),
        reconciled=reconciled, last_sold=last_sold(rows), buys_today=buys_today(log.read("orders"), today.isoformat()),
        trading_days=calendar, pilot_end=cfg.pilot.pilot.end,
    )
    result = evaluate(inp, cfg.pilot)
    log.append("gate", _gate_row(result, run_id, job))
    sent = submit(result.approved, run_id=run_id, broker=broker, log=log, holdings=holdings, now=now, data_dir=data_dir,
                  timeout_s=cfg.pilot.orders.fill_timeout_seconds, sleep=svc.sleep, monotonic=svc.monotonic)
    errors += list(sent.errors)
    problem = _log_equity(log, svc, run_id, now, cfg.pilot.benchmark)
    if problem:
        warnings.append(problem)
    return JobReport("done", result.mode, sent.orders, tuple(errors), tuple(warnings), tuple(result.lines()))


def build_services(cfg: AppConfig, env: Mapping[str, str], client) -> Services:
    """The real services: Alpaca trading and data, the news sources, and Gemini."""
    import httpx
    from alpaca.data.historical.news import NewsClient

    from .broker import AlpacaBroker
    from .clients import make_llm_client
    from .market_data import fetch_five_day, fetch_quotes, make_data_client
    from .news.collect import collect
    from .news.store import check_event_urls
    from .trading import trading_calendar

    data = make_data_client(env)
    universe = load_universe_rows(cfg.root / cfg.pilot.universe_file)
    agent = env.get("SEC_USER_AGENT", "")
    http = httpx.Client(headers={"User-Agent": agent}, timeout=20, follow_redirects=True)
    news_client = NewsClient(env["ALPACA_API_KEY"], env["ALPACA_SECRET_KEY"])

    def news(now: datetime) -> CollectResult:
        if "@" not in agent:
            raise RuntimeError("SEC_USER_AGENT is not set (a name and an email)")
        return collect(cfg, http, news_client, universe, now)

    return Services(broker=AlpacaBroker(client), calendar=lambda today: trading_calendar(client, today), account=client.get_account,
                    quotes=lambda symbols: fetch_quotes(data, symbols), five_day=lambda s, q, today: fetch_five_day(data, s, q, today),
                    news=news, check_links=lambda built: check_event_urls(built, http), llm=make_llm_client(env))
