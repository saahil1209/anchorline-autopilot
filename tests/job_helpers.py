"""Fakes for the trading-job pipeline (S5): a broker that tracks positions, scripted news and a scripted model."""
import json
from datetime import date, datetime, timedelta, timezone

from autopilot.news.collect import CollectResult, SourceError
from autopilot.news.item import NewsItem
from autopilot.state import AssetInfo, Quote
from fake_broker import FakeBroker, FakeClock
from s4_helpers import CALENDAR

MON_OPEN = datetime(2026, 12, 14, 14, 50, tzinfo=timezone.utc)      # 09:50 ET
MON_CLOSE = datetime(2026, 12, 14, 20, 25, tzinfo=timezone.utc)     # 15:25 ET
FRI_CLOSE = datetime(2026, 12, 18, 20, 25, tzinfo=timezone.utc)
UNIVERSE_CSV = """symbol,name,gics_sector,cik,source,date
AAA,Alpha Corp,Information Technology,0000000001,test,2026-12-12
BBB,Beta Corp,Information Technology,0000000002,test,2026-12-12
EEE,Echo Health,Health Care,0000000005,test,2026-12-12
GGG,Golf Energy,Energy,0000000007,test,2026-12-12
"""
PRICES = {"AAA": 100.0, "BBB": 50.0, "EEE": 100.0, "GGG": 20.0}


class JobBroker(FakeBroker):
    def __init__(self, prices=PRICES, held=None, **kw):
        super().__init__(dict(prices), **kw)
        self.start = dict(held or {})

    def positions(self):
        book = dict(self.start)
        for o in self.orders.values():
            sign = 1 if o.side == "buy" else -1
            book[o.symbol] = book.get(o.symbol, 0.0) + sign * o.filled_qty
        return {s: q for s, q in book.items() if abs(q) > 1e-9}

    def asset_info(self, symbol):
        return AssetInfo(tradable=True, fractionable=True)


class ScriptedLlm:
    def __init__(self, *texts, error=None):
        self.texts, self.error, self.requests = list(texts), error, []

    def generate(self, model, system, user, schema):
        from autopilot.llm import LlmResult
        self.requests.append(user)
        if self.error:
            raise self.error
        return LlmResult(self.texts.pop(0), 1000, 200)


def news_item(symbol="AAA", source="prnewswire", native="n1", headline="Alpha Corp raises full-year guidance", hours_ago=1.0, now=MON_OPEN):
    return NewsItem(id=f"{source}:{native}", source=source, published_at=now - timedelta(hours=hours_ago), fetched_at=now,
                    symbols=(symbol,), headline=headline, summary="", url=f"https://example.com/{native}", url_ok=True)


def buy_reply(symbol="AAA", news_id="prnewswire:n1", conf=0.95, action="BUY", event="guidance_raise"):
    return json.dumps({"decisions": [{"symbol": symbol, "action": action, "event_type": event, "confidence": conf,
                                      "reason": "raised guidance", "news_ids": [news_id]}]})


def services(*, broker=None, items=(), llm=None, news_error=None, quote_error=None, calendar=CALENDAR, account=None):
    from autopilot.jobs import Services

    broker = broker or JobBroker()
    clock = FakeClock()

    def news(now):
        if news_error:
            raise news_error
        return CollectResult(tuple(items), (SourceError("macro", "feed down"),))

    def quotes(symbols):
        if quote_error:
            raise quote_error
        return {s: Quote(latest=broker.prices[s], prior_close=broker.prices[s]) for s in symbols if s in broker.prices}

    def acct():
        return account or _account()

    return Services(broker=broker, calendar=lambda today: tuple(calendar), account=acct, quotes=quotes,
                    five_day=lambda symbols, q, today: {}, news=news, check_links=lambda built: built,
                    llm=llm or ScriptedLlm(), sleep=clock.sleep, monotonic=clock.monotonic)


def _account(equity=100_000.0, cash=100_000.0):
    from types import SimpleNamespace
    return SimpleNamespace(account_number="PA3EXAMPLE", equity=str(equity), cash=str(cash), last_equity=str(equity), status="ACTIVE")


def held_row(symbol="EEE", qty=50.0, entry_date="2026-12-09", sector="Health Care"):
    return {"event": "open", "run_id": f"{entry_date}-open", "symbol": symbol, "qty": qty, "entry_price": 100.0,
            "entry_date": entry_date, "sector": sector, "proposal_id": f"{entry_date}-open-{symbol}"}
