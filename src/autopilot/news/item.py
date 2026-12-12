"""The normalised news item (SPEC §4) and shared text helpers."""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, replace
from datetime import datetime

MAX_SUMMARY_CHARS = 1000
CONTEXT_SOURCES = frozenset({"macro"})   # mirrors can_be_reason: false in sources.yaml
_TAGS = re.compile(r"<[^>]+>")
_STYLE = re.compile(r"<(script|style)\b.*?</\1>", re.S | re.I)


def cap_summary(text: str, limit: int = MAX_SUMMARY_CHARS) -> str:
    return " ".join((text or "").split())[:limit]


def strip_html(markup: str) -> str:
    text = _TAGS.sub(" ", _STYLE.sub(" ", markup or ""))
    return " ".join(html.unescape(text).split())


@dataclass(frozen=True)
class NewsItem:
    id: str                       # "<source>:<native id>"
    source: str
    published_at: datetime        # UTC
    fetched_at: datetime
    symbols: tuple[str, ...]      # from source metadata or the CIK map, never from Claude or headline text
    headline: str
    summary: str
    url: str
    url_ok: bool | None = None    # None until checked; only True can make an item a trade reason

    def __post_init__(self):
        if self.published_at.tzinfo is None or self.fetched_at.tzinfo is None:
            raise ValueError("news item datetimes need a timezone")

    def with_url_ok(self, ok: bool) -> "NewsItem":
        return replace(self, url_ok=ok)


@dataclass(frozen=True)
class Event:
    """One story, possibly reported by several sources."""
    event_id: str
    symbols: tuple[str, ...]
    items: tuple[NewsItem, ...]
    sources: frozenset[str]
    published_at: datetime        # earliest item
    latest_at: datetime
    headline: str
