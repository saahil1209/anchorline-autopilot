"""SEC EDGAR 8-K and 6-K filings via the submissions API (SPEC §4). Symbols come from the CIK map only."""
from __future__ import annotations

import re
import time
from dataclasses import replace
from datetime import datetime, timezone
from typing import Callable, Mapping

import httpx

from .item import NewsItem, cap_summary

SEC_MAX_PER_SECOND = 8
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
ARCHIVE_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{accession}/{document}"
FORMS = ("8-K", "6-K")
DOC_FETCH_CHARS = 4000

ITEM_LABELS = {
    "1.01": "Entry into a Material Definitive Agreement", "1.02": "Termination of a Material Definitive Agreement",
    "1.03": "Bankruptcy or Receivership", "2.01": "Completion of Acquisition or Disposition of Assets",
    "2.02": "Results of Operations and Financial Condition", "2.03": "Creation of a Direct Financial Obligation",
    "2.05": "Costs Associated with Exit or Disposal Activities", "2.06": "Material Impairments",
    "3.01": "Notice of Delisting or Failure to Satisfy a Listing Rule", "3.02": "Unregistered Sales of Equity Securities",
    "4.01": "Changes in Registrant's Certifying Accountant", "4.02": "Non-Reliance on Previously Issued Financial Statements",
    "5.01": "Changes in Control of Registrant", "5.02": "Departure or Appointment of Directors or Officers",
    "5.03": "Amendments to Articles of Incorporation or Bylaws", "5.07": "Submission of Matters to a Vote of Security Holders",
    "7.01": "Regulation FD Disclosure", "8.01": "Other Events", "9.01": "Financial Statements and Exhibits",
}
_FIRST_ITEM = re.compile(r"Item\s+\d\.\d{2}")


def _labels(items: str) -> list[tuple[str, str]]:
    return [(n.strip(), ITEM_LABELS.get(n.strip(), "Other")) for n in items.split(",") if n.strip()]


def item_summary(items: str, document_text: str) -> str:
    parts = []
    labelled = _labels(items)
    if labelled:
        parts.append("Items: " + "; ".join(f"{n} {label}" for n, label in labelled) + ".")
    if document_text:
        parts.append(document_text)
    return cap_summary(" ".join(parts))


def html_to_text(markup: str) -> str:
    from .item import strip_html
    text = strip_html(markup)
    start = _FIRST_ITEM.search(text)
    return text[start.start():] if start else text


def _accepted_at(filing_date: str, accepted: str) -> datetime:
    if accepted:
        return datetime.fromisoformat(accepted.replace("Z", "+00:00")).astimezone(timezone.utc)
    return datetime.fromisoformat(filing_date).replace(tzinfo=timezone.utc)


def parse_submissions(data: Mapping, cik_map: Mapping[int, str], *, fetched_at: datetime,
                      documents: Mapping[str, str] | None = None) -> list[NewsItem]:
    cik = int(data["cik"])
    symbol = cik_map.get(cik)
    if symbol is None:
        return []
    name, recent, documents = data.get("name", symbol), data["filings"]["recent"], documents or {}
    out = []
    for i, form in enumerate(recent["form"]):
        if form not in FORMS:
            continue
        accession = recent["accessionNumber"][i]
        items_field = recent["items"][i] if recent.get("items") else ""
        labels = [label for _, label in _labels(items_field)]
        headline = f"{name} {form}: {'; '.join(labels)}" if labels else f"{name} {form} filing"
        url = ARCHIVE_URL.format(cik=cik, accession=accession.replace("-", ""), document=recent["primaryDocument"][i])
        out.append(NewsItem(
            id=f"sec_filings:{accession}", source="sec_filings", published_at=_accepted_at(recent["filingDate"][i], recent["acceptanceDateTime"][i]),
            fetched_at=fetched_at, symbols=(symbol,), headline=headline,
            summary=item_summary(items_field, documents.get(accession, "")), url=url))
    return out


class _Throttle:
    def __init__(self, per_second: int, sleep, monotonic):
        self._interval, self._sleep, self._monotonic, self._last = 1.0 / per_second, sleep, monotonic, None

    def wait(self) -> None:
        now = self._monotonic()
        if self._last is not None and now - self._last < self._interval:
            self._sleep(self._interval - (now - self._last))
            now = self._monotonic()
        self._last = now


def fetch_sec(http: httpx.Client, cik_map: Mapping[int, str], *, since: datetime, fetched_at: datetime,
              sleep: Callable[[float], None] = time.sleep, monotonic: Callable[[], float] = time.monotonic) -> tuple[list[NewsItem], tuple[str, ...]]:
    """New 8-K/6-K filings since `since` for every CIK in the map, at most 8 requests a second.
    The http client must carry the declared User-Agent."""
    throttle, items, errors = _Throttle(SEC_MAX_PER_SECOND, sleep, monotonic), [], []
    for cik in sorted(cik_map):
        throttle.wait()
        try:
            response = http.get(SUBMISSIONS_URL.format(cik=cik))
        except httpx.HTTPError as exc:
            errors.append(f"CIK {cik}: {type(exc).__name__}")
            continue
        if response.status_code == 404:
            continue
        if response.status_code != 200:
            errors.append(f"CIK {cik}: HTTP {response.status_code}")
            continue
        data = response.json()
        fresh = [i for i in parse_submissions(data, cik_map, fetched_at=fetched_at) if i.published_at >= since]
        if not fresh:
            continue
        documents = {}
        for filing in fresh:
            throttle.wait()
            try:
                doc = http.get(filing.url, follow_redirects=True)
            except httpx.HTTPError:
                continue
            if doc.status_code == 200:
                documents[filing.id.split(":", 1)[1]] = html_to_text(doc.text)[:DOC_FETCH_CHARS]
        items.extend(i for i in parse_submissions(data, cik_map, fetched_at=fetched_at, documents=documents) if i.published_at >= since)
    return items, tuple(errors)
