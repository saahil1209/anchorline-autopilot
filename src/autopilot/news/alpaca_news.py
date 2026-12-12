"""Alpaca news (SPEC §4). Symbols come from Alpaca's own field. An item without a url is never a reason."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Sequence

from alpaca.data.requests import NewsRequest

from .item import NewsItem, cap_summary

SYMBOLS_PER_REQUEST = 40
PAGE_LIMIT = 50
MAX_PAGES_PER_BATCH = 3


def _utc(moment: datetime) -> datetime:
    return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment.astimezone(timezone.utc)


def parse_news(news: Sequence, *, fetched_at: datetime) -> list[NewsItem]:
    return [NewsItem(
        id=f"alpaca_news:{n.id}", source="alpaca_news", published_at=_utc(n.created_at), fetched_at=fetched_at,
        symbols=tuple(n.symbols or ()), headline=" ".join((n.headline or "").split()), summary=cap_summary(n.summary or ""),
        url=n.url or "") for n in news]


def fetch(client, symbols: Sequence[str], *, start: datetime, end: datetime, fetched_at: datetime) -> list[NewsItem]:
    """Alpaca takes the symbol list as one comma string, so ask in batches and page a little."""
    seen, out = set(), []
    ordered = sorted(symbols)
    for first in range(0, len(ordered), SYMBOLS_PER_REQUEST):
        token = None
        for _ in range(MAX_PAGES_PER_BATCH):
            request = NewsRequest(start=start, end=end, symbols=",".join(ordered[first:first + SYMBOLS_PER_REQUEST]),
                                  limit=PAGE_LIMIT, sort="desc", include_content=False, page_token=token)
            result = client.get_news(request)
            for item in parse_news(result.data.get("news", []), fetched_at=fetched_at):
                if item.id not in seen:
                    seen.add(item.id)
                    out.append(item)
            token = getattr(result, "next_page_token", None)
            if not token:
                break
    return out
