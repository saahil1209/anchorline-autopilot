"""SPEC §8: orders. submit() takes only gate output; sells before buys; fills, cancels, positions rows."""
import ast
from dataclasses import replace
from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from autopilot.broker import AlpacaBroker, BrokerOrder
from autopilot.config import load_config
from autopilot.halt import is_halted
from autopilot.logs import JsonlLog, Redactor
from autopilot.orders import NotApproved, client_order_id, last_sold, load_holdings, reconcile, submit
from autopilot.risk.gate import evaluate
from autopilot.state import AccountState
from fake_broker import FakeBroker, FakeClock
from fakes import REPO
from s4_helpers import TUE, buy, gate_input, holding, quote, sell

NOW = datetime(2026, 12, 15, 14, 50, tzinfo=timezone.utc)   # Tue 09:50 ET
RUN = "2026-12-15-open"
PRICES = {"EEE": 104.0, "AAA": 100.0, "WHL": 300.0, "GGG": 100.0, "FFF": 100.0}


@pytest.fixture
def cfg(project):
    return load_config(project)


@pytest.fixture
def log(project):
    return JsonlLog(project / "data", Redactor({}))


def approve(cfg, **overrides):
    overrides.setdefault("quotes", {s: quote(latest=p, prior=p) for s, p in PRICES.items()})
    return evaluate(gate_input(cfg, **overrides), cfg.pilot).approved


def do_submit(approved, broker, log, project, holdings=(), run_id=RUN, clock=None):
    clock = clock or FakeClock()
    return submit(approved, run_id=run_id, broker=broker, log=log, holdings=holdings, now=NOW, data_dir=project / "data",
                  timeout_s=120, poll_s=2.0, sleep=clock.sleep, monotonic=clock.monotonic)


HELD = (holding("EEE", qty=50.0, entry=100.0),)


def test_full_run_sells_first_then_buys_and_writes_positions(cfg, log, project):
    approved = approve(cfg, holdings=HELD, exits=(sell("EEE"),), buys=(buy("AAA", 0.9, 7000.0), buy("WHL", 0.8, 7000.0)))
    broker = FakeBroker(PRICES)
    report = do_submit(approved, broker, log, project, HELD)
    assert report.status == "done"
    assert [(s, sym) for s, sym, *_ in broker.submitted] == [("sell", "EEE"), ("buy", "AAA"), ("buy", "WHL")]
    assert broker.submitted[0][2] == "ap-2026-12-15-open-EEE-sell" == client_order_id(RUN, "EEE", "sell")
    assert broker.submitted[1][3:] == (None, 7000.0)          # fractionable: dollars
    assert broker.submitted[2][3:] == (23.0, None)            # whole shares, rounded down

    rows = log.read("positions")
    closed = [r for r in rows if r["event"] == "close"][0]
    assert (closed["symbol"], closed["rule"], closed["exit_price"], closed["pnl_usd"], closed["pnl_pct"]) == ("EEE", "max_hold", 104.0, 200.0, 4.0)
    opened = {r["symbol"]: r for r in rows if r["event"] == "open"}
    assert opened["AAA"]["qty"] == 70.0 and opened["AAA"]["entry_price"] == 100.0
    assert opened["AAA"]["citations"] == [{"source": "sec_filings", "url": "https://www.sec.gov/Archives/edgar/data/1/x.htm"}]
    assert opened["AAA"]["proposal_id"] == "p-AAA" and opened["AAA"]["reason"] == "guidance raised"
    assert opened["AAA"]["sell_by"] == "2026-12-18" and opened["AAA"]["entry_date"] == "2026-12-15"
    assert opened["WHL"]["qty"] == 23.0
    assert {r["event"] for r in log.read("orders")} >= {"submitted", "final"}


@pytest.mark.parametrize("fake", [
    {"run_id": RUN, "sells": (), "buys": ()},
    SimpleNamespace(run_id=RUN, sells=(), buys=(), cash_available=1e9, create_halt=False, mode="normal"),
    None,
])
def test_submit_accepts_nothing_but_gate_output(cfg, log, project, fake):
    broker = FakeBroker(PRICES)
    with pytest.raises(NotApproved):
        do_submit(fake, broker, log, project)
    assert broker.submitted == []


