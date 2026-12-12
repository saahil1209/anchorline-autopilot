"""Turn raw items into events: age rule, universe filter, dedupe across sources, URL check (SPEC §4)."""
from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Callable, Mapping, Sequence
from urllib.parse import urlparse

import httpx

from ..config import News, SourceCfg
from ..logs import JsonlLog
from .item import CONTEXT_SOURCES, Event, NewsItem

SAME_STORY_WINDOW = timedelta(hours=6)
SAME_STORY_JACCARD = 0.5
URL_CHECK_WORKERS = 8
URL_TIMEOUT_S = 10.0
SEC_HOST_SUFFIX = "sec.gov"
SEC_URL_INTERVAL_S = 0.125
_STOP = frozenset("a an the of to and in on for with by as at after inc corp corporation ltd co company plc llc its is are".split())
_WORDS = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True)
class BuildResult:
    events: tuple[Event, ...]
    context: tuple[NewsItem, ...]
    dropped_outside_universe: int
    dropped_no_symbol: int
    too_old: int
    already_seen: int


def _tokens(headline: str) -> frozenset[str]:
    return frozenset(w for w in _WORDS.findall(headline.lower()) if w not in _STOP and len(w) > 1)


def _jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


def same_story(a: NewsItem, b: NewsItem) -> bool:
    if a.url and a.url == b.url:
        return True
    if not set(a.symbols) & set(b.symbols) or abs(a.published_at - b.published_at) >= SAME_STORY_WINDOW:
        return False
    return _jaccard(_tokens(a.headline), _tokens(b.headline)) >= SAME_STORY_JACCARD


def _cluster(items: Sequence[NewsItem]) -> list[list[NewsItem]]:
    clusters: list[list[NewsItem]] = []
    for item in sorted(items, key=lambda i: i.published_at):
        for cluster in clusters:
            if any(same_story(item, member) for member in cluster):
                if not any(m.source == item.source and item.url and m.url == item.url for m in cluster):
                    cluster.append(item)
                break
        else:
            clusters.append([item])
    return clusters


def _event(cluster: list[NewsItem]) -> Event:
    first = cluster[0]
    return Event(event_id=f"ev:{first.id}", symbols=tuple(sorted({s for i in cluster for s in i.symbols})), items=tuple(cluster),
                 sources=frozenset(i.source for i in cluster), published_at=min(i.published_at for i in cluster),
                 latest_at=max(i.published_at for i in cluster), headline=first.headline)


def build_events(items: Sequence[NewsItem], universe: Mapping[str, str], now: datetime, news_cfg: News, *,
                 seen_ids: frozenset[str] = frozenset()) -> BuildResult:
    max_age = timedelta(hours=news_cfg.max_age_hours)
    kept, context = [], []
    outside = no_symbol = too_old = already_seen = 0
    for item in items:
        if item.id in seen_ids:
            already_seen += 1
        elif now - item.published_at > max_age:
            too_old += 1
        elif item.source in CONTEXT_SOURCES:
            context.append(item)
        elif not item.symbols:
            no_symbol += 1
        else:
            inside = tuple(s for s in item.symbols if s in universe)
            if inside:
                kept.append(replace(item, symbols=inside))
            else:
                outside += 1
    events = sorted((_event(c) for c in _cluster(kept)), key=lambda e: e.latest_at, reverse=True)
    return BuildResult(tuple(events), tuple(context), outside, no_symbol, too_old, already_seen)


# ---- URL check ------------------------------------------------------------------------------

def _is_https(url: str) -> bool:
    return urlparse(url).scheme == "https"


def _fetch_ok(http: httpx.Client, url: str) -> bool:
    try:
        with http.stream("GET", url, follow_redirects=True, timeout=URL_TIMEOUT_S) as response:
            return response.status_code == 200
    except httpx.HTTPError:
        return False


def check_urls(items: Sequence[NewsItem], http: httpx.Client, *, sleep: Callable[[float], None] = time.sleep) -> list[NewsItem]:
    """Set url_ok on each item (True only for HTTP 200 over https). The client must carry the declared User-Agent.
    SEC links are fetched one at a time to stay inside SEC's request limit."""
    urls = {i.url for i in items if i.url and _is_https(i.url)}
    sec = sorted(u for u in urls if (urlparse(u).hostname or "").endswith(SEC_HOST_SUFFIX))
    others = sorted(urls - set(sec))
    results: dict[str, bool] = {}
    with ThreadPoolExecutor(max_workers=URL_CHECK_WORKERS) as pool:
        results.update(zip(others, pool.map(lambda u: _fetch_ok(http, u), others)))
    for url in sec:
        results[url] = _fetch_ok(http, url)
        sleep(SEC_URL_INTERVAL_S)
    return [i.with_url_ok(results.get(i.url, False)) for i in items]


def can_be_reason(item: NewsItem, sources: Mapping[str, SourceCfg], disabled: frozenset[str]) -> bool:
    cfg = sources.get(item.source)
    return bool(cfg and cfg.can_be_reason and item.source not in disabled and item.url_ok is True and _is_https(item.url))


def event_reason_sources(event: Event, sources: Mapping[str, SourceCfg], disabled: frozenset[str]) -> frozenset[str]:
    return frozenset(i.source for i in event.items if can_be_reason(i, sources, disabled))


def write_items(log: JsonlLog, items: Sequence[NewsItem], *, run_id: str) -> None:
    for i in items:
        log.append("news", {"run_id": run_id, "id": i.id, "source": i.source, "published_at": i.published_at.isoformat(),
                            "fetched_at": i.fetched_at.isoformat(), "symbols": list(i.symbols), "headline": i.headline,
                            "summary": i.summary, "url": i.url, "url_ok": i.url_ok})


def check_event_urls(built: BuildResult, http: httpx.Client, *, sleep: Callable[[float], None] = time.sleep) -> BuildResult:
    """Run the URL check on every item in the events (macro context is never a reason, so it is not checked)."""
    unique = {i.id: i for e in built.events for i in e.items}
    checked = {i.id: i for i in check_urls(list(unique.values()), http, sleep=sleep)}
    events = tuple(replace(e, items=tuple(checked[i.id] for i in e.items)) for e in built.events)
    return replace(built, events=events)
