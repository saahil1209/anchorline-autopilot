"""trust.py: pure functions. Golden numbers: a = prior x 6, b = (1 - prior) x 6."""
import pytest

from autopilot.config import load_config
from autopilot.trust import (
    TradeOutcome, apply_outcome, counts_from_rows, is_win, reason_allowed, trust_score, trust_table, update_rows,
)


def test_untouched_sources_equal_their_priors():
    assert trust_score(0.80, 6, 0, 0) == pytest.approx(0.80)
    assert trust_score(0.60, 6, 0, 0) == pytest.approx(0.60)


@pytest.mark.parametrize("prior,wins,losses,expected", [
    (0.80, 1, 0, 5.8 / 7), (0.80, 0, 1, 4.8 / 7), (0.70, 1, 0, 5.2 / 7), (0.70, 0, 1, 4.2 / 7),
    (0.60, 1, 0, 4.6 / 7), (0.60, 0, 1, 3.6 / 7), (0.80, 3, 2, (4.8 + 3) / 11), (0.60, 0, 5, 3.6 / 11),
])
def test_golden_scores(prior, wins, losses, expected):
    assert trust_score(prior, 6, wins, losses) == pytest.approx(expected)


def test_a_win_means_beating_spy_over_the_same_hold():
    assert is_win(TradeOutcome(trade_id="t", symbol="AAA", return_pct=2.0, spy_return_pct=1.0, sources=("prnewswire",))) is True
    assert is_win(TradeOutcome("t", "AAA", 1.0, 1.0, ("prnewswire",))) is False          # a tie is not a win
    assert is_win(TradeOutcome("t", "AAA", -0.5, -2.0, ("prnewswire",))) is True         # lost less than the market
    assert is_win(TradeOutcome("t", "AAA", 3.0, 3.5, ("prnewswire",))) is False


def test_a_single_source_win_updates_only_that_source():
    outcome = TradeOutcome("t1", "AAA", 4.0, 1.0, ("sec_filings",))
    counts = apply_outcome({}, outcome)
    assert counts == {"sec_filings": (1, 0)}
    assert trust_score(0.80, 6, *counts["sec_filings"]) == pytest.approx(5.8 / 7)


def test_a_multi_source_trade_updates_every_cited_source_once():
    outcome = TradeOutcome("t2", "BBB", -3.0, 0.5, ("prnewswire", "alpaca_news", "prnewswire"))
    counts = apply_outcome({"alpaca_news": (2, 0)}, outcome)
    assert counts == {"alpaca_news": (2, 1), "prnewswire": (0, 1)}


def test_apply_outcome_does_not_modify_its_input():
    before = {"prnewswire": (1, 1)}
    apply_outcome(before, TradeOutcome("t", "AAA", 1.0, 0.0, ("prnewswire",)))
    assert before == {"prnewswire": (1, 1)}


def test_update_rows_are_loggable_and_replay_to_the_same_counts():
    outcome = TradeOutcome("t3", "CCC", 2.5, 0.5, ("sec_filings", "alpaca_news"))
    rows = update_rows(outcome, run_id="2026-12-15-mark")
    assert {r["source"] for r in rows} == {"sec_filings", "alpaca_news"}
    assert all(r["trade_id"] == "t3" and r["win"] is True and r["run_id"] == "2026-12-15-mark" and r["symbol"] == "CCC" for r in rows)
    assert counts_from_rows(rows) == {"sec_filings": (1, 0), "alpaca_news": (1, 0)}
    assert counts_from_rows(rows + update_rows(TradeOutcome("t4", "AAA", -1.0, 0.0, ("alpaca_news",)), run_id="x")) == \
        {"sec_filings": (1, 0), "alpaca_news": (1, 1)}


def test_trust_table_uses_the_priors_from_sources_yaml_and_skips_context_only_sources(project):
    cfg = load_config(project)
    table = trust_table(cfg.sources, {"prnewswire": (1, 0)}, cfg.pilot.trust.prior_strength)
    assert set(table) == {"sec_filings", "prnewswire", "alpaca_news"}
    assert table["sec_filings"] == pytest.approx(0.80) and table["prnewswire"] == pytest.approx(5.2 / 7)


@pytest.mark.parametrize("cited,expected", [
    (("alpaca_news",), False),                       # 0.30 after five losses: below the 0.35 floor, sole source
    (("alpaca_news", "prnewswire"), True),           # a second source rescues it
    (("alpaca_news", "alpaca_news"), False),         # the same source twice is still one source
    (("sec_filings",), True),
    ((), False),
    (("macro",), False),                             # context only, no trust entry
])
def test_the_sole_source_floor(project, cited, expected):
    cfg = load_config(project)
    table = trust_table(cfg.sources, {"alpaca_news": (0, 5)}, cfg.pilot.trust.prior_strength)
    assert table["alpaca_news"] < 0.35
    assert reason_allowed(cited, table, cfg.pilot.trust.sole_source_floor) is expected


def test_exactly_at_the_floor_is_allowed():
    assert reason_allowed(("a",), {"a": 0.35}, 0.35) is True