def test_a_copied_or_edited_approval_is_refused(cfg, log, project):
    approved = approve(cfg, buys=(buy("AAA"),))
    edited = replace(approved, buys=approved.buys * 3)
    broker = FakeBroker(PRICES)
    with pytest.raises(NotApproved):
        do_submit(edited, broker, log, project)
    assert broker.submitted == []


def test_run_id_mismatch_and_reuse_are_refused(cfg, log, project):
    approved = approve(cfg, buys=(buy("AAA"),))
    broker = FakeBroker(PRICES)
    with pytest.raises(NotApproved):
        do_submit(approved, broker, log, project, run_id="2026-12-15-midday")
    with pytest.raises(NotApproved):          # an approval is used up once tried
        do_submit(approved, broker, log, project)
    assert broker.submitted == []


def test_a_second_run_with_the_same_run_id_submits_nothing(cfg, log, project):
    broker = FakeBroker(PRICES)
    assert do_submit(approve(cfg, buys=(buy("AAA"),)), broker, log, project).status == "done"
    sent = len(broker.submitted)
    report = do_submit(approve(cfg, buys=(buy("GGG"),)), broker, log, project)
    assert report.status == "already_submitted"
    assert len(broker.submitted) == sent


def test_orders_already_at_alpaca_for_this_run_block_a_resubmit_even_with_empty_logs(cfg, log, project):
    existing = BrokerOrder(id="x", client_order_id=f"ap-{RUN}-AAA-buy", symbol="AAA", side="buy", status="filled", filled_qty=1, filled_avg_price=1)
    broker = FakeBroker(PRICES, existing=[existing])
    assert do_submit(approve(cfg, buys=(buy("GGG"),)), broker, log, project).status == "already_submitted"
    assert broker.submitted == []


def test_nothing_is_sent_while_the_market_is_closed(cfg, log, project):
    broker = FakeBroker(PRICES, market_open=False)
    assert do_submit(approve(cfg, holdings=HELD, exits=(sell("EEE"),)), broker, log, project, HELD).status == "market_closed"
    assert broker.submitted == []
    blocked = evaluate(gate_input(cfg, market_open=False, buys=(buy("AAA"),)), cfg.pilot)
    assert blocked.approved.buys == () and blocked.approved.sells == ()


def test_unfilled_sell_is_cancelled_and_buys_that_need_its_cash_do_not_go(cfg, log, project):
    acct = AccountState(equity=100_000.0, cash=13_000.0, last_equity=100_000.0, peak_equity=100_000.0, is_paper=True)
    approved = approve(cfg, account=acct, holdings=HELD, exits=(sell("EEE"),), buys=(buy("AAA", 0.9, 7000.0), buy("GGG", 0.8, 5000.0)))
    assert len(approved.buys) == 2            # the gate counted on the sell proceeds
    broker = FakeBroker(PRICES, behaviour={"EEE": "never"})
    report = do_submit(approved, broker, log, project, HELD)
    assert broker.cancelled == ["EEE"]
    assert [sym for side, sym, *_ in broker.submitted if side == "buy"] == ["AAA"]      # 8,000 above the floor, no proceeds
    assert "GGG" in report.skipped[0]
    assert not [r for r in log.read("positions") if r["symbol"] == "EEE"]


def test_partial_fills_are_recorded_as_they_are(cfg, log, project):
    approved = approve(cfg, holdings=HELD, exits=(sell("EEE"),), buys=(buy("AAA"),))
    broker = FakeBroker(PRICES, behaviour={"EEE": "partial", "AAA": "partial"})
    do_submit(approved, broker, log, project, HELD)
    rows = {r["symbol"]: r for r in log.read("positions")}
    assert rows["EEE"]["event"] == "reduce" and rows["EEE"]["qty"] == 25.0
    assert rows["AAA"]["event"] == "open" and rows["AAA"]["qty"] == 35.0
    assert sorted(broker.cancelled) == ["AAA", "EEE"]


def test_a_broker_error_on_one_order_does_not_stop_the_others(cfg, log, project):
    approved = approve(cfg, buys=(buy("AAA", 0.9), buy("GGG", 0.8)))
    broker = FakeBroker(PRICES, behaviour={"AAA": "error"})
    report = do_submit(approved, broker, log, project)
    assert [sym for _, sym, *_ in broker.submitted] == ["GGG"]
    assert report.errors and "AAA" in report.errors[0]
    assert any(r["event"] == "error" and r["symbol"] == "AAA" for r in log.read("orders"))


