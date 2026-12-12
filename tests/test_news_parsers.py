"""Each source normalises to the NewsItem schema. Symbols come only from source metadata or the CIK map."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from autopilot.news.alpaca_news import parse_news
from autopilot.news.fed import parse_feed as parse_fed
from autopilot.news.item import MAX_SUMMARY_CHARS, NewsItem, cap_summary
from autopilot.news.prnewswire import extract_tickers, parse_feed as parse_prn
from autopilot.news.sec import ITEM_LABELS, html_to_text, item_summary, parse_submissions
from news_helpers import FIX, NOW, sec_aapl

CIKS = {320193: "AAPL"}


def test_sec_keeps_only_8k_and_6k_and_takes_the_symbol_from_the_cik_map():
    items = parse_submissions(sec_aapl(), CIKS, fetched_at=NOW)
    assert items and all(i.source == "sec_filings" for i in items)
    assert all(i.symbols == ("AAPL",) for i in items)
    forms = {f for f in sec_aapl()["filings"]["recent"]["form"]}
    assert len(forms) > 1                                   # the fixture really has other forms
    assert len(items) == sum(1 for f in sec_aapl()["filings"]["recent"]["form"] if f in ("8-K", "6-K"))


def test_sec_item_fields():
    first = next(i for i in parse_submissions(sec_aapl(), CIKS, fetched_at=NOW) if i.id == "sec_filings:0000320193-26-000024")
    assert first.published_at == datetime(2026, 11, 2, 21, 30, 23, tzinfo=timezone.utc)
    assert first.url == "https://www.sec.gov/Archives/edgar/data/320193/000032019326000024/aapl-20261102.htm"
    assert "Results of Operations" in first.headline and "Apple Inc." in first.headline
    assert "2.02" in first.summary and "9.01" in first.summary
    assert first.fetched_at == NOW and first.url_ok is None


def test_sec_company_outside_the_cik_map_is_skipped():
    assert parse_submissions(sec_aapl(), {999: "ZZZ"}, fetched_at=NOW) == []


def test_sec_summary_is_item_labels_plus_the_document_start_and_capped():
    doc = "x" * 5000
    summary = item_summary("2.02,9.01", doc)
    assert summary.startswith("Items: 2.02 Results of Operations and Financial Condition; 9.01 Financial Statements and Exhibits.")
    assert len(summary) <= MAX_SUMMARY_CHARS
    assert item_summary("", "") == ""
    assert "7.01" in item_summary("7.01", "") and "7.01" in ITEM_LABELS


def test_sec_document_text_never_becomes_a_symbol():
    doc = {"0000320193-26-000024": "Apple said MSFT and NVDA (NASDAQ: TSLA) are relevant."}
    items = parse_submissions(sec_aapl(), CIKS, fetched_at=NOW, documents=doc)
    assert all(i.symbols == ("AAPL",) for i in items)
    assert any("MSFT" in i.summary for i in items)          # it may inform the summary, never the symbols


def test_html_to_text_starts_at_the_first_item_and_drops_markup():
    html = "<html><head><style>x{}</style></head><body><p>Cover page &amp; boilerplate</p><p>Item 2.02 Results.</p><p>Apple &nbsp;reported.</p></body></html>"
    text = html_to_text(html)
    assert text.startswith("Item 2.02 Results.") and "Apple reported." in text and "<" not in text and "x{}" not in text


def test_prn_extracts_tickers_only_from_exchange_prefixed_patterns():
    assert extract_tickers("Acme (NYSE: ACME) and Beta (Nasdaq: BETA) and Cee (NYSE American: CEE) and Dee (NASDAQ:DEE)") == ("ACME", "BETA", "CEE", "DEE")
    assert extract_tickers("Gamma (OTC: GAMM) and Apple and Microsoft, ticker AAPL, $TSLA, NYSE: ACME") == ()
    assert extract_tickers("Berkshire (NYSE: BRK.B) and (NYSE: ACME) and (NYSE: ACME)") == ("BRK.B", "ACME")


def test_prn_feed_parses_items_and_never_reads_symbols_from_company_names():
    items = {i.headline: i for i in parse_prn((FIX / "prn_universe.xml").read_text(), fetched_at=NOW)}
    acme = items["Acme Corp. Raises Full-Year Guidance After Record Quarter"]
    assert acme.symbols == ("ACME",)                         # found in the description
    assert acme.published_at == datetime(2026, 12, 14, 13, 5, tzinfo=timezone.utc)
    assert acme.id == "prnewswire:100001" and acme.url.startswith("https://www.prnewswire.com/")
    assert "<" not in acme.summary and "Revenue grew 12%." in acme.summary
    assert items["Beta Inc. Announces New $500 Million Share Repurchase Program (Nasdaq: BETA)"].symbols == ("BETA",)
    assert items["Apple and Microsoft partner on a charity drive"].symbols == ()
    assert items["Gamma Ltd. Updates Outlook"].symbols == ("ZZZZ",)         # parser is not the universe filter


def test_prn_live_sample_parses():
    items = parse_prn((FIX / "prn_sample.xml").read_text(), fetched_at=NOW)
    assert len(items) == 8 and all(i.url.startswith("https://www.prnewswire.com/") and i.published_at.tzinfo for i in items)


def test_alpaca_news_symbols_come_from_alpaca_and_a_missing_url_is_kept_empty():
    news = [
        SimpleNamespace(id=9001, headline="NVDA surges on guidance", source="benzinga", url="https://example.com/n", summary="s" * 3000,
                        created_at=datetime(2026, 12, 14, 13, 0, tzinfo=timezone.utc), symbols=["AAPL"]),
        SimpleNamespace(id=9002, headline="No link here", source="x", url=None, summary=None,
                        created_at=datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc), symbols=[]),
    ]
    a, b = parse_news(news, fetched_at=NOW)
    assert (a.id, a.source, a.symbols, a.url) == ("alpaca_news:9001", "alpaca_news", ("AAPL",), "https://example.com/n")
    assert len(a.summary) <= MAX_SUMMARY_CHARS
    assert (b.url, b.symbols, b.summary) == ("", (), "")


def test_fed_items_are_macro_with_no_symbols():
    items = parse_fed((FIX / "fed_sample.xml").read_text(), fetched_at=NOW)
    assert items and all(i.source == "macro" and i.symbols == () and i.url.startswith("https://www.federalreserve.gov/") for i in items)


def test_cap_summary_and_naive_datetimes():
    assert cap_summary("a" * 2000) == "a" * MAX_SUMMARY_CHARS
    assert cap_summary("  a   b \n c ") == "a b c"
    with pytest.raises(ValueError):
        NewsItem(id="x:1", source="x", published_at=datetime(2026, 12, 14), fetched_at=NOW, symbols=(), headline="h", summary="", url="")
