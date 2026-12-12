from autopilot.trading import load_universe, peak_equity


def test_universe_reads_symbol_and_sector_and_missing_file_is_empty(tmp_path):
    path = tmp_path / "u.csv"
    path.write_text("symbol,name,gics_sector,cik,source,date\nAAPL,Apple,Information Technology,320193,x,2026-12-12\n")
    assert load_universe(path) == {"AAPL": "Information Technology"}
    assert load_universe(tmp_path / "missing.csv") == {}


def test_peak_equity_is_the_highest_of_start_history_and_now():
    assert peak_equity([{"equity": 101_000}, {"equity": 99_000}], 100_000, 98_000) == 101_000
    assert peak_equity([], 100_000, 102_000) == 102_000


from types import SimpleNamespace

from autopilot.state import AssetInfo
from autopilot.trading import buys_today, whole_share_symbols


def test_buys_today_counts_only_todays_submitted_buys():
    rows = [{"event": "submitted", "side": "buy", "run_id": "2026-12-15-open"},
            {"event": "submitted", "side": "buy", "run_id": "2026-12-15-midday"},
            {"event": "submitted", "side": "sell", "run_id": "2026-12-15-open"},
            {"event": "final", "side": "buy", "run_id": "2026-12-15-open"},
            {"event": "submitted", "side": "buy", "run_id": "2026-12-14-open"}]
    assert buys_today(rows, "2026-12-15") == 2


def test_whole_share_symbols_come_from_alpaca_asset_info():
    broker = SimpleNamespace(asset_info=lambda s: AssetInfo(tradable=True, fractionable=s != "BRK.A"))
    assert whole_share_symbols(broker, ["AAPL", "BRK.A"]) == frozenset({"BRK.A"})


def test_universe_rows_carry_the_cik_and_tolerate_a_missing_one(tmp_path):
    from autopilot.trading import UniverseRow, load_universe_rows
    path = tmp_path / "u.csv"
    path.write_text("symbol,name,gics_sector,cik,source,date\nAAPL,Apple,Information Technology,320193,x,d\nNEW,New,Energy,,x,d\n")
    assert load_universe_rows(path) == (UniverseRow("AAPL", "Information Technology", 320193, "Apple"), UniverseRow("NEW", "Energy", None, "New"))