def test_drawdown_halt_sells_everything_then_creates_the_halt_file(cfg, log, project):
    holdings = (holding("EEE"), holding("GGG", qty=30.0))
    acct = AccountState(equity=89_000.0, cash=80_000.0, last_equity=90_000.0, peak_equity=100_000.0, is_paper=True)
    approved = approve(cfg, account=acct, holdings=holdings, buys=(buy("AAA"),))
    broker = FakeBroker(PRICES)
    report = do_submit(approved, broker, log, project, holdings)
    assert [(side, sym) for side, sym, *_ in broker.submitted] == [("sell", "EEE"), ("sell", "GGG")]
    assert report.halted and is_halted(project / "data")


def test_holdings_fold_from_positions_rows_and_reconcile(cfg, log, project):
    approved = approve(cfg, buys=(buy("AAA"), buy("GGG", 0.6)))
    do_submit(approved, FakeBroker(PRICES), log, project)
    holdings = load_holdings(log.read("positions"))
    assert {(h.symbol, h.qty, h.entry_date) for h in holdings} == {("AAA", 70.0, TUE), ("GGG", 70.0, TUE)}
    assert reconcile(holdings, {"AAA": 70.0, "GGG": 70.0}) == ()
    assert reconcile(holdings, {"AAA": 70.0}) != ()
    assert reconcile(holdings, {"AAA": 70.0, "GGG": 69.0, "ZZZ": 1.0}) != ()

    later = submit(evaluate(gate_input(cfg, holdings=holdings, exits=(sell("AAA", 70.0, "stop_loss"),),
                                       quotes={"AAA": quote(95.0, 95.0)}), cfg.pilot).approved,
                   run_id=RUN, broker=FakeBroker({"AAA": 95.0}), log=JsonlLog(project / "other", Redactor({})),
                   holdings=holdings, now=NOW, data_dir=project / "data", timeout_s=1, sleep=lambda s: None, monotonic=FakeClock().monotonic)
    assert later.status == "done"
    rows = JsonlLog(project / "other", Redactor({})).read("positions")
    assert load_holdings(log.read("positions") + rows) == tuple(h for h in holdings if h.symbol == "GGG")
    assert last_sold(rows) == {"AAA": TUE}


# ---- the only route to the broker is orders.submit() ----

SRC = REPO / "src" / "autopilot"


def _calls(path, attr):
    return [n for n in ast.walk(ast.parse(path.read_text())) if isinstance(n, ast.Call) and getattr(n.func, "attr", None) == attr]


def test_only_broker_py_calls_alpaca_submit_order():
    callers = sorted(p.name for p in SRC.rglob("*.py") if _calls(p, "submit_order"))
    assert callers == ["broker.py"]


def test_only_orders_py_calls_broker_submit():
    callers = sorted(p.relative_to(SRC).as_posix() for p in SRC.rglob("*.py") if _calls(p, "submit"))
    assert callers == ["orders.py"]


# ---- the Alpaca adapter (with a mocked client; nothing reaches the broker) ----

def test_alpaca_adapter_builds_day_market_orders_with_our_id():
    client = MagicMock()
    client.submit_order.return_value = SimpleNamespace(id="1", client_order_id="ap-x-AAA-buy", symbol="AAA", side=SimpleNamespace(value="buy"),
                                                       status=SimpleNamespace(value="accepted"), filled_qty="0", filled_avg_price=None)
    order = AlpacaBroker(client).submit(symbol="AAA", side="buy", client_order_id="ap-x-AAA-buy", notional=7000.0)
    request = client.submit_order.call_args.args[0]
    assert (request.symbol, request.notional, request.qty, request.client_order_id) == ("AAA", 7000.0, None, "ap-x-AAA-buy")
    assert request.time_in_force.value == "day" and request.side.value == "buy" and request.type.value == "market"
    assert (order.status, order.filled_qty, order.side) == ("accepted", 0.0, "buy")


