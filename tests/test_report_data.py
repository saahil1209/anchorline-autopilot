"""SPEC §10 sections, assembled from the logs by code only."""
from datetime import date

import pytest

from autopilot.halt import create_halt
from autopilot.report_data import build_report_data
from report_helpers import AS_OF, LAST_REPORT, URL_A, URL_E, make_pilot


@pytest.fixture
def world(project):
    cfg, d = make_pilot(project)
    return cfg, d, build_report_data(cfg, d, as_of=AS_OF)


def test_numbers_come_from_the_equity_log(world):
    _, _, r = world
    n = r.numbers
    assert n.equity == 100400.0 and round(n.change_since_report, 2) == 350.0         # last equity before the previous report: 100050
    assert round(n.total_return_pct, 2) == 0.40 and round(n.spy_return_pct, 2) == 0.50 and round(n.vs_spy_pts, 2) == -0.10
    assert (n.completed_trades, n.target_trades) == (1, 20) and round(n.cash_pct, 2) == round(93300 / 100400 * 100, 2)


def test_trades_since_the_last_report_carry_reason_headline_link_and_rule(world):
    _, _, r = world
    by = {(t.side, t.symbol): t for t in r.trades_since}
    buy, sell = by[("buy", "EEE")], by[("sell", "AAA")]
    assert buy.reason == "regulatory approval" and buy.headline == "Echo Health wins FDA approval" and buy.url == URL_E and buy.source == "alpaca_news"
    assert round(buy.amount, 2) == 2000.0 and buy.price == 100.0 and buy.time_ist.endswith("IST")
    assert sell.rule == "take_profit" and sell.price == 106.0 and ("buy", "AAA") not in by       # Monday's buys are before the window
    assert ("buy", "BBB") not in by


def test_earlier_trades_closed_and_open(world):
    _, _, r = world
    c = r.closed[0]
    assert (c.symbol, c.pnl_usd, c.pnl_pct, c.spy_pct, c.rule) == ("AAA", 300.0, 6.0, 0.5, "take_profit")
    opens = {p.symbol: p for p in r.open_positions}
    assert set(opens) == {"BBB", "EEE"}
    assert opens["BBB"].days_held == 2 and opens["BBB"].pnl_pct == -2.0 and opens["BBB"].sell_by == date(2026, 12, 16)
    assert opens["EEE"].pnl_pct == 1.0 and opens["BBB"].headline == "Beta Corp files 8-K: new contract"


def test_a_day_with_buys_has_no_quiet_explanation(world):
    assert world[2].quiet is None


def test_a_quiet_day_explains_why_with_the_top_three_candidates(project):
    cfg, d = make_pilot(project, quiet=True)
    r = build_report_data(cfg, d, as_of=AS_OF)
    assert r.quiet is not None and r.quiet.items_reviewed >= 1 and r.quiet.symbols_considered == 4
    top = [c.symbol for c in r.quiet.top]
    assert top == ["FFF", "CCC", "DDD"] and r.quiet.top[0].why.startswith("chase")


def test_sources_show_current_trust_and_change_from_closed_trades(world):
    _, _, r = world
    t = {s.source: s for s in r.sources}
    assert round(t["prnewswire"].trust, 3) == round((0.7 * 6 + 1) / 7, 3) and t["prnewswire"].change > 0 and t["prnewswire"].wins == 1
    assert t["sec_filings"].change == 0 and "macro" not in t


def test_conditions_changes_and_ignored_emails_without_senders(world):
    _, _, r = world
    c = r.conditions
    assert c.in_force["max_weight"] == 0.08 and c.restrictions == ("avoid banks",)
    assert len(c.changes) == 1 and c.changes[0].startswith("max_weight") and c.ignored == {"example.com": 2}
    assert "stranger" not in repr(r) and "SECRET-SUBJECT" not in repr(r)


def test_next_session_lists_positions_due(world):
    _, _, r = world
    assert [p.symbol for p in r.due_next] == ["BBB"]                                         # sell_by 16 Dec is today's session


def test_run_health_and_cost(world):
    _, _, r = world
    h = r.health
    assert [x.job for x in h.runs] == ["open", "close", "mark"] and h.errors == ()
    assert round(h.cost_yesterday, 4) == 0.0123 and round(h.cost_total, 4) == 0.0223 and h.missed == ("midday",) 


def test_alerts_collect_errors_halt_missed_runs_and_ignored_mail(project):
    cfg, d = make_pilot(project, extra_alert=True)
    create_halt(d, "drawdown")
    r = build_report_data(cfg, d, as_of=AS_OF)
    text = " | ".join(r.alerts)
    assert "midday" in text and "boom" in text and "HALT" in text and "2 email" in text and "example.com" in text
    assert r.halted == "drawdown"


def test_the_window_starts_at_the_previous_report(world):
    assert world[2].since == LAST_REPORT


def test_first_report_covers_everything_since_the_pilot_started(project):
    cfg, d = make_pilot(project)
    (d / "runs.jsonl").write_text("")
    r = build_report_data(cfg, d, as_of=AS_OF)
    assert {(t.side, t.symbol) for t in r.trades_since} >= {("buy", "AAA"), ("buy", "BBB")}


def test_every_displayed_number_is_known_to_the_guard(world):
    nums = world[2].known_numbers()
    assert 100400.0 in nums and 20 in nums and 6.0 in nums
