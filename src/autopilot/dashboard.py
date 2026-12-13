"""The static dashboard (SPEC §11): an index and three views, built from data/*.jsonl with Jinja2 and inline SVG. No JavaScript.

Only fields listed here are ever rendered, never raw log rows, so email subjects, senders and bodies cannot reach the site
(D20, D32). Before anything is written the pages are scanned for the run's secrets.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from .charts import Series, line_chart
from .config import AppConfig
from .fmt import FILTERS, both_clocks, pct, usd
from .halt import halt_reason
from .ledger import Ledger, parse_ts
from .report import TEMPLATES
from .report_data import conditions_view
from .schedule import to_et
from .trust import counts_from_rows, trust_score

PILOT_COLOR, SPY_COLOR = "#0d6b5c", "#a8782a"
SOURCE_COLORS = ("#0d6b5c", "#a8782a", "#4b5fa8", "#a52d1b")
RECENT_RUNS, RECENT_REJECTED = 30, 40
_KEY_SHAPE = re.compile(r"AIza[0-9A-Za-z_\-]{20,}")
MIN_SECRET_LENGTH = 8


class SiteError(Exception):
    """The site was not written because a page would have published a secret."""


def _env() -> Environment:
    env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=True, undefined=StrictUndefined, trim_blocks=True, lstrip_blocks=True)
    env.filters.update(FILTERS)
    return env


def _equity_chart(led: Ledger, start: float) -> str:
    pts = led.equity()
    spy0 = next((p.spy for p in pts if p.spy), None)
    spy_line, last = [], start
    for p in pts:
        last = start * p.spy / spy0 if p.spy and spy0 else last
        spy_line.append(last)
    labels = [f"{to_et(pts[0].time):%d %b}", f"{to_et(pts[-1].time):%d %b}"] if pts else []
    return line_chart([Series("Pilot", PILOT_COLOR, tuple(p.equity for p in pts)), Series("SPY, same start", SPY_COLOR, tuple(spy_line), dashed=True)], labels,
                      title="Pilot equity against SPY")


def _trust_history(led: Ledger, cfg: AppConfig) -> tuple[str, list]:
    rows = sorted(led.rows["trust"], key=lambda r: r["ts"])
    strength = cfg.pilot.trust.prior_strength
    sources = {n: c for n, c in cfg.sources.items() if c.prior_trust is not None}
    series = {n: [trust_score(c.prior_trust, strength, 0, 0)] for n, c in sources.items()}
    for i in range(1, len(rows) + 1):
        counts = counts_from_rows(rows[:i])
        for n, c in sources.items():
            series[n].append(trust_score(c.prior_trust, strength, *counts.get(n, (0, 0))))
    chart = line_chart([Series(n, SOURCE_COLORS[i % len(SOURCE_COLORS)], tuple(v)) for i, (n, v) in enumerate(series.items())],
                       ["start", f"{to_et(parse_ts(rows[-1]['ts'])):%d %b}"] if rows else [], title="Source trust over time",
                       fmt=lambda v: f"{v:.2f}") if rows else '<p class="muted">Trust moves only when trades close. No closed trades yet.</p>'
    final = counts_from_rows(rows)
    table = [{"source": n, "trust": series[n][-1], "wins": final.get(n, (0, 0))[0], "losses": final.get(n, (0, 0))[1]} for n in series]
    return chart, table


def _costs(led: Ledger) -> tuple[list, float]:
    grouped: dict[tuple[str, str], list] = {}
    for c in led.rows["costs"]:
        key = (to_et(parse_ts(c["ts"])).date().isoformat(), c["call_type"])
        g = grouped.setdefault(key, [0, 0, 0.0])
        g[0] += c["input_tokens"]
        g[1] += c["output_tokens"]
        g[2] += c["cost_usd"]
    rows = [{"day": d, "call_type": t, "input_tokens": f"{g[0]:,}", "output_tokens": f"{g[1]:,}", "cost": g[2]} for (d, t), g in sorted(grouped.items())]
    return rows, sum(c["cost_usd"] for c in led.rows["costs"])


def _runs(led: Ledger) -> list:
    out = []
    for r in reversed(led.rows["runs"][-RECENT_RUNS:]):
        problems = list(r.get("errors") or ([r["error"]] if r.get("error") else []))
        out.append({"run_id": r["run_id"], "status": r["status"], "when": both_clocks(parse_ts(r["ts"])), "problems": "; ".join(problems) if problems else ""})
    return out


def _days_left(today: date, end: date) -> int:
    n, d = 0, today
    while d <= end:
        n += d.weekday() < 5
        d += timedelta(days=1)
    return n


def _karthik(cfg, led: Ledger, data_dir: Path, now: datetime, since0: datetime) -> dict:
    start = cfg.pilot.pilot.starting_equity
    trust_chart, sources = _trust_history(led, cfg)
    view = conditions_view(led, cfg, data_dir, since0, now)
    today = to_et(now).date()
    costs, total = _costs(led)
    rejected = [r for r in led.rows["proposals"] if r.get("outcome") != "buy"][-RECENT_REJECTED:]
    return {
        "halted": halt_reason(data_dir), "completed": len(led.trades()), "target": cfg.pilot.pilot.target_completed_trades,
        "open_count": len(led.open_positions()), "days_left": _days_left(today, cfg.pilot.pilot.end),
        "equity_chart": _equity_chart(led, start), "open": [_open_view(p, today) for p in led.open_positions()],
        "closed": list(reversed(led.trades())), "rejected": [dict(run_id=r["run_id"], symbol=r["symbol"], action=r.get("action") or "none",
                                                              score=r.get("score"), why=r.get("why", "")) for r in reversed(rejected)],
        "trust_chart": trust_chart, "sources": sources, "in_force": view.in_force, "restrictions": view.restrictions,
        "changes": [{"when": both_clocks(parse_ts(r["ts"])), "what": "; ".join(f"{c['field']} = {c['value']}" for c in r.get("changes", ())) +
                     ("; restriction: " + ", ".join(r["restrictions"]) if r.get("restrictions") else "")} for r in led.rows["conditions"]],
        "ignored": view.ignored, "costs": costs, "cost_total": total, "runs": _runs(led),
    }


def _open_view(p, today: date) -> dict:
    from .report_data import _weekdays_between
    return {"symbol": p.symbol, "days_held": _weekdays_between(p.entry_date, today), "score": p.score, "pnl_usd": p.pnl_usd, "pnl_pct": p.pnl_pct,
            "sell_by": p.sell_by, "reason": p.reason, "cites": p.cites}


def _family(cfg, led: Ledger) -> dict:
    fam = next((f for f in cfg.families if f.id == "A"), cfg.families[0])
    start = cfg.pilot.pilot.starting_equity
    pts = led.equity()
    equity = pts[-1].equity if pts else start
    labels = [f"{to_et(pts[0].time):%d %b}", f"{to_et(pts[-1].time):%d %b}"] if pts else []
    chart = line_chart([Series(f"{fam.label} share", PILOT_COLOR, tuple(p.equity * fam.share for p in pts))], labels, title=f"Value of {fam.label}")
    story = []
    for t in led.trades():
        gain = "a gain" if t.pnl_usd >= 0 else "a loss"
        story.append({"when": t.exit_time, "text": f"Sold {t.symbol} on {t.exit_date:%a %d %b} for {gain} of {usd(abs(t.pnl_usd * fam.share))} ({pct(t.pnl_pct)}). Bought because: {t.reason}.",
                      "url": t.cites[0].url if t.cites else "", "headline": t.cites[0].headline if t.cites else ""})
    for p in led.open_positions():
        story.append({"when": p.entry_time, "text": f"Holding {p.symbol} ({usd(p.qty * p.entry_price * fam.share)} bought on {p.entry_date:%a %d %b}) because: {p.reason}.",
                      "url": p.cites[0].url if p.cites else "", "headline": p.cites[0].headline if p.cites else ""})
    return {"label": fam.label, "share": fam.share, "value": equity * fam.share, "pnl_usd": (equity - start) * fam.share,
            "pnl_pct": (equity / start - 1) * 100, "chart": chart, "story": [{k: v for k, v in s.items() if k != "when"} for s in sorted(story, key=lambda s: s["when"])]}


def _owner(cfg, led: Ledger, data_dir: Path, now: datetime) -> dict:
    start = cfg.pilot.pilot.starting_equity
    pts = led.equity()
    equity = pts[-1].equity if pts else start
    spy = [p.spy for p in pts if p.spy]
    trades = led.trades()
    judged = [t for t in trades if t.win is not None]
    today = to_et(now).date()
    orders_today = [r for r in led.rows["positions"] if to_et(parse_ts(r["ts"])).date() == today]
    halted = halt_reason(data_dir)
    if halted is not None:
        status = "Halted"
    elif orders_today:
        status = f"Trading: {len(orders_today)} order(s) today"
    elif today < cfg.pilot.pilot.start:
        status = "Waiting for the pilot to start"
    else:
        status = "Quiet: no orders today"

    def describe(t):
        return f"{t.symbol}: {usd(t.pnl_usd)} ({pct(t.pnl_pct)})"
    best = max(trades, key=lambda t: t.pnl_pct, default=None)
    worst = min(trades, key=lambda t: t.pnl_pct, default=None)
    return {"halted": halted, "status": status, "equity": equity, "total_return_pct": (equity / start - 1) * 100,
            "spy_return_pct": (spy[-1] / spy[0] - 1) * 100 if len(spy) >= 2 else None, "completed": len(trades),
            "target": cfg.pilot.pilot.target_completed_trades,
            "win_rate": f"{sum(t.win for t in judged) / len(judged) * 100:.0f}%" if judged else "n/a",
            "best": describe(best) if best else "n/a", "worst": describe(worst) if worst else "n/a"}


def _check_clean(pages: dict[str, str], secrets: Iterable[str]) -> None:
    needles = [s for s in secrets if s and len(s) >= MIN_SECRET_LENGTH]
    for name, html in pages.items():
        if _KEY_SHAPE.search(html) or any(n in html for n in needles):
            raise SiteError(f"{name} would publish a secret: nothing was written")


def build_site(cfg: AppConfig, data_dir: Path, out_dir: Path, *, now: datetime, secrets: Iterable[str] = ()) -> list[Path]:
    led = Ledger(data_dir)
    env = _env()
    updated = both_clocks(now)
    since0 = datetime.combine(cfg.pilot.pilot.start, datetime.min.time(), tzinfo=to_et(now).tzinfo)
    views = {
        "index.html": ("index.html.j2", {"title": "Anchorline news pilot", "root": "", "page": "index"}),
        "karthik/index.html": ("karthik.html.j2", {"title": "Karthik: the full picture", "root": "../", "page": "karthik", "k": _karthik(cfg, led, data_dir, now, since0)}),
        "family/index.html": ("family.html.j2", {"title": "Your family's share", "root": "../", "page": "family", "f": _family(cfg, led)}),
        "owner/index.html": ("owner.html.j2", {"title": "Mr Anand: at a glance", "root": "../", "page": "owner", "o": _owner(cfg, led, data_dir, now)}),
    }
    pages = {name: env.get_template(tpl).render(updated=updated, **ctx) for name, (tpl, ctx) in views.items()}
    _check_clean(pages, secrets)
    written = []
    for name, html in pages.items():
        path = out_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(html, encoding="utf-8")
        written.append(path)
    return written


def main() -> None:
    """python -m autopilot.dashboard: rebuild site/ from data/. Used by the workflow after every run."""
    import os
    import sys
    from datetime import timezone

    from .config import load_config

    root = Path(__file__).resolve().parents[2]
    env = dict(os.environ)
    secrets = [v for k, v in env.items() if v and any(w in k for w in ("KEY", "SECRET", "PASSWORD", "TOKEN"))]
    try:
        build_site(load_config(root), root / "data", root / "site", now=datetime.now(timezone.utc), secrets=secrets)
    except Exception as exc:  # noqa: BLE001 - the old site stays up; the workflow reports the failure
        print(f"dashboard build failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