def test_alpaca_adapter_filters_orders_by_run_prefix_and_reads_positions_and_assets():
    client = MagicMock()
    mk = lambda coid: SimpleNamespace(id=coid, client_order_id=coid, symbol="AAA", side="buy", status="filled", filled_qty="1", filled_avg_price="10")
    client.get_orders.return_value = [mk(f"ap-{RUN}-AAA-buy"), mk("ap-2026-12-15-openx-B-buy"), mk("manual-1")]
    client.get_all_positions.return_value = [SimpleNamespace(symbol="AAA", qty="2.5")]
    client.get_asset.return_value = SimpleNamespace(tradable=True, fractionable=False, status=SimpleNamespace(value="active"))
    broker = AlpacaBroker(client)
    assert [o.client_order_id for o in broker.orders_for_run(RUN)] == [f"ap-{RUN}-AAA-buy"]
    assert broker.positions() == {"AAA": 2.5}
    info = broker.asset_info("AAA")
    assert (info.tradable, info.fractionable) == (True, False)


# ---- review fixes: broker trouble never loses a fill or crashes the run ----

def test_a_fill_that_lands_during_the_cancel_is_recorded(cfg, log, project):
    approved = approve(cfg, holdings=HELD, exits=(sell("EEE"),))
    broker = FakeBroker(PRICES, behaviour={"EEE": "late_fill"})
    do_submit(approved, broker, log, project, HELD)
    rows = log.read("positions")
    assert [(r["event"], r["qty"]) for r in rows] == [("close", 50.0)]
    assert [r["status"] for r in log.read("orders") if r["event"] == "final"] == ["filled"]


def test_a_cancel_error_still_records_the_partial_fill_and_reports_the_error(cfg, log, project):
    approved = approve(cfg, holdings=HELD, exits=(sell("EEE"),))
    report = do_submit(approved, FakeBroker(PRICES, behaviour={"EEE": "cancel_error"}), log, project, HELD)
    assert [(r["event"], r["qty"]) for r in log.read("positions")] == [("reduce", 25.0)]
    assert any("cancel EEE" in e for e in report.errors)


def test_a_polling_error_does_not_crash_the_run(cfg, log, project):
    approved = approve(cfg, holdings=HELD, exits=(sell("EEE"),), buys=(buy("AAA"),))
    report = do_submit(approved, FakeBroker(PRICES, behaviour={"EEE": "poll_error"}), log, project, HELD)
    assert report.status == "done"
    assert any("poll EEE" in e for e in report.errors)
    assert [r["symbol"] for r in log.read("positions")] == ["AAA"]


def test_a_submit_timeout_that_alpaca_accepted_is_found_and_recorded(cfg, log, project):
    approved = approve(cfg, buys=(buy("AAA"),))
    report = do_submit(approved, FakeBroker(PRICES, behaviour={"AAA": "submit_timeout"}), log, project)
    assert report.errors == ()
    assert [r["symbol"] for r in log.read("positions") if r["event"] == "open"] == ["AAA"]
    assert any(r["event"] == "recovered" for r in log.read("orders"))


def test_drawdown_halt_names_the_positions_it_could_not_sell(cfg, log, project):
    holdings = (holding("EEE"), holding("GGG", qty=30.0))
    acct = AccountState(equity=89_000.0, cash=80_000.0, last_equity=90_000.0, peak_equity=100_000.0, is_paper=True)
    report = do_submit(approve(cfg, account=acct, holdings=holdings), FakeBroker(PRICES, behaviour={"GGG": "reject"}), log, project, holdings)
    assert report.halted and report.unsold == ("GGG",)
    assert "NOT SOLD: GGG" in (project / "data" / "HALT").read_text()
    assert any(r["event"] == "alert" for r in log.read("orders"))


def test_close_rows_carry_the_proposal_and_entry_date_for_trust_updates(cfg, log, project):
    do_submit(approve(cfg, holdings=HELD, exits=(sell("EEE"),)), FakeBroker(PRICES), log, project, HELD)
    row = log.read("positions")[0]
    assert (row["proposal_id"], row["entry_date"], row["sector"]) == ("p-EEE", "2026-12-14", "Health Care")


def test_alpaca_adapter_looks_orders_up_by_client_id():
    client = MagicMock()
    client.get_order_by_client_id.return_value = SimpleNamespace(id="9", client_order_id="ap-x", symbol="AAA", side="buy",
                                                                 status="filled", filled_qty="2", filled_avg_price="5")
    assert AlpacaBroker(client).get_order_by_client_id("ap-x").filled_qty == 2.0
