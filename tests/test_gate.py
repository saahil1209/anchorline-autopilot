"""SPEC §7: one pass and one fail case for every gate check, in order."""
from dataclasses import replace
from datetime import date

import pytest

from autopilot.config import base_conditions, load_config
from autopilot.risk.gate import ApprovedOrders, evaluate, is_issued
from autopilot.state import AccountState, AssetInfo
from s4_helpers import CITES, FRI, MON, TUE, buy, gate_input, holding, quote, sell


@pytest.fixture
def cfg(project):
    return load_config(project)


def run_gate(cfg, **overrides):
    return evaluate(gate_input(cfg, **overrides), cfg.pilot)


def approved_symbols(result, side):
    return [o.symbol for o in getattr(result.approved, f"{side}s")]


def rejected_checks(result):
    return {(r.symbol, r.side): r.check for r in result.rejected}


def account(**kw):
    base = dict(equity=100_000.0, cash=100_000.0, last_equity=100_000.0, peak_equity=100_000.0, is_paper=True)
    return AccountState(**{**base, **kw})


HELD = (holding("EEE", qty=50.0),)


def test_a_clean_run_approves_the_sell_and_the_buy(cfg):
    result = run_gate(cfg, holdings=HELD, exits=(sell("EEE"),), buys=(buy("AAA"),))
    assert result.mode == "normal"
    assert approved_symbols(result, "sell") == ["EEE"] and approved_symbols(result, "buy") == ["AAA"]
    assert result.rejected == ()
    assert isinstance(result.approved, ApprovedOrders) and is_issued(result.approved)
    assert result.approved.run_id == "2026-12-15-open"


# ---- run-level checks 1 to 4 stop every order ----

@pytest.mark.parametrize("check,overrides", [
    (1, {"halted": True}),
    (2, {"account": account(is_paper=False)}),
    (3, {"market_open": False}),
    (3, {"in_window": False}),
    (4, {"run_has_orders": True}),
])
def test_run_level_failures_stop_all_orders_including_exits(cfg, check, overrides):
    result = run_gate(cfg, holdings=HELD, exits=(sell("EEE"),), buys=(buy("AAA"),), **overrides)
    assert result.mode == "blocked"
    assert result.approved.sells == () and result.approved.buys == ()
    assert set(rejected_checks(result).values()) == {check}


# ---- checks 5, 7, 8: exits only ----

@pytest.mark.parametrize("check,overrides", [
    (5, {"reconciled": False}),
    (7, {"account": account(equity=96_900.0, last_equity=100_000.0, peak_equity=100_000.0)}),
    (8, {"conditions": None}),
    (8, {"conditions": "pause"}),
])
def test_exits_only_keeps_sells_and_drops_buys(cfg, check, overrides):
    if overrides.get("conditions") == "pause":
        overrides["conditions"] = base_conditions(cfg.pilot).model_copy(update={"pause_new_buys": True})
    result = run_gate(cfg, holdings=HELD, exits=(sell("EEE"),), buys=(buy("AAA"),), **overrides)
    assert result.mode == "exits_only"
    assert approved_symbols(result, "sell") == ["EEE"]
    assert approved_symbols(result, "buy") == []
    assert rejected_checks(result) == {("AAA", "buy"): check}


def test_daily_loss_just_inside_the_limit_still_buys(cfg):
    result = run_gate(cfg, account=account(equity=97_100.0, cash=97_100.0, last_equity=100_000.0), buys=(buy("AAA"),))
    assert approved_symbols(result, "buy") == ["AAA"]


# ---- check 6: drawdown sells everything and asks for HALT ----

def test_drawdown_breach_sells_everything_and_creates_halt(cfg):
    holdings = (holding("EEE"), holding("GGG", qty=30.0))
    result = run_gate(cfg, holdings=holdings, exits=(), buys=(buy("AAA"),), account=account(equity=89_000.0, cash=50_000.0, peak_equity=100_000.0))
    assert result.mode == "drawdown_halt"
    assert result.approved.create_halt is True
    assert sorted(approved_symbols(result, "sell")) == ["EEE", "GGG"]
    assert {o.rule for o in result.approved.sells} == {"drawdown_halt"}
    assert [o.qty for o in result.approved.sells] == [50.0, 30.0]
    assert rejected_checks(result) == {("AAA", "buy"): 6}


