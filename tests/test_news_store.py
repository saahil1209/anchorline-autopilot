"""store.py: universe filter, max age, dedupe into events, URL check and the reason rule."""
from datetime import timedelta

import httpx
import pytest

from autopilot.config import load_config
from autopilot.logs import JsonlLog, Redactor
from autopilot.news.store import (
    build_events, can_be_reason, check_urls, event_reason_sources, write_items,
)
from news_helpers import NOW, item

UNIVERSE = {"AAA": "Information Technology", "BBB": "Energy", "CCC": "Health Care"}


@pytest.fixture
def cfg(project):
    return load_config(project)


def build(cfg, items, **kw):
    return build_events(items, UNIVERSE, NOW, cfg.pilot.news, **kw)


def test_the_same_story_from_two_sources_is_one_event_crediting_both(cfg):
    a = item("prnewswire", "1", headline="Acme Corp. Raises Full-Year Guidance After Record Quarter", hours_ago=2.0)
    b = item("alpaca_news", "2", headline="Acme Corp raises full year guidance after record quarter", hours_ago=1.5, url="https://example.com/b")
    result = build(cfg, [a, b])
    assert len(result.events) == 1
    event = result.events[0]
    assert event.sources == frozenset({"prnewswire", "alpaca_news"})
    assert {i.id for i in event.items} == {a.id, b.id}
    assert event.symbols == ("AAA",)


@pytest.mark.parametrize("other", [
    dict(symbols=("BBB",)),                                                     # another symbol
    dict(hours_ago=12.0),                                                       # six hours or more apart
    dict(headline="Acme Corp. announces new chief financial officer"),          # another story
])
def test_different_stories_stay_separate_events(cfg, other):
    a = item("prnewswire", "1", headline="Acme Corp. Raises Full-Year Guidance After Record Quarter", hours_ago=2.0)
    b = item("alpaca_news", "2", **{"headline": a.headline, **other})
    assert len(build(cfg, [a, b]).events) == 2


def test_the_same_source_twice_with_the_same_url_is_one_item(cfg):
    a = item("alpaca_news", "1", url="https://example.com/same")
    b = item("alpaca_news", "2", url="https://example.com/same")
    event, = build(cfg, [a, b]).events
    assert len(event.items) == 1


def test_items_outside_the_universe_are_dropped_and_counted(cfg):
    result = build(cfg, [item(native="1", symbols=("ZZZ",)), item(native="2", symbols=("AAA", "ZZZ")), item(native="3", symbols=())])
    assert result.dropped_outside_universe == 1 and result.dropped_no_symbol == 1
    assert len(result.events) == 1 and result.events[0].symbols == ("AAA",)
    assert result.events[0].items[0].symbols == ("AAA",)          # the outside symbol is removed from the item


@pytest.mark.parametrize("hours,kept", [(17.9, True), (18.0, True), (18.1, False), (30.0, False)])
def test_the_max_age_rule(cfg, hours, kept):
    result = build(cfg, [item(hours_ago=hours)])
    assert (len(result.events) == 1) is kept
    assert result.too_old == (0 if kept else 1)


def test_items_seen_in_an_earlier_run_are_not_new(cfg):
    first, second = item(native="1"), item("alpaca_news", "2", headline="Another story entirely about dividends")
    result = build(cfg, [first, second], seen_ids=frozenset({first.id}))
    assert result.already_seen == 1 and [i.id for e in result.events for i in e.items] == [second.id]


def test_a_future_dated_item_is_not_new_yet_and_not_an_error(cfg):
    assert build(cfg, [item(hours_ago=-3.0)]).events and True


def test_macro_items_are_context_not_events_and_not_dropped(cfg):
    macro = item("macro", "f1", symbols=(), headline="Federal Reserve issues FOMC statement", url="https://www.federalreserve.gov/x.htm")
    result = build(cfg, [macro])
    assert result.events == () and result.context == (macro,)
    assert result.dropped_no_symbol == 0


def test_events_are_sorted_newest_first(cfg):
    older = item(native="1", headline="First story about buybacks", hours_ago=9.0)
    newer = item("alpaca_news", "2", headline="Second story about guidance", hours_ago=1.0)
    assert [e.headline for e in build(cfg, [older, newer]).events] == [newer.headline, older.headline]


# ---- the URL check ----

def transport(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), headers={"User-Agent": "Test Agent test@example.com"})


def test_url_check_marks_only_http_200_as_ok_and_sends_the_declared_user_agent():
    seen = []

    def handler(request):
        seen.append((str(request.url), request.headers["user-agent"]))
        if request.url.path == "/gone":
            return httpx.Response(404)
        if request.url.path == "/boom":
            raise httpx.ConnectError("down")
        return httpx.Response(200, text="ok")

    items = [item(native="1", url="https://example.com/ok"), item(native="2", url="https://example.com/gone"),
             item(native="3", url="https://example.com/boom"), item(native="4", url=""), item(native="5", url="http://example.com/insecure")]
    checked = check_urls(items, transport(handler))
    assert [i.url_ok for i in checked] == [True, False, False, False, False]
    assert all(agent == "Test Agent test@example.com" for _, agent in seen)
    assert not any("insecure" in u for u, _ in seen)                  # never even fetched
    assert items[0].url_ok is None                                    # the originals are untouched


@pytest.mark.parametrize("kwargs,expected", [
    (dict(source="sec_filings", url_ok=True), True),
    (dict(source="sec_filings", url_ok=False), False),
    (dict(source="sec_filings", url_ok=None), False),                 # never checked means never a reason
    (dict(source="alpaca_news", url_ok=True, url=""), False),
    (dict(source="alpaca_news", url_ok=True, url="http://x.test/a"), False),
    (dict(source="macro", url_ok=True, url="https://www.federalreserve.gov/x"), False),   # context only
    (dict(source="unknown", url_ok=True), False),
])
def test_an_item_can_be_a_reason_only_with_a_working_https_url_from_a_reason_source(cfg, kwargs, expected):
    assert can_be_reason(item(**kwargs), cfg.sources, frozenset()) is expected


def test_a_disabled_source_is_never_a_reason(cfg):
    assert can_be_reason(item("prnewswire", url_ok=True), cfg.sources, frozenset({"prnewswire"})) is False


def test_an_event_credits_only_sources_with_a_usable_item_as_reasons(cfg):
    a = item("prnewswire", "1", headline="Acme raises guidance", url_ok=True)
    b = item("alpaca_news", "2", headline="Acme raises guidance", url_ok=False, url="https://example.com/b")
    event, = build(cfg, [a, b]).events
    assert event.sources == frozenset({"prnewswire", "alpaca_news"})
    assert event_reason_sources(event, cfg.sources, frozenset()) == frozenset({"prnewswire"})


def test_every_new_item_is_logged_with_its_symbols_and_check_result(cfg, tmp_path):
    log = JsonlLog(tmp_path, Redactor({}))
    write_items(log, [item(native="1", url_ok=True), item("macro", "2", symbols=(), url_ok=False)], run_id="2026-12-14-open")
    rows = log.read("news")
    assert [r["id"] for r in rows] == ["prnewswire:1", "macro:2"]
    assert rows[0]["url_ok"] is True and rows[0]["symbols"] == ["AAA"] and rows[0]["run_id"] == "2026-12-14-open"
    assert "published_at" in rows[0] and "headline" in rows[0]
