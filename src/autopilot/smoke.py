"""S5 smoke test, run by hand on the TEST paper account: one share bought from cited news and sold again, both through the gate.

    python -m autopilot.smoke

It refuses any account but ALPACA_TEST_ACCOUNT_NUMBER, logs to data/smoke/ (never the pilot's data/*.jsonl), and is
resumable: a step whose run_id already has orders at Alpaca is not repeated. Delete config/smoke.yaml after it passes.
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping

import yaml
from pydantic import BaseModel, ConfigDict, Field

from .clients import assert_paper, make_trading_client
from .config import AppConfig, base_conditions, load_config
from .halt import is_halted
from .jobs import Services, _account_state, build_services, gather_proposals, gate_and_submit
from .logs import JsonlLog, Redactor
from .orders import load_holdings
from .run import account_pin_problem
from .schedule import to_et
from .state import BuyCandidate
from .trading import load_universe_rows

ROOT = Path(__file__).resolve().parents[2]
TERMINAL = {"filled", "canceled", "rejected", "expired"}


class SmokeSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    account_env: str = Field(pattern=r"^ALPACA_TEST_")
    data_dir: str = Field(pattern=r"^data/smoke")
    shares: int = Field(ge=1, le=5)


@dataclass(frozen=True)
class SmokeResult:
    ok: bool
    lines: tuple[str, ...]


def load_smoke_settings(root: Path) -> SmokeSettings:
    return SmokeSettings(**yaml.safe_load((root / "config" / "smoke.yaml").read_text()))


def _refusal(cfg: AppConfig, settings: SmokeSettings, env: Mapping[str, str], client) -> tuple[str | None, object]:
    account = client.get_account()
    assert_paper(client, account)
    pin = account_pin_problem(env, account, settings.account_env)
    if pin:
        return pin, account
    if is_halted(cfg.root / "data") or is_halted(cfg.root / settings.data_dir):
        return "data/HALT exists: the smoke test places no orders", account
    return None, account


def _fallback(log: JsonlLog, universe: set[str], run_id: str) -> BuyCandidate | None:
    """No model buy: take the newest verified item this run logged (TEST account only, never in the pilot)."""
    rows = [r for r in log.read("news") if r.get("run_id") == run_id and r.get("url_ok") is True
            and r.get("url", "").startswith("https://") and set(r.get("symbols", [])) & universe]
    if not rows:
        return None
    row = max(rows, key=lambda r: r["published_at"])
    symbol = sorted(set(row["symbols"]) & universe)[0]
    return BuyCandidate(f"{run_id}-{symbol}", symbol, 0.0, 0.0, ((row["source"], row["url"]),),
                        "smoke fallback: no model buy this morning; TEST account only")


def _buy_candidate(cfg, settings, svc, log, run_id, now, account) -> tuple[BuyCandidate | None, str]:
    acct = _account_state(cfg, account, log)
    universe = load_universe_rows(cfg.root / cfg.pilot.universe_file)
    proposed = gather_proposals(cfg, run_id=run_id, now=now, holdings=(), equity=acct.equity, conditions=base_conditions(cfg.pilot),
                                log=log, svc=svc, universe=universe)
    note = f"model: {len(proposed.buys)} buy(s)" + (f", errors: {'; '.join(proposed.errors)}" if proposed.errors else "")
    pick = proposed.buys[0] if proposed.buys else _fallback(log, {r.symbol for r in universe}, run_id)
    if pick is None:
        return None, note
    quote = (proposed.quotes or {}).get(pick.symbol) or svc.quotes([pick.symbol]).get(pick.symbol)
    if quote is None or not quote.latest:
        return None, f"{note}; no quote for {pick.symbol}"
    sized = BuyCandidate(pick.proposal_id, pick.symbol, pick.score, round(quote.latest * settings.shares, 2), pick.citations, pick.reason)
    return sized, f"{note}; buying {settings.shares} share(s) of {pick.symbol} (~${sized.notional:,.2f})"


def _step(cfg, svc, log, data_dir: Path, *, job, run_id, now, account, conditions, buys, quotes):
    rows = log.read("positions")
    today = to_et(now).date()
    return gate_and_submit(cfg, job=job, run_id=run_id, now=now, today=today, rows=rows, holdings=load_holdings(rows), quotes=quotes,
                           calendar=tuple(svc.calendar(today)), acct=_account_state(cfg, account, log), conditions=conditions,
                           bad_news=frozenset(), buys=buys, universe=load_universe_rows(cfg.root / cfg.pilot.universe_file),
                           data_dir=data_dir, log=log, svc=svc,
                           in_window=True, errors=[], warnings=[])


def _verify(svc: Services, log: JsonlLog, run_ids) -> list[str]:
    problems = []
    for row in (r for r in log.read("orders") if r.get("event") == "final" and r.get("run_id") in run_ids):
        live = svc.broker.get_order(row["order_id"])
        if (live.status, round(live.filled_qty, 6)) != (row["status"], round(row["filled_qty"], 6)):
            problems.append(f"{row['client_order_id']}: logged {row['status']} {row['filled_qty']}, Alpaca {live.status} {live.filled_qty}")
    for run_id in run_ids:
        problems += [f"{o.client_order_id} still open ({o.status})" for o in svc.broker.orders_for_run(run_id) if o.status not in TERMINAL]
    if svc.broker.positions():
        problems.append(f"account not flat: {svc.broker.positions()}")
    return problems


def run_smoke(cfg: AppConfig, env: Mapping[str, str], now: datetime, client, make_services: Callable[..., Services]) -> SmokeResult:
    settings = load_smoke_settings(cfg.root)
    refusal, account = _refusal(cfg, settings, env, client)
    if refusal:
        return SmokeResult(False, (f"REFUSED: {refusal}",))
    svc = make_services(cfg, env, client)
    if not svc.broker.market_is_open():
        return SmokeResult(False, ("REFUSED: the market is closed",))
    day = to_et(now).date().isoformat()
    buy_id, sell_id = f"{day}-smoke-buy", f"{day}-smoke-sell"
    data_dir = cfg.root / settings.data_dir
    log = JsonlLog(data_dir, Redactor(env))
    lines: list[str] = [f"account {account.account_number} (TEST) confirmed"]

    candidate = None
    if svc.broker.orders_for_run(buy_id):
        lines.append(f"{buy_id}: already sent earlier, not repeated")
    else:
        candidate, note = _buy_candidate(cfg, settings, svc, log, buy_id, now, account)
        lines.append(note)
        if candidate is None:
            return SmokeResult(False, (*lines, "FAILED: no verified news to cite, so no smoke buy"))
        quotes = dict(svc.quotes([candidate.symbol]))
        report = _step(cfg, svc, log, data_dir, job="open", run_id=buy_id, now=now, account=svc.account(), conditions=base_conditions(cfg.pilot),
                       buys=(candidate,), quotes=quotes)
        lines += [f"buy: {line}" for line in report.gate_lines] + [f"buy error: {e}" for e in report.errors]
        if not load_holdings(log.read("positions")):
            return SmokeResult(False, (*lines, "FAILED: the buy did not fill"))
        rerun = _step(cfg, svc, log, data_dir, job="open", run_id=buy_id, now=now, account=svc.account(), conditions=base_conditions(cfg.pilot),
                      buys=(candidate,), quotes=quotes)
        lines.append(f"rerun of {buy_id}: gate {rerun.mode}, " + ("nothing sent" if not rerun.orders else f"SENT {len(rerun.orders)}"))

    holdings = load_holdings(log.read("positions"))
    if holdings and not svc.broker.orders_for_run(sell_id):
        close_all = base_conditions(cfg.pilot).model_copy(update={"close_all_now": True})
        report = _step(cfg, svc, log, data_dir, job="open", run_id=sell_id, now=now, account=svc.account(), conditions=close_all, buys=(),
                       quotes=dict(svc.quotes([h.symbol for h in holdings])))
        lines += [f"sell: {line}" for line in report.gate_lines] + [f"sell error: {e}" for e in report.errors]

    problems = _verify(svc, log, (buy_id, sell_id))
    lines += [f"PROBLEM: {p}" for p in problems] or ["orders match Alpaca; account flat; no open orders"]
    return SmokeResult(not problems, tuple(lines))


def rehearse(cfg: AppConfig, env: Mapping[str, str], now: datetime, client, make_services: Callable[..., Services]) -> SmokeResult:
    """The full open-run path on live data into a throw-away folder. Refuses while the market is open, so it can never trade."""
    import tempfile
    from .jobs import run_trading_job
    svc = make_services(cfg, env, client)
    if svc.broker.market_is_open():
        return SmokeResult(False, ("REFUSED: rehearsal runs only while the market is closed",))
    account = client.get_account()
    assert_paper(client, account)
    with tempfile.TemporaryDirectory() as tmp:
        log = JsonlLog(Path(tmp), Redactor(env))
        run_id = f"{to_et(now).date().isoformat()}-rehearsal"
        report = run_trading_job(cfg, job="open", run_id=run_id, now=now, account=account, conditions=base_conditions(cfg.pilot),
                                 data_dir=Path(tmp), log=log, svc=svc, in_window=True)
        props = [f"  {r['symbol']:<6} {r['outcome']:<8} score={r['score'] if r['score'] is None else round(r['score'], 3)} {r['why'][:90]}"
                 for r in log.read("proposals")]
        news = log.read("news")
    lines = [f"rehearsal {run_id} on account {account.account_number}: status {report.status}",
             f"news items put to the model: {sum(1 for n in news if n.get('proposed'))}, logged: {len(news)}",
             "proposals:", *(props or ["  none"]), *report.gate_lines,
             *[f"ERROR {e}" for e in report.errors], *[f"warning: {w}" for w in report.warnings]]
    return SmokeResult(report.status == "done" and not report.orders, tuple(lines))


def main(argv: list[str] | None = None) -> int:
    from dotenv import dotenv_values
    argv = sys.argv[1:] if argv is None else argv
    env = {**dotenv_values(ROOT / ".env"), **os.environ}
    cfg = load_config(ROOT)
    if argv == ["--rehearse"]:
        result = rehearse(cfg, env, datetime.now(timezone.utc), make_trading_client(env), build_services)
        print("\n".join(result.lines))
        return 0 if result.ok else 1
    result = run_smoke(cfg, env, datetime.now(timezone.utc), make_trading_client(env), build_services)
    print("\n".join(result.lines))
    print("SMOKE TEST PASSED" if result.ok else "SMOKE TEST FAILED")
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())