def test_drawdown_within_the_limit_trades_normally(cfg):
    result = run_gate(cfg, account=account(equity=91_000.0, cash=91_000.0, last_equity=91_000.0, peak_equity=100_000.0), buys=(buy("AAA"),))
    assert result.mode == "normal" and result.approved.create_halt is False
    assert approved_symbols(result, "buy") == ["AAA"]


# ---- check 9: universe, tradable, not blocked ----

@pytest.mark.parametrize("symbol,overrides", [
    ("ZZZ", {}),                                                                   # not in the universe
    ("SPY", {}),                                                                   # the benchmark is never bought
    ("AAA", {"assets": {"AAA": AssetInfo(tradable=False, fractionable=True)}}),
    ("AAA", {"assets": {}}),                                                       # Alpaca has no record
    ("AAA", {"conditions": "blocked_symbol"}),
    ("AAA", {"conditions": "blocked_sector"}),
    ("AAA", {"conditions": "allowed_other"}),
])
def test_check_9_universe_tradable_and_conditions(cfg, symbol, overrides):
    base = base_conditions(cfg.pilot)
    variants = {
        "blocked_symbol": base.model_copy(update={"blocked_symbols": frozenset({"AAA"})}),
        "blocked_sector": base.model_copy(update={"blocked_sectors": frozenset({"Information Technology"})}),
        "allowed_other": base.model_copy(update={"allowed_sectors": frozenset({"Energy"})}),
    }
    if "conditions" in overrides:
        overrides["conditions"] = variants[overrides["conditions"]]
    quotes = {symbol: quote()}
    result = run_gate(cfg, buys=(buy(symbol),), quotes=quotes, **overrides)
    assert rejected_checks(result) == {(symbol, "buy"): 9}


def test_check_9_allowed_sector_passes(cfg):
    cond = base_conditions(cfg.pilot).model_copy(update={"allowed_sectors": frozenset({"Information Technology"})})
    assert approved_symbols(run_gate(cfg, buys=(buy("AAA"),), conditions=cond), "buy") == ["AAA"]


# ---- check 10: cash only, with the floor ----

def test_check_10_cash_floor_rejects_a_buy_that_would_dip_into_it(cfg):
    result = run_gate(cfg, account=account(cash=11_000.0), buys=(buy("AAA", notional=7000.0),))
    assert rejected_checks(result) == {("AAA", "buy"): 10}     # 11,000 - 5,000 floor = 6,000 < 7,000


def test_check_10_sell_proceeds_count_toward_cash(cfg):
    result = run_gate(cfg, account=account(cash=11_000.0), holdings=HELD, exits=(sell("EEE"),), buys=(buy("AAA", notional=7000.0),))
    assert approved_symbols(result, "buy") == ["AAA"]           # 6,000 + 50 x 100 = 11,000
    assert result.approved.cash_available == pytest.approx(6_000.0)


def test_check_10_second_buy_rejected_when_cash_runs_out(cfg):
    result = run_gate(cfg, account=account(cash=20_000.0), buys=(buy("AAA", 0.9, 9000.0), buy("BBB", 0.7, 7000.0)))
    assert approved_symbols(result, "buy") == ["AAA"]
    assert rejected_checks(result) == {("BBB", "buy"): 10}


# ---- check 11: 10% cap at the latest price ----

def test_check_11_rejects_a_buy_above_the_cap(cfg):
    assert rejected_checks(run_gate(cfg, buys=(buy("AAA", notional=10_500.0),))) == {("AAA", "buy"): 11}


def test_check_11_allows_exactly_the_cap(cfg):
    assert approved_symbols(run_gate(cfg, buys=(buy("AAA", notional=10_000.0),)), "buy") == ["AAA"]


def test_check_11_whole_share_buy_that_cannot_afford_one_share(cfg):
    result = run_gate(cfg, buys=(buy("WHL", notional=7000.0),), quotes={"WHL": quote(latest=8000.0, prior=8000.0)})
    assert rejected_checks(result) == {("WHL", "buy"): 11}


