"""Federal Reserve press releases: macro context only, never a trade reason (SPEC §4)."""
from __future__ import annotations

from datetime import datetime, timezone

import feedparser
import httpx

from .item import NewsItem, cap_summary, strip_html

FEED = "https://www.federalreserve.gov/feeds/press_all.xml"


def parse_feed(xml_text: str, *, fetched_at: datetime) -> list[NewsItem]:
    items = []
    for entry in feedparser.parse(xml_text).entries:
        link = entry.get("link", "")
        parsed = entry.get("published_parsed")
        items.append(NewsItem(
            id=f"macro:{link.rsplit('/', 1)[-1].removesuffix('.htm')}", source="macro", symbols=(), url=link, fetched_at=fetched_at,
            published_at=datetime(*parsed[:6], tzinfo=timezone.utc) if parsed else fetched_at,
            headline=" ".join(entry.get("title", "").split()), summary=cap_summary(strip_html(entry.get("summary", "")))))
    return items


def fetch(http: httpx.Client, *, fetched_at: datetime) -> list[NewsItem]:
    response = http.get(FEED)
    response.raise_for_status()
    return parse_feed(response.text, fetched_at=fetched_at)
