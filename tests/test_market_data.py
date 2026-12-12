"""market_data.py: quotes from Alpaca snapshots (IEX feed) and the daily-bar changes the proposer needs."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from autopilot.market_data import five_day_changes, parse_snapshots, stats_for


def snap(latest=105.0, prior=100.0, today_open=101.0):
    return SimpleNamespace(latest_trade=SimpleNamespace(price=latest) if latest is not None else None,
                           previous_daily_bar=SimpleNamespace(close=prior) if prior is not None else None,
                           daily_bar=SimpleNamespace(open=today_open))


def test_quotes_come_from_the_latest_trade_and_the_previous_daily_close():
    quotes = parse_snapshots({"AAA": snap(), "BBB": snap(latest=None), "CCC": snap(prior=None)})
    assert (quotes["AAA"].latest, quotes["AAA"].prior_close) == (105.0, 100.0)
    assert (quotes["BBB"].latest, quotes["BBB"].prior_close) == (None, 100.0)
    assert (quotes["CCC"].latest, quotes["CCC"].prior_close) == (105.0, None)


def test_stats_day_change_and_missing_prices():
    quotes = parse_snapshots({"AAA": snap()})
    stats = stats_for("AAA", quotes, {"AAA": 3.2})
    assert stats == pytest.approx({"prior_close": 100.0, "latest": 105.0, "day_change_pct": 5.0, "five_day_change_pct": 3.2})
    assert stats_for("ZZZ", quotes, {}) == {"prior_close": None, "latest": None, "day_change_pct": None, "five_day_change_pct": None}


def test_five_day_change_uses_the_close_five_trading_days_back():
    bars = {"AAA": [SimpleNamespace(close=c) for c in (90.0, 92.0, 95.0, 96.0, 99.0, 100.0)],
            "BBB": [SimpleNamespace(close=10.0)]}
    changes = five_day_changes(bars, {"AAA": 110.0, "BBB": 11.0})
    assert changes["AAA"] == pytest.approx((110.0 / 90.0 - 1) * 100)
    assert "BBB" not in changes                                   # not enough history
