"""collect.py: fetch all sources, one failing source never takes down the rest, SEC stays under 8 requests a second."""
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest

from autopilot.config import load_config
from autopilot.news.collect import collect, format_report
from autopilot.news.sec import SEC_MAX_PER_SECOND, fetch_sec
from autopilot.trading import UniverseRow
from news_helpers import FIX, NOW, sec_aapl

UA = "Anchorline Test test@example.com"
SEC_NOW = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)   # 14.5 h after the 9 Nov Apple 8-K in the fixture
ROWS = (UniverseRow("AAPL", "Information Technology", 320193), UniverseRow("ACME", "Energy", 111111))


class Clock:
    def __init__(self):
        self.t, self.sleeps = 0.0, []

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s

    def monotonic(self):
        return self.t


def sec_handler(request):
    path = request.url.path
    if path.startswith("/submissions/CIK0000320193"):
        return httpx.Response(200, json=sec_aapl())
    if path.startswith("/submissions/"):
        return httpx.Response(404)
    return httpx.Response(200, text="<html><body>Item 2.02 Results. Apple reported strong results.</body></html>")


def make_http(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), headers={"User-Agent": UA})


def test_sec_fetch_sends_the_user_agent_stays_under_8_per_second_and_skips_404s():
    clock, agents = Clock(), []

    def handler(request):
        agents.append(request.headers["user-agent"])
        return sec_handler(request)

    items, errors = fetch_sec(make_http(handler), {320193: "AAPL", 111111: "ACME"}, since=datetime(2026, 11, 1, tzinfo=timezone.utc),
                              fetched_at=NOW, sleep=clock.sleep, monotonic=clock.monotonic)
    assert items and all(i.symbols == ("AAPL",) for i in items)
    assert errors == () and set(agents) == {UA}
    assert len(agents) >= 3 and clock.t >= (len(agents) - 1) / SEC_MAX_PER_SECOND - 1e-9
    assert any("Apple reported" in i.summary for i in items)                      # the document was read for a new filing


def test_sec_documents_are_fetched_only_for_filings_newer_than_since():
    docs = []

    def handler(request):
        if "/Archives/" in request.url.path:
            docs.append(request.url.path)
        return sec_handler(request)

    fetch_sec(make_http(handler), {320193: "AAPL"}, since=datetime(2026, 11, 8, tzinfo=timezone.utc), fetched_at=NOW,
              sleep=lambda s: None, monotonic=Clock().monotonic)
    assert docs and all("0001140361" in d or "0000320193" in d for d in docs)
    assert len(docs) < sum(1 for f in sec_aapl()["filings"]["recent"]["form"] if f == "8-K")


def test_collect_isolates_a_failing_source(project):
    cfg = load_config(project)

    def handler(request):
        host = request.url.host
        if host == "data.sec.gov" or host == "www.sec.gov":
            return sec_handler(request)
        if "federalreserve" in host:
            return httpx.Response(200, text=(FIX / "fed_sample.xml").read_text())
        if "prnewswire" in host:
            return httpx.Response(503)
        return httpx.Response(200, text="ok")

    alpaca = SimpleNamespace(get_news=lambda req: SimpleNamespace(data={"news": []}))
    result = collect(cfg, make_http(handler), alpaca, ROWS, SEC_NOW, sleep=lambda s: None, monotonic=Clock().monotonic)
    assert any(i.source == "sec_filings" for i in result.items)
    assert any(i.source == "macro" for i in result.items)
    assert [e.source for e in result.errors] == ["prnewswire"]


def test_collect_reports_an_alpaca_error_without_losing_other_sources(project):
    cfg = load_config(project)

    def boom(req):
        raise RuntimeError("401")

    result = collect(cfg, make_http(lambda r: sec_handler(r) if "sec.gov" in r.url.host else httpx.Response(503)),
                     SimpleNamespace(get_news=boom), ROWS, SEC_NOW, sleep=lambda s: None, monotonic=Clock().monotonic)
    assert {e.source for e in result.errors} == {"alpaca_news", "prnewswire", "macro"}
    assert any(i.source == "sec_filings" for i in result.items)


def test_format_report_groups_by_source_and_prints_the_trust_table(project):
    cfg = load_config(project)
    from autopilot.news.store import build_events
    from news_helpers import item
    built = build_events([item("prnewswire", "1", url_ok=True), item("sec_filings", "0000-1", symbols=("AAA",), headline="Acme 8-K", url_ok=True)],
                         {"AAA": "Energy"}, NOW, cfg.pilot.news)
    lines = format_report(built, (), {"sec_filings": 0.8, "prnewswire": 5.2 / 7, "alpaca_news": 0.6}, hours=24)
    text = "\n".join(lines)
    assert "prnewswire" in text and "sec_filings" in text and "AAA" in text
    assert "trust" in text.lower() and "0.80" in text and "0.74" in text
    assert "dropped" in text.lower()


def test_news_dry_run_skips_cleanly_without_a_user_agent_or_a_universe(project):
    from autopilot.news.collect import news_dry_run
    cfg = load_config(project)
    assert "SEC_USER_AGENT" in news_dry_run(cfg, {}, NOW, project / "data")[0]
    assert "no universe" in news_dry_run(cfg, {"SEC_USER_AGENT": "Test test@example.com"}, NOW, project / "data")[0]
