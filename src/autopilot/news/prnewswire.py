"""PR Newswire RSS (SPEC §4, D26). The feed has no ticker field, so code reads the exchange-prefixed pattern."""
from __future__ import annotations

import re
from datetime import datetime, timezone

import feedparser
import httpx

from .item import NewsItem, cap_summary, strip_html

FEEDS = (
    "https://www.prnewswire.com/rss/news-releases-list.rss",
    "https://www.prnewswire.com/rss/financial-services-latest-news/earnings-list.rss",
)
_TICKER = re.compile(r"\((?i:nyse(?:\s+american|\s+arca|\s+mkt)?|nasdaq(?:\s+gs|\s+gm|\s+cm)?)\s*:\s*([A-Z]{1,5}(?:\.[A-Z])?)\)")
_NATIVE_ID = re.compile(r"-(\d+)\.html")


def extract_tickers(text: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(_TICKER.findall(text or "")))


def _native_id(entry) -> str:
    link = entry.get("id") or entry.get("link", "")
    found = _NATIVE_ID.findall(link)
    return found[-1] if found else str(abs(hash(link)))


def parse_feed(xml_text: str, *, fetched_at: datetime) -> list[NewsItem]:
    items = []
    for entry in feedparser.parse(xml_text).entries:
        description = strip_html(entry.get("summary", ""))
        parsed = entry.get("published_parsed")
        published = datetime(*parsed[:6], tzinfo=timezone.utc) if parsed else fetched_at
        items.append(NewsItem(
            id=f"prnewswire:{_native_id(entry)}", source="prnewswire", published_at=published, fetched_at=fetched_at,
            symbols=extract_tickers(f"{entry.get('title', '')} {description}"), headline=" ".join(entry.get("title", "").split()),
            summary=cap_summary(description), url=entry.get("link", "")))
    return items


def fetch(http: httpx.Client, *, fetched_at: datetime) -> list[NewsItem]:
    seen, out = set(), []
    for url in FEEDS:
        response = http.get(url)
        response.raise_for_status()
        for item in parse_feed(response.text, fetched_at=fetched_at):
            if item.id not in seen:
                seen.add(item.id)
                out.append(item)
    return out
