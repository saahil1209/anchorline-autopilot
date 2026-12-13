"""D27: PR Newswire's feed shows about 20 items, so older ones roll off between trading runs. The hourly inbox job stores the
universe items it sees (not yet proposed), and each trading run adds the stored ones to what it collects."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Collection, Mapping

import httpx

from ..config import AppConfig
from ..logs import JsonlLog
from . import prnewswire
from .item import NewsItem


def sweep_prnewswire(http: httpx.Client, universe: Collection[str], log: JsonlLog, now: datetime, *, max_age_hours: int) -> int:
    """Store new, recent items that mention a universe symbol. Raises on a feed error. Returns how many were stored."""
    stored = {r["id"] for r in log.read("news")}
    cutoff = now - timedelta(hours=max_age_hours)
    count = 0
    for item in prnewswire.fetch(http, fetched_at=now):
        symbols = [s for s in item.symbols if s in universe]
        if item.id in stored or item.published_at < cutoff or not symbols:
            continue
        log.append("news", {"run_id": f"{now.date().isoformat()}-sweep", "id": item.id, "source": item.source, "published_at": item.published_at.isoformat(),
                            "fetched_at": item.fetched_at.isoformat(), "symbols": symbols, "headline": item.headline, "summary": item.summary,
                            "url": item.url, "url_ok": None, "proposed": False})
        stored.add(item.id)
        count += 1
    return count


def stored_unproposed(log: JsonlLog, now: datetime, *, max_age_hours: int) -> list[NewsItem]:
    """Items stored but never put to the model (swept, or left over from a run that failed before proposing)."""
    rows = log.read("news")
    seen = {r["id"] for r in rows if r.get("proposed", True)}
    cutoff = now - timedelta(hours=max_age_hours)
    out: dict[str, NewsItem] = {}
    for r in rows:
        if r.get("proposed", True) or r["id"] in seen or r["id"] in out or not r.get("published_at"):
            continue
        published = datetime.fromisoformat(r["published_at"])
        if published < cutoff:
            continue
        out[r["id"]] = NewsItem(id=r["id"], source=r["source"], published_at=published, fetched_at=datetime.fromisoformat(r["fetched_at"]),
                                symbols=tuple(r["symbols"]), headline=r["headline"], summary=r.get("summary", ""), url=r.get("url", ""), url_ok=r.get("url_ok"))
    return list(out.values())


def run_sweep(cfg: AppConfig, env: Mapping[str, str], log: JsonlLog, now: datetime) -> int:
    from ..trading import load_universe_rows
    universe = {r.symbol for r in load_universe_rows(cfg.root / cfg.pilot.universe_file)}
    with httpx.Client(headers={"User-Agent": env.get("SEC_USER_AGENT", "")}, timeout=20, follow_redirects=True) as http:
        return sweep_prnewswire(http, universe, log, now, max_age_hours=cfg.pilot.news.max_age_hours)
