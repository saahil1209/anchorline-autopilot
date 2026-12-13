"""The mark run (SPEC §3): closed trades into the ledger with SPY over the hold, source trust, closing marks, equity with SPY."""
import json

import pytest

from autopilot.jobs import _log_equity
from autopilot.ledger import Ledger
from autopilot.logs import JsonlLog, Redactor
from autopilot.mark import run_mark
from fake_broker import FakeClock
from job_helpers import JobBroker, PRICES, services
from report_helpers import AS_OF, make_pilot, utc

NOW = utc(15, 21, 15)
PRICES_WITH_SPY = {**PRICES, "SPY": 603.0, "BBB": 49.0, "EEE": 101.0}


@pytest.fixture
def world(project):
    cfg, d = make_pilot(project)
    for stream in ("trades", "trust"):                       # let the mark run rebuild them
        (d / f"{stream}.jsonl").unlink()
    (d / "marks.jsonl").unlink()
    log = JsonlLog(d, Redactor({}))
    return cfg, d, log, services(broker=JobBroker(PRICES_WITH_SPY))


def mark(cfg, log, svc, run_id="2026-12-15-mark"):
    return run_mark(cfg, run_id=run_id, now=NOW, log=log, svc=svc)


def test_a_closed_position_becomes_a_trade_with_spy_over_the_hold(world):
    cfg, d, log, svc = world
    report = mark(cfg, log, svc)
    t, = Ledger(d).trades()
    assert report.trades_closed == 1 and (t.symbol, t.pnl_usd, t.pnl_pct, t.rule) == ("AAA", 300.0, 6.0, "take_profit")
    assert t.spy_pct == 0.5 and t.win is True and t.reason == "raised guidance"                     # SPY 600 -> 603 across the hold
    assert t.cites[0].headline == "Alpha Corp raises full-year guidance" and t.cites[0].source == "prnewswire"


def test_every_cited_source_gets_a_trust_update_naming_the_trade(world):
    cfg, d, log, svc = world
    mark(cfg, log, svc)
    row, = log.read("trust")
    assert (row["source"], row["win"], row["trade_id"]) == ("prnewswire", True, "2026-12-14-open-AAA:2026-12-15-close")
    assert (row["return_pct"], row["spy_return_pct"]) == (6.0, 0.5)


def test_a_losing_trade_against_spy_is_a_loss_for_its_sources(world):
    cfg, d, log, svc = world
    rows = (d / "positions.jsonl").read_text().replace('"pnl_pct": 6.0', '"pnl_pct": 0.3').replace('"exit_price": 106.0', '"exit_price": 100.3')
    (d / "positions.jsonl").write_text(rows)
    mark(cfg, log, svc)
    assert log.read("trust")[0]["win"] is False and Ledger(d).trades()[0].win is False


def test_the_mark_run_is_idempotent(world):
    cfg, d, log, svc = world
    mark(cfg, log, svc)
    again = mark(cfg, log, svc, run_id="2026-12-15-mark-again")
    assert again.trades_closed == 0 and len(log.read("trades")) == 1 and len(log.read("trust")) == 1


def test_without_spy_prices_the_trade_is_logged_but_trust_is_not_updated(world):
    cfg, d, log, svc = world
    (d / "equity.jsonl").write_text("\n".join(l for l in (d / "equity.jsonl").read_text().splitlines() if '"spy_price": 603.0' not in l or "close" not in l) + "\n")
    report = mark(cfg, log, svc)
    t, = Ledger(d).trades()
    assert t.spy_pct is None and t.win is None and log.read("trust") == [] and any("SPY" in w for w in report.warnings)


def test_closing_marks_and_an_equity_row_with_spy_are_written(world):
    cfg, d, log, svc = world
    mark(cfg, log, svc)
    marks = {m["symbol"]: m["close"] for m in log.read("marks") if m["run_id"] == "2026-12-15-mark"}
    assert marks == {"BBB": 49.0, "EEE": 101.0, "SPY": 603.0}
    eq = [r for r in log.read("equity") if r["run_id"] == "2026-12-15-mark"][-1]
    assert eq["spy_price"] == 603.0 and eq["equity"] == 100000.0


def test_a_quote_failure_is_reported_and_the_trade_ledger_still_updates(project):
    cfg, d = make_pilot(project)
    (d / "trades.jsonl").unlink()
    log = JsonlLog(d, Redactor({}))
    report = mark(cfg, log, services(quote_error=RuntimeError("quotes down")))
    assert any("quotes down" in e for e in report.errors) and report.trades_closed == 1


def test_trading_runs_record_spy_in_the_equity_row(project):
    cfg, d = make_pilot(project)
    log = JsonlLog(d, Redactor({}))
    _log_equity(log, services(broker=JobBroker(PRICES_WITH_SPY)), "2026-12-16-open", AS_OF)
    assert log.read("equity")[-1]["spy_price"] == 603.0
    _log_equity(log, services(broker=JobBroker(PRICES)), "2026-12-16-midday", AS_OF)               # no SPY quote: null, never a failure
    assert log.read("equity")[-1]["spy_price"] is None
