"""Shared fixtures for S4: a small universe, a trading calendar, and a GateInput builder."""
from dataclasses import replace
from datetime import date, timedelta

from autopilot.config import base_conditions
from autopilot.state import AccountState, AssetInfo, BuyCandidate, Holding, OrderIntent, Quote
from autopilot.risk.gate import GateInput

IT, HC, EN = "Information Technology", "Health Care", "Energy"
UNIVERSE = {"AAA": IT, "BBB": IT, "CCC": IT, "DDD": IT, "EEE": HC, "FFF": HC, "GGG": EN, "HHH": EN, "III": EN, "JJJ": HC,
            "KKK": EN, "LLL": HC, "MMM": IT, "NNN": HC, "WHL": EN}


def _weekdays(start, end):
    days, d = [], start
    while d <= end:
        if d.weekday() < 5:
            days.append(d)
        d += timedelta(days=1)
    return tuple(days)


CALENDAR = _weekdays(date(2026, 12, 1), date(2026, 12, 31))
MON, TUE, WED, THU, FRI = (date(2026, 12, d) for d in (14, 15, 16, 17, 18))
CITES = (("sec_filings", "https://www.sec.gov/Archives/edgar/data/1/x.htm"),)


def quote(latest=100.0, prior=100.0):
    return Quote(latest=latest, prior_close=prior)


def holding(symbol="EEE", qty=50.0, entry=100.0, entry_date=MON, sector=None):
    return Holding(symbol=symbol, sector=sector or UNIVERSE[symbol], qty=qty, entry_price=entry, entry_date=entry_date, proposal_id=f"p-{symbol}")


def buy(symbol="AAA", score=0.7, notional=7000.0, cites=CITES, proposal_id=None):
    return BuyCandidate(proposal_id=f"p-{symbol}" if proposal_id is None else proposal_id, symbol=symbol, score=score,
                        notional=notional, citations=cites, reason="guidance raised")


def sell(symbol="EEE", qty=50.0, rule="max_hold"):
    return OrderIntent(symbol=symbol, side="sell", rule=rule, qty=qty)


def gate_input(cfg, **overrides):
    base = GateInput(
        run_id="2026-12-15-open", job="open", today=TUE,
        account=AccountState(equity=100_000.0, cash=100_000.0, last_equity=100_000.0, peak_equity=100_000.0, is_paper=True),
        holdings=(), quotes={s: quote() for s in UNIVERSE}, assets={s: AssetInfo(tradable=True, fractionable=s != "WHL") for s in UNIVERSE},
        universe=UNIVERSE, benchmark="SPY", conditions=base_conditions(cfg.pilot), exits=(), buys=(),
        halted=False, market_open=True, in_window=True, run_has_orders=False, reconciled=True,
        last_sold={}, buys_today=0, trading_days=CALENDAR, pilot_end=FRI,
    )
    return replace(base, **overrides)
