"""D27: the hourly inbox job stores PR Newswire items, because the feed shows only about 20 and older ones roll off before the next run."""
from datetime import timedelta

import httpx
import pytest

from autopilot.logs import JsonlLog, Redactor
from autopilot.news.sweep import stored_unproposed, sweep_prnewswire
from job_helpers import MON_OPEN, ScriptedLlm, buy_reply, news_item, services

FEED = """<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>Alpha Corp (NASDAQ: AAA) raises full-year guidance</title><link>https://example.com/pr/a1</link><guid>a1</guid>
<pubDate>Mon, 14 Dec 2026 13:00:00 GMT</pubDate><description>Alpha Corp raised guidance.</description></item>
<item><title>Nobody Inc (NYSE: ZZZZ) announces thing</title><link>https://example.com/pr/z1</link><guid>z1</guid>
<pubDate>Mon, 14 Dec 2026 13:05:00 GMT</pubDate><description>Not in the universe.</description></item>
<item><title>Old Corp (NASDAQ: BBB) old news</title><link>https://example.com/pr/old</link><guid>old</guid>
<pubDate>Fri, 04 Dec 2026 13:00:00 GMT</pubDate><description>Too old.</description></item>
</channel></rss>"""


def http_serving(body=FEED, status=200):
    return httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(status, text=body)))


@pytest.fixture
def log(tmp_path):
    return JsonlLog(tmp_path, Redactor({}))


def test_the_sweep_stores_universe_items_within_the_age_limit_as_unproposed(log):
    n = sweep_prnewswire(http_serving(), {"AAA", "BBB"}, log, MON_OPEN, max_age_hours=18)
    assert n == 1
    row, = log.read("news")
    assert row["id"].startswith("prnewswire:") and row["symbols"] == ["AAA"] and row["proposed"] is False and row["url_ok"] is None


def test_a_second_sweep_stores_nothing_twice(log):
    sweep_prnewswire(http_serving(), {"AAA"}, log, MON_OPEN, max_age_hours=18)
    assert sweep_prnewswire(http_serving(), {"AAA"}, log, MON_OPEN, max_age_hours=18) == 0 and len(log.read("news")) == 1


def test_a_feed_error_is_raised_for_the_caller_to_report(log):
    with pytest.raises(httpx.HTTPStatusError):
        sweep_prnewswire(http_serving(status=503), {"AAA"}, log, MON_OPEN, max_age_hours=18)


def test_stored_items_come_back_until_they_have_been_proposed(log):
    sweep_prnewswire(http_serving(), {"AAA"}, log, MON_OPEN, max_age_hours=18)
    items = stored_unproposed(log, MON_OPEN, max_age_hours=18)
    assert [i.symbols for i in items] == [("AAA",)] and items[0].headline.startswith("Alpha Corp")
    log.append("news", {"run_id": "r", "id": items[0].id, "source": "prnewswire", "symbols": ["AAA"], "headline": "h", "url": "u", "proposed": True})
    assert stored_unproposed(log, MON_OPEN, max_age_hours=18) == []


def test_stored_items_older_than_the_age_limit_are_not_returned(log):
    sweep_prnewswire(http_serving(), {"AAA"}, log, MON_OPEN, max_age_hours=18)
    assert stored_unproposed(log, MON_OPEN + timedelta(hours=20), max_age_hours=18) == []


def test_a_trading_run_proposes_a_swept_item_that_has_left_the_feed(tmp_path):
    from test_jobs import go
    import shutil
    from autopilot.config import load_config
    from fakes import REPO
    from job_helpers import UNIVERSE_CSV
    shutil.copytree(REPO / "config", tmp_path / "config", ignore=shutil.ignore_patterns("universe*"))
    shutil.copytree(REPO / "prompts", tmp_path / "prompts")
    (tmp_path / "config" / "universe.csv").write_text(UNIVERSE_CSV)
    (tmp_path / "data").mkdir()
    cfg, log = load_config(tmp_path), JsonlLog(tmp_path / "data", Redactor({}))
    swept = news_item("AAA", native="swept1", hours_ago=5)
    log.append("news", {"run_id": "2026-12-14-sweep", "id": swept.id, "source": "prnewswire", "published_at": swept.published_at.isoformat(),
                        "fetched_at": swept.fetched_at.isoformat(), "symbols": ["AAA"], "headline": swept.headline, "summary": "", "url": swept.url,
                        "url_ok": True, "proposed": False})       # url_ok is set by the link check; the fake check does nothing
    llm = ScriptedLlm(buy_reply("AAA", swept.id))
    svc = services(items=(), llm=llm)                                   # the live feed no longer shows it
    report, _ = go((cfg, log, tmp_path / "data"), svc)
    assert [s[:2] for s in svc.broker.submitted] == [("buy", "AAA")] and swept.headline in llm.requests[0]
    assert go((cfg, log, tmp_path / "data"), svc, job="midday", now=MON_OPEN + timedelta(hours=3))[0].orders == ()        # proposed once only