def test_whole_share_buys_round_down_and_fractional_buys_use_dollars(cfg):
    result = run_gate(cfg, buys=(buy("WHL", 0.9, 7000.0), buy("AAA", 0.8, 7000.0)), quotes={"WHL": quote(latest=300.0, prior=300.0), "AAA": quote()})
    orders = {o.symbol: o for o in result.approved.buys}
    assert (orders["WHL"].qty, orders["WHL"].notional) == (23.0, None)
    assert (orders["AAA"].qty, orders["AAA"].notional) == (None, 7000.0)


# ---- check 12: position and sector counts ----

def test_check_12_open_position_limit(cfg):
    cond = base_conditions(cfg.pilot).model_copy(update={"max_open_positions": 1})
    result = run_gate(cfg, conditions=cond, holdings=HELD, buys=(buy("AAA"),))
    assert rejected_checks(result) == {("AAA", "buy"): 12}


def test_check_12_a_sell_in_the_same_run_frees_the_slot(cfg):
    cond = base_conditions(cfg.pilot).model_copy(update={"max_open_positions": 1})
    result = run_gate(cfg, conditions=cond, holdings=HELD, exits=(sell("EEE"),), buys=(buy("AAA"),))
    assert approved_symbols(result, "buy") == ["AAA"]


def test_check_12_sector_limit(cfg):
    holdings = tuple(holding(s, qty=10.0) for s in ("BBB", "CCC", "DDD"))
    result = run_gate(cfg, holdings=holdings, buys=(buy("AAA"), buy("EEE", 0.6)))
    assert rejected_checks(result) == {("AAA", "buy"): 12}
    assert approved_symbols(result, "buy") == ["EEE"]


# ---- check 13: a verified news link ----

@pytest.mark.parametrize("candidate", [
    buy("AAA", cites=()),
    buy("AAA", proposal_id=""),
    buy("AAA", cites=(("prnewswire", "http://insecure.example.com/x"),)),
    buy("AAA", cites=(("prnewswire", ""),)),
])
def test_check_13_buy_without_a_verified_link_is_rejected(cfg, candidate):
    assert rejected_checks(run_gate(cfg, buys=(candidate,))) == {("AAA", "buy"): 13}


def test_check_13_buy_with_a_verified_link_passes(cfg):
    result = run_gate(cfg, buys=(buy("AAA", cites=CITES),))
    assert result.approved.buys[0].citations == CITES


# ---- check 14: price sanity and chase ----

@pytest.mark.parametrize("q", [None, quote(latest=None), quote(prior=None), quote(latest=130.0, prior=100.0), quote(latest=70.0, prior=100.0), quote(latest=110.5, prior=100.0)])
def test_check_14_price_sanity_and_chase(cfg, q):
    quotes = {} if q is None else {"AAA": q}
    assert rejected_checks(run_gate(cfg, buys=(buy("AAA"),), quotes=quotes)) == {("AAA", "buy"): 14}


def test_check_14_up_to_the_chase_limit_passes_and_a_bad_quote_never_blocks_exits(cfg):
    assert approved_symbols(run_gate(cfg, buys=(buy("AAA"),), quotes={"AAA": quote(latest=110.0, prior=100.0)}), "buy") == ["AAA"]
    result = run_gate(cfg, holdings=HELD, exits=(sell("EEE"),), quotes={})
    assert approved_symbols(result, "sell") == ["EEE"]


# ---- check 15: no buy of a held or just-sold symbol ----

def test_check_15_rejects_a_held_symbol(cfg):
    assert rejected_checks(run_gate(cfg, holdings=HELD, buys=(buy("EEE"),))) == {("EEE", "buy"): 15}


def test_check_15_rejects_a_symbol_sold_in_this_run_or_earlier_today(cfg):
    assert rejected_checks(run_gate(cfg, holdings=HELD, exits=(sell("EEE"),), buys=(buy("EEE"),))) == {("EEE", "buy"): 15}
    assert rejected_checks(run_gate(cfg, last_sold={"AAA": TUE}, buys=(buy("AAA"),))) == {("AAA", "buy"): 15}


