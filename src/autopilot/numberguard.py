"""numberGuard (SPEC §10, hard rule 8): every number in Claude's summary must match a value in the day's data."""
from __future__ import annotations

import re
from typing import Iterable

_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
_TOLERANCE = 1e-9


def _clean(token: str) -> str:
    return token.replace(",", "")


def extract_numbers(text: str) -> list[float]:
    return [float(_clean(t)) for t in _NUMBER.findall(text)]


def _decimals(token: str) -> int:
    return len(token.split(".", 1)[1]) if "." in token else 0


def check_summary(text: str, known: Iterable[float]) -> list[str]:
    """The numbers in `text` that match nothing in `known` at the precision shown (empty list means the text passes)."""
    values = [abs(float(v)) for v in known]
    bad = []
    for raw in _NUMBER.findall(text):
        token = _clean(raw).rstrip(".")
        shown, places = float(token), _decimals(token)
        if not any(abs(round(v, places) - shown) < _TOLERANCE for v in values):
            bad.append(token)
    return bad
