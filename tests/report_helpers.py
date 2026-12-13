"""A small fixture pilot on disk for S7: logs for Mon 14 and Tue 15 Dec, reported on Wed 16 Dec 08:30 ET."""
from datetime import datetime, timezone
from itertools import count

from autopilot.config import load_config
from autopilot.logs import JsonlLog, Redactor

AS_OF = datetime(2026, 12, 16, 13, 30, tzinfo=timezone.utc)          # Wed 08:30 ET, 19:00 IST
LAST_REPORT = datetime(2026, 12, 15, 13, 31, tzinfo=timezone.utc)
SPY0, SPY_NOW = 600.0, 603.0                                          # +0.50%
URL_A, URL_B, URL_E = "https://example.com/aaa", "https://example.com/bbb", "https://example.com/eee"


class Clock:
    def __init__(self, at):
        self.at = at

    def __call__(self):
        return self.at


def utc(day, hh, mm=0):
    return datetime(2026, 12, day, hh, mm, tzinfo=timezone.utc)


def put(data_dir, stream, at, **row):
    clock = Clock(at)
    JsonlLog(data_dir, Redactor({}), clock).append(stream, row)


def make_pilot(project, *, quiet=False, extra_alert=False):
    """Writes the logs. Returns (cfg, data_dir). `quiet` removes Tuesday's buy so the window has none."""
    cfg, d = load_config(project), project / "data"
    n = count(1)

    # Mon 14: two buys at the open run
    put(d, "news", utc(14, 14, 40), id="prnewswire:a1", source="prnewswire", symbols=["AAA"], headline="Alpha Corp raises full-year guidance", url=URL_A, url_ok=True)
    put(d, "news", utc(14, 14, 40), id="sec_filings:b1", source="sec_filings", symbols=["BBB"], headline="Beta Corp files 8-K: new contract", url=URL_B, url_ok=True)
    for sym, qty, px, src, url, why in (("AAA", 50.0, 100.0, "prnewswire", URL_A, "raised guidance"), ("BBB", 100.0, 50.0, "sec_filings", URL_B, "large contract win")):
        put(d, "positions", utc(14, 14, 52), event="open", run_id="2026-12-14-open", symbol=sym, sector="Information Technology", qty=qty,
            entry_price=px, entry_time=utc(14, 14, 52).isoformat(), entry_date="2026-12-14", proposal_id=f"2026-12-14-open-{sym}", score=0.8,
            reason=why, citations=[{"source": src, "url": url}], sell_by="2026-12-16")
    put(d, "equity", utc(14, 14, 53), run_id="2026-12-14-open", time=utc(14, 14, 53).isoformat(), equity=100000.0, cash=90000.0, last_equity=100000.0, spy_price=SPY0)
    put(d, "marks", utc(14, 21, 15), run_id="2026-12-14-mark", date="2026-12-14", symbol="AAA", close=101.0)
    put(d, "marks", utc(14, 21, 15), run_id="2026-12-14-mark", date="2026-12-14", symbol="BBB", close=49.0)
    put(d, "equity", utc(14, 21, 16), run_id="2026-12-14-mark", time=utc(14, 21, 16).isoformat(), equity=100050.0, cash=90000.0, last_equity=100000.0, spy_price=601.0)

    # Tue 15: report (the "last report"), a buy at the open, AAA sold at the close
    put(d, "runs", LAST_REPORT, run_id="2026-12-15-report", job="report", status="done")
    if not quiet:
        put(d, "news", utc(15, 14, 40), id="alpaca_news:e1", source="alpaca_news", symbols=["EEE"], headline="Echo Health wins FDA approval", url=URL_E, url_ok=True)
        put(d, "positions", utc(15, 14, 52), event="open", run_id="2026-12-15-open", symbol="EEE", sector="Health Care", qty=20.0, entry_price=100.0,
            entry_time=utc(15, 14, 52).isoformat(), entry_date="2026-12-15", proposal_id="2026-12-15-open-EEE", score=0.7, reason="regulatory approval",
            citations=[{"source": "alpaca_news", "url": URL_E}], sell_by="2026-12-17")
    put(d, "equity", utc(15, 14, 53), run_id="2026-12-15-open", time=utc(15, 14, 53).isoformat(), equity=100100.0, cash=88000.0, last_equity=100050.0, spy_price=602.0)
    put(d, "positions", utc(15, 20, 26), event="close", run_id="2026-12-15-close", symbol="AAA", qty=50.0, exit_price=106.0, exit_time=utc(15, 20, 26).isoformat(),
        exit_date="2026-12-15", rule="take_profit", entry_price=100.0, sector="Information Technology", entry_date="2026-12-14",
        proposal_id="2026-12-14-open-AAA", pnl_usd=300.0, pnl_pct=6.0, spy_return=None)
    put(d, "equity", utc(15, 20, 27), run_id="2026-12-15-close", time=utc(15, 20, 27).isoformat(), equity=100400.0, cash=93300.0, last_equity=100050.0, spy_price=603.0)
    put(d, "trades", utc(15, 21, 16), trade_id="2026-12-14-open-AAA:2026-12-15-close", symbol="AAA", sector="Information Technology", qty=50.0,
        entry_price=100.0, exit_price=106.0, entry_time=utc(14, 14, 52).isoformat(), exit_time=utc(15, 20, 26).isoformat(), entry_date="2026-12-14",
        exit_date="2026-12-15", rule="take_profit", pnl_usd=300.0, pnl_pct=6.0, spy_pct=0.5, win=True, reason="raised guidance", score=0.8,
        citations=[{"source": "prnewswire", "url": URL_A, "headline": "Alpha Corp raises full-year guidance"}])
    put(d, "trust", utc(15, 21, 16), run_id="2026-12-15-mark", trade_id="2026-12-14-open-AAA:2026-12-15-close", symbol="AAA", source="prnewswire",
        win=True, return_pct=6.0, spy_return_pct=0.5)
    put(d, "marks", utc(15, 21, 15), run_id="2026-12-15-mark", date="2026-12-15", symbol="BBB", close=49.0)
    put(d, "marks", utc(15, 21, 15), run_id="2026-12-15-mark", date="2026-12-15", symbol="EEE", close=101.0)
    put(d, "equity", utc(15, 21, 17), run_id="2026-12-15-mark", time=utc(15, 21, 17).isoformat(), equity=100400.0, cash=93300.0, last_equity=100050.0, spy_price=SPY_NOW)

    # proposals: for the quiet-day explanation
    for sym, act, outcome, why, score, conf in (("CCC", "BUY", "skipped", "score 0.480 is below min_score 0.55", 0.48, 0.7),
                                                 ("DDD", "SKIP", "skipped", "the model chose SKIP", None, 0.4),
                                                 ("FFF", "BUY", "skipped", "chase: latest is more than 10% above the prior close", 0.6, 0.8),
                                                 ("GGG", "SKIP", "skipped", "the model chose SKIP", None, 0.1)):
        put(d, "proposals", utc(15, 14, 51), run_id="2026-12-15-open", symbol=sym, action=act, event_type="guidance_raise", confidence=conf, score=score,
            reason=f"{sym} reason", news_ids=[], outcome=outcome, why=why)
    put(d, "news", utc(15, 18, 0), id="prnewswire:c1", source="prnewswire", symbols=["CCC"], headline="Gamma Co. announces results", url="https://example.com/ccc", url_ok=True)

    # costs, trust, conditions, inbox, runs
    put(d, "costs", utc(15, 14, 51), run_id="2026-12-15-open", call_type="propose", model="gemini-3.8-flash", prompt_version="propose-v1",
        input_tokens=4000, output_tokens=900, cost_usd=0.0123)
    put(d, "costs", utc(14, 14, 51), run_id="2026-12-14-open", call_type="propose", model="gemini-3.8-flash", prompt_version="propose-v1",
        input_tokens=3000, output_tokens=800, cost_usd=0.0100)
    put(d, "conditions", utc(15, 18, 0), id="email-abc", effective_at=utc(15, 18, 0).isoformat(), changes=[{"field": "max_weight", "value": 0.08}],
        restrictions=["avoid banks"], message_hash="abc", sender_domain="pg27.mesaschool.co")
    put(d, "inbox", utc(15, 18, 0), message_hash="abc", sender_domain="pg27.mesaschool.co", authenticated=True, outcome="applied",
        applied=[{"field": "max_weight", "value": 0.08}], restrictions=["avoid banks"], refused=[])
    for h in ("h1", "h2"):
        put(d, "inbox", utc(15, 19, 0), message_hash=h, sender_domain="example.com", authenticated=False, outcome="ignored", reason="From is not CONDITIONS_FROM",
            subject="SECRET-SUBJECT", **{"from": "stranger@example.com"})
    put(d, "runs", utc(15, 14, 55), run_id="2026-12-15-open", job="open", status="done", mode="normal", orders=1, errors=[], warnings=[])
    put(d, "runs", utc(15, 20, 30), run_id="2026-12-15-close", job="close", status="done", mode="normal", orders=1, errors=[], warnings=[])
    put(d, "runs", utc(15, 21, 18), run_id="2026-12-15-mark", job="mark", status="done")
    if extra_alert:
        put(d, "runs", utc(15, 17, 40), run_id="2026-12-15-midday", job="midday", status="error", errors=["quotes for holdings: boom"], warnings=[])
    return cfg, d