def test_check_15_allows_a_symbol_sold_on_an_earlier_day(cfg):
    assert approved_symbols(run_gate(cfg, last_sold={"AAA": MON}, buys=(buy("AAA"),)), "buy") == ["AAA"]


# ---- check 16: sells only for what we hold ----

@pytest.mark.parametrize("order", [sell("EEE", qty=50.5), sell("GGG", qty=1.0), sell("EEE", qty=0.0)])
def test_check_16_rejects_sells_we_cannot_cover(cfg, order):
    assert rejected_checks(run_gate(cfg, holdings=HELD, exits=(order,))) == {(order.symbol, "sell"): 16}


def test_check_16_rejects_a_duplicate_sell(cfg):
    result = run_gate(cfg, holdings=HELD, exits=(sell("EEE", 20.0, "trim"), sell("EEE", 50.0)))
    assert len(result.approved.sells) == 1 and rejected_checks(result) == {("EEE", "sell"): 16}


# ---- check 17: order counts ----

def test_check_17_new_buys_per_run(cfg):
    candidates = tuple(buy(s, 0.9 - i / 100, 7000.0) for i, s in enumerate(("AAA", "EEE", "GGG", "FFF", "HHH")))
    result = run_gate(cfg, buys=candidates)
    assert len(result.approved.buys) == 4
    assert rejected_checks(result) == {("HHH", "buy"): 17}


def test_check_17_new_buys_per_day(cfg):
    result = run_gate(cfg, buys_today=7, buys=(buy("AAA", 0.9), buy("EEE", 0.8)))
    assert approved_symbols(result, "buy") == ["AAA"]
    assert rejected_checks(result) == {("EEE", "buy"): 17}


def test_check_17_orders_per_run(cfg):
    pilot = cfg.pilot.model_copy(update={"risk": cfg.pilot.risk.model_copy(update={"max_orders_per_run": 1})})
    result = evaluate(gate_input(cfg, holdings=HELD, exits=(sell("EEE"),), buys=(buy("AAA"),)), pilot)
    assert approved_symbols(result, "sell") == ["EEE"]
    assert rejected_checks(result) == {("AAA", "buy"): 17}


# ---- ordering, sizing output and the approved object ----

def test_buys_are_ranked_by_score_then_symbol(cfg):
    result = run_gate(cfg, buys=(buy("GGG", 0.7), buy("EEE", 0.9), buy("AAA", 0.7)))
    assert approved_symbols(result, "buy") == ["EEE", "AAA", "GGG"]


def test_buy_carries_its_sell_by_date_capped_at_the_pilot_end(cfg):
    assert run_gate(cfg, today=MON, buys=(buy("AAA"),)).approved.buys[0].sell_by == date(2026, 12, 17)
    assert run_gate(cfg, today=FRI, buys=(buy("AAA"),)).approved.buys[0].sell_by == FRI


def test_approved_orders_cannot_be_made_outside_the_gate(cfg):
    with pytest.raises(TypeError):
        ApprovedOrders(run_id="x", sells=(), buys=(), cash_available=0.0, create_halt=False, mode="normal")
    copy = replace(run_gate(cfg, buys=(buy("AAA"),)).approved)
    assert not is_issued(copy)


def test_a_trim_that_sells_the_whole_holding_frees_its_slot(cfg):
    cond = base_conditions(cfg.pilot).model_copy(update={"max_open_positions": 1})
    result = run_gate(cfg, conditions=cond, holdings=HELD, exits=(sell("EEE", 50.0, "trim"),), buys=(buy("AAA"),))
    assert approved_symbols(result, "buy") == ["AAA"]


def test_close_all_now_sells_everything_and_buys_nothing(cfg):
    cond = base_conditions(cfg.pilot).model_copy(update={"close_all_now": True})
    result = evaluate(gate_input(cfg, conditions=cond, holdings=(holding(),), exits=(sell(rule="close_all"),), buys=(buy(),)), cfg.pilot)
    assert result.mode == "exits_only" and [o.symbol for o in result.approved.sells] == ["EEE"] and result.approved.buys == ()
