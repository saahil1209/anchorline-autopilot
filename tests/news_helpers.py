import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from autopilot.news.item import NewsItem

FIX = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 14, 14, 45, tzinfo=timezone.utc)          # Mon 09:45 ET, the open run


def sec_aapl() -> dict:
    return json.loads((FIX / "sec_aapl.json").read_text())


def item(source="prnewswire", native="1", *, symbols=("AAA",), headline="Acme Corp. raises full-year guidance", hours_ago=2.0,
         url=None, summary="", url_ok=None) -> NewsItem:
    url = f"https://example.com/{source}/{native}" if url is None else url
    return NewsItem(id=f"{source}:{native}", source=source, published_at=NOW - timedelta(hours=hours_ago), fetched_at=NOW,
                    symbols=tuple(symbols), headline=headline, summary=summary, url=url, url_ok=url_ok)
