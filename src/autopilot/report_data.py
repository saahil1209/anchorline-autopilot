"""Everything the evening report says, computed from the logs (SPEC §10). Claude writes no number: it only sees these."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Mapping

from .config import AppConfig, load_active_conditions
from .halt import halt_reason
from .ledger import Ledger, OpenPosition, parse_ts
from .schedule import ET, IST, to_et
from .trust import counts_from_rows, trust_table

CHECKED_JOBS = ("open", "midday", "close", "mark")
QUIET_TOP = 3


@dataclass(frozen=True)
class Numbers:
    equity: float
    change_since_report: float
    total_return_pct: float
    spy_return_pct: float | None
    vs_spy_pts: float | None
    completed_trades: int
    target_trades: int
    cash_pct: float


@dataclass(frozen=True)
class TradeLine:
    side: str
    symbol: str
    qty: float
    price: float
    amount: float
    time_ist: str
    reason: str
    rule: str
    headline: str
    url: str
    source: str


@dataclass(frozen=True)
class ClosedLine:
    symbol: str
    pnl_usd: float
    pnl_pct: float
    spy_pct: float | None
    rule: str
    entry_date: date
    exit_date: date
    headline: str
    url: str


@dataclass(frozen=True)
class OpenLine:
    symbol: str
    days_held: int
    pnl_usd: float | None
    pnl_pct: float | None
    sell_by: date | None
    headline: str
    url: str
    source: str


@dataclass(frozen=True)
class Candidate:
    symbol: str
    action: str
    score: float | None
    why: str


@dataclass(frozen=True)
class Quiet:
    items_reviewed: int
    symbols_considered: int
    top: tuple[Candidate, ...]


@dataclass(frozen=True)
class SourceTrust:
    source: str
    trust: float
    change: float
    wins: int
    losses: int


@dataclass(frozen=True)
class ConditionsView:
    in_force: dict
    restrictions: tuple[str, ...]
    changes: tuple[str, ...]
    ignored: dict


@dataclass(frozen=True)
class RunLine:
    job: str
    status: str
    time_ist: str
    errors: tuple[str, ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class Health:
    runs: tuple[RunLine, ...]
    errors: tuple[str, ...]
    warnings: tuple[str, ...]
    missed: tuple[str, ...]
    cost_yesterday: float
    cost_total: float


@dataclass(frozen=True)
class ReportData:
    as_of: datetime
    since: datetime
    final: bool
    numbers: Numbers
    trades_since: tuple[TradeLine, ...]
    closed: tuple[ClosedLine, ...]
    open_positions: tuple[OpenLine, ...]
    quiet: Quiet | None
    sources: tuple[SourceTrust, ...]
    conditions: ConditionsView
    due_next: tuple[OpenLine, ...]
    health: Health
    alerts: tuple[str, ...]
    halted: str | None
    pilot_start: date
    pilot_end: date

    @property
    def bought(self) -> int:
        return sum(t.side == "buy" for t in self.trades_since)

    @property
    def sold(self) -> int:
        return sum(t.side == "sell" for t in self.trades_since)

    def known_numbers(self) -> set[float]:
        """Every value the report shows, in each form it is shown, so numberGuard can check a summary against them."""
        n, out = self.numbers, set()

        def add(*values):
            for v in values:
                if v is not None:
                    out.update({abs(float(v))})

        add(n.equity, n.change_since_report, n.total_return_pct, n.spy_return_pct, n.vs_spy_pts, n.completed_trades, n.target_trades, n.cash_pct,
            self.bought, self.sold, len(self.open_positions), len(self.closed), len(self.trades_since), len(self.due_next))
        for t in self.trades_since:
            add(t.qty, t.price, t.amount)
        for c in self.closed:
            add(c.pnl_usd, c.pnl_pct, c.spy_pct, None if c.spy_pct is None else c.pnl_pct - c.spy_pct, c.entry_date.day, c.exit_date.day)
        for p in (*self.open_positions, *self.due_next):
            add(p.days_held, p.pnl_usd, p.pnl_pct, p.sell_by.day if p.sell_by else None)
        for s in self.sources:
            add(s.trust, s.trust * 100, s.change, s.change * 100, s.wins, s.losses)
        if self.quiet:
            add(self.quiet.items_reviewed, self.quiet.symbols_considered, *[c.score for c in self.quiet.top])
        add(self.health.cost_yesterday, self.health.cost_total, len(self.health.missed), len(self.health.errors),
            self.as_of.day, self.as_of.year, to_et(self.as_of).day, self.pilot_start.day, self.pilot_end.day, *self.conditions.ignored.values())
        return out


def _ist(moment: datetime) -> str:
    return moment.astimezone(IST).strftime("%a %d %b %H:%M IST")


def _weekdays_between(start: date, end: date) -> int:
    days, cursor = 0, start
    while cursor < end:
        cursor += timedelta(days=1)
        days += cursor.weekday() < 5
    return days


def _first_equity(rows, default: float) -> float:
    return rows[0]["equity"] if rows else default


def _since(led: Ledger, cfg: AppConfig, as_of: datetime) -> datetime:
    reports = [parse_ts(r["ts"]) for r in led.rows["runs"] if r.get("job") == "report" and r.get("status") == "done" and parse_ts(r["ts"]) < as_of]
    if reports:
        return max(reports)
    return datetime.combine(cfg.pilot.pilot.start, time.min, tzinfo=ET).astimezone(timezone.utc)


def _numbers(led: Ledger, cfg: AppConfig, since: datetime) -> Numbers:
    start = cfg.pilot.pilot.starting_equity
    pts = led.equity()
    latest = pts[-1] if pts else None
    equity = latest.equity if latest else start
    before = [p for p in pts if p.time <= since]
    spy = [p.spy for p in pts if p.spy]
    spy_ret = (spy[-1] / spy[0] - 1) * 100 if len(spy) >= 2 else None
    total = (equity / start - 1) * 100
    return Numbers(equity, equity - (before[-1].equity if before else start), total, spy_ret, None if spy_ret is None else total - spy_ret,
                   len(led.trades()), cfg.pilot.pilot.target_completed_trades, (latest.cash / equity * 100) if latest and equity else 100.0)


def _trade_lines(led: Ledger, since: datetime, as_of: datetime) -> tuple[TradeLine, ...]:
    lines = []
    for r in led.in_window("positions", since, as_of):
        if r["event"] == "open":
            cite = (r.get("citations") or [{}])[0]
            lines.append(TradeLine("buy", r["symbol"], r["qty"], r["entry_price"], r["qty"] * r["entry_price"], _ist(parse_ts(r["entry_time"])),
                                   r.get("reason", ""), "", led.headlines.get(cite.get("url", ""), ""), cite.get("url", ""), cite.get("source", "")))
        elif r["event"] in ("close", "reduce"):
            lines.append(TradeLine("sell", r["symbol"], r["qty"], r["exit_price"], r["qty"] * r["exit_price"], _ist(parse_ts(r["exit_time"])), "",
                                   r.get("rule", ""), "", "", ""))
    return tuple(lines)


def _open_line(p: OpenPosition, today: date) -> OpenLine:
    cite = p.cites[0] if p.cites else None
    return OpenLine(p.symbol, _weekdays_between(p.entry_date, today), p.pnl_usd, p.pnl_pct, p.sell_by, cite.headline if cite else "",
                    cite.url if cite else "", cite.source if cite else "")


def _quiet(led: Ledger, since: datetime, as_of: datetime) -> Quiet:
    rows = led.in_window("proposals", since, as_of)
    best: dict[str, dict] = {}
    for r in rows:
        key = r["score"] if r.get("score") is not None else (r.get("confidence") or 0.0)
        if r["symbol"] not in best or key > best[r["symbol"]]["_key"]:
            best[r["symbol"]] = {**r, "_key": key}
    top = sorted(best.values(), key=lambda r: (-r["_key"], r["symbol"]))[:QUIET_TOP]
    return Quiet(len(led.in_window("news", since, as_of)), len(best),
                 tuple(Candidate(r["symbol"], r.get("action") or "none", r.get("score"), r.get("why", "")) for r in top))


def _sources(led: Ledger, cfg: AppConfig, since: datetime) -> tuple[SourceTrust, ...]:
    rows = led.rows["trust"]
    strength = cfg.pilot.trust.prior_strength
    now_counts, then_counts = counts_from_rows(rows), counts_from_rows([r for r in rows if parse_ts(r["ts"]) <= since])
    now, then = trust_table(cfg.sources, now_counts, strength), trust_table(cfg.sources, then_counts, strength)
    return tuple(SourceTrust(s, now[s], now[s] - then[s], *now_counts.get(s, (0, 0))) for s in sorted(now))


def conditions_view(led: Ledger, cfg: AppConfig, data_dir: Path, since: datetime, as_of: datetime) -> ConditionsView:
    active = load_active_conditions(cfg, data_dir, as_of)
    in_force = {k: sorted(v) if isinstance(v, (set, frozenset)) else v for k, v in active.model_dump().items() if k not in ("applied_ids", "restrictions")}
    changes = tuple(f"{c['field']} = {c['value']}" for r in led.in_window("conditions", since, as_of) for c in r.get("changes", ()))
    ignored: dict[str, int] = {}
    for r in led.in_window("inbox", since, as_of):
        if r.get("outcome") == "ignored":
            ignored[r.get("sender_domain") or "unknown"] = ignored.get(r.get("sender_domain") or "unknown", 0) + 1
    return ConditionsView(in_force, active.restrictions, changes, ignored)


def _missed(led: Ledger, cfg: AppConfig, since: datetime, as_of: datetime) -> tuple[str, ...]:
    ran = {r["run_id"] for r in led.rows["runs"]}
    out, day, last = [], to_et(since).date(), to_et(as_of).date()
    while day <= last:
        if cfg.pilot.pilot.start <= day <= cfg.pilot.pilot.end and day.weekday() < 5:
            for job in CHECKED_JOBS:
                ends = datetime.combine(day, getattr(cfg.pilot.schedule_et, job)[1], tzinfo=ET).astimezone(timezone.utc)
                if since < ends <= as_of and f"{day.isoformat()}-{job}" not in ran:
                    out.append(job)
        day += timedelta(days=1)
    return tuple(out)


def _health(led: Ledger, cfg: AppConfig, since: datetime, as_of: datetime) -> Health:
    runs = [r for r in led.in_window("runs", since, as_of) if r.get("job") != "report"]
    lines = tuple(RunLine(r["job"], r["status"], _ist(parse_ts(r["ts"])), tuple(r.get("errors") or ([r["error"]] if r.get("error") else [])),
                          tuple(r.get("warnings") or ())) for r in runs)
    yesterday = to_et(as_of).date() - timedelta(days=1)
    costs = led.rows["costs"]
    return Health(lines, tuple(e for l in lines for e in l.errors), tuple(w for l in lines for w in l.warnings), _missed(led, cfg, since, as_of),
                  sum(c["cost_usd"] for c in costs if to_et(parse_ts(c["ts"])).date() == yesterday), sum(c["cost_usd"] for c in costs))


def _alerts(health: Health, conditions: ConditionsView, halted: str | None, led: Ledger, since: datetime, as_of: datetime, runs) -> tuple[str, ...]:
    out = []
    if halted is not None:
        out.append(f"HALTED: {halted or 'data/HALT exists'}. No orders are placed until Saahil removes it.")
    for r in runs:
        for e in r.errors:
            out.append(f"{r.job} run failed: {e}")
    out += [f"missed run: {job}" for job in health.missed]
    out += [f"order alert: {o.get('reason', '')}" for o in led.in_window("orders", since, as_of) if o.get("event") == "alert"]
    out += [f"{n} email(s) ignored from {domain} (not the authorised sender)" for domain, n in sorted(conditions.ignored.items())]
    return tuple(out)


def build_report_data(cfg: AppConfig, data_dir: Path, *, as_of: datetime, final: bool = False) -> ReportData:
    led = Ledger(data_dir)
    since = _since(led, cfg, as_of)
    today = to_et(as_of).date()
    trades = _trade_lines(led, since, as_of)
    health = _health(led, cfg, since, as_of)
    conditions = conditions_view(led, cfg, data_dir, since, as_of)
    halted = halt_reason(data_dir)
    open_lines = tuple(_open_line(p, today) for p in led.open_positions())
    closed = tuple(ClosedLine(t.symbol, t.pnl_usd, t.pnl_pct, t.spy_pct, t.rule, t.entry_date, t.exit_date,
                              t.cites[0].headline if t.cites else "", t.cites[0].url if t.cites else "") for t in led.trades())
    runs = [r for r in health.runs]
    return ReportData(
        as_of, since, final, _numbers(led, cfg, since), trades, closed, open_lines,
        _quiet(led, since, as_of) if not any(t.side == "buy" for t in trades) else None,
        _sources(led, cfg, since), conditions, tuple(p for p in open_lines if p.sell_by and p.sell_by <= today), health,
        _alerts(health, conditions, halted, led, since, as_of, runs), halted, cfg.pilot.pilot.start, cfg.pilot.pilot.end)
