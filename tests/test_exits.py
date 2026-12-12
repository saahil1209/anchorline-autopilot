"""SPEC §6: exits, including the 3-day limit for entries on every pilot day and the Fri 18 Dec flatten."""
import pytest

from autopilot.config import base_conditions, load_config
from autopilot.exits import plan_exits
from autopilot.sizing import size_buy
from s4_helpers import CALENDAR, FRI, MON, THU, TUE, WED, holding, quote


@pytest.fixture
def cfg(project):
    return load_config(project)


def exits(cfg, holdings, *, job="close", today=MON, quotes=None, conditions=None, equity=100_000.0, bad_news=frozenset(), whole=frozenset()):
    quotes = {h.symbol: quote() for h in holdings} if quotes is None else quotes
    cond = conditions or base_conditions(cfg.pilot)
    return plan_exits(holdings, quotes, cond, cfg.pilot, job=job, today=today, trading_days=CALENDAR, equity=equity,
                      bad_news=bad_news, whole_share_symbols=whole)


def rules(result):
    return {o.symbol: o.rule for o in result}


@pytest.mark.parametrize("entry,today,job,expected", [
    (MON, WED, "close", None),               # 2 trading days held
    (MON, THU, "open", None),                # day 3, but only the close run sells
    (MON, THU, "midday", None),
    (MON, THU, "close", "max_hold"),         # day 3 close run
    (MON, FRI, "open", "max_hold"),          # missed the Thu close: sells at the next run
    (TUE, THU, "close", None),
    (TUE, FRI, "open", None),
    (TUE, FRI, "close", "end_of_pilot"),     # day 3 and the last day
    (WED, FRI, "midday", None),
    (WED, FRI, "close", "end_of_pilot"),
    (THU, FRI, "close", "end_of_pilot"),
    (FRI, FRI, "midday", None),
    (FRI, FRI, "close", "end_of_pilot"),
])
def test_three_day_limit_and_friday_flatten(cfg, entry, today, job, expected):
    h = holding(entry_date=entry)
    result = exits(cfg, (h,), job=job, today=today)
    assert rules(result).get("EEE") == expected
    if expected:
        assert result[0].qty == h.qty and result[0].side == "sell"


def test_every_holding_is_sold_by_the_friday_close_run(cfg):
    holdings = tuple(holding(symbol=s, entry_date=d) for s, d in zip(("EEE", "FFF", "GGG", "HHH", "JJJ"), (MON, TUE, WED, THU, FRI)))
    assert {o.symbol for o in exits(cfg, holdings, job="close", today=FRI)} == {h.symbol for h in holdings}


def test_tighter_emailed_max_hold_is_followed(cfg):
    cond = base_conditions(cfg.pilot).model_copy(update={"max_hold_days": 2})
    assert rules(exits(cfg, (holding(entry_date=MON),), today=WED, conditions=cond)) == {"EEE": "max_hold"}


@pytest.mark.parametrize("latest,expected", [(95.0, "stop_loss"), (95.01, None), (90.0, "stop_loss"), (110.0, "take_profit"), (109.99, None)])
def test_stop_loss_and_take_profit(cfg, latest, expected):
    result = exits(cfg, (holding(entry=100.0, qty=10),), job="midday", today=TUE, quotes={"EEE": quote(latest=latest)})
    assert rules(result).get("EEE") == expected


def test_missing_quote_skips_price_rules_but_not_the_time_limit(cfg):
    assert exits(cfg, (holding(),), job="midday", today=TUE, quotes={}) == ()
    assert rules(exits(cfg, (holding(entry_date=MON),), job="close", today=THU, quotes={})) == {"EEE": "max_hold"}


def test_bad_news_and_conditions_exits(cfg):
    base = base_conditions(cfg.pilot)
    h = (holding(),)
    assert rules(exits(cfg, h, job="open", today=TUE, bad_news=frozenset({"EEE"}))) == {"EEE": "bad_news"}
    assert rules(exits(cfg, h, job="open", today=TUE, conditions=base.model_copy(update={"blocked_symbols": frozenset({"EEE"})}))) == {"EEE": "blocked"}
    assert rules(exits(cfg, h, job="open", today=TUE, conditions=base.model_copy(update={"blocked_sectors": frozenset({"Health Care"})}))) == {"EEE": "blocked"}
    assert rules(exits(cfg, h, job="open", today=TUE, conditions=base.model_copy(update={"allowed_sectors": frozenset({"Energy"})}))) == {"EEE": "blocked"}
    assert rules(exits(cfg, h, job="open", today=TUE, conditions=base.model_copy(update={"close_all_now": True}))) == {"EEE": "close_all"}


def test_trim_sells_back_to_nine_and_a_half_percent(cfg):
    result = exits(cfg, (holding(qty=120.0, entry=100.0),), job="midday", today=TUE, quotes={"EEE": quote(latest=100.0)})
    assert rules(result) == {"EEE": "trim"}
    remaining = 120.0 - result[0].qty
    assert remaining * 100.0 / 100_000.0 == pytest.approx(0.095, abs=1e-6)


def test_trim_rounds_up_to_whole_shares_when_not_fractionable(cfg):
    result = exits(cfg, (holding(symbol="WHL", qty=12.0, entry=1000.0),), job="midday", today=TUE,
                   quotes={"WHL": quote(latest=1001.0)}, whole=frozenset({"WHL"}))
    assert result[0].qty == 3.0          # 12 * 1001 = 12.0% -> keep 9 shares = 9.0%


def test_no_trim_at_exactly_the_cap(cfg):
    assert exits(cfg, (holding(qty=100.0),), job="midday", today=TUE) == ()


def test_trim_follows_a_tighter_emailed_cap(cfg):
    cond = base_conditions(cfg.pilot).model_copy(update={"max_weight": 0.05})
    result = exits(cfg, (holding(qty=70.0),), job="midday", today=TUE, conditions=cond)
    assert (70.0 - result[0].qty) * 100.0 / 100_000.0 == pytest.approx(0.0475, abs=1e-6)


@pytest.mark.parametrize("score,max_weight,expected", [(0.60, None, 7000.0), (0.80, None, 9000.0), (0.95, None, 9000.0), (0.95, 0.05, 5000.0), (0.6, 0.06, 6000.0)])
def test_sizing(cfg, score, max_weight, expected):
    cond = base_conditions(cfg.pilot)
    if max_weight:
        cond = cond.model_copy(update={"max_weight": max_weight})
    assert size_buy(score, cond, cfg.pilot.sizing, 100_000.0) == expected
