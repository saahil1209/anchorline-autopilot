"""Source trust (SPEC §4, R9): a Beta score per source, updated from closed trades. Pure functions."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

Counts = Mapping[str, tuple[int, int]]   # source -> (wins, losses)


@dataclass(frozen=True)
class TradeOutcome:
    trade_id: str
    symbol: str
    return_pct: float
    spy_return_pct: float
    sources: tuple[str, ...]


def trust_score(prior: float, strength: float, wins: int, losses: int) -> float:
    a, b = prior * strength, (1 - prior) * strength
    return (a + wins) / (a + b + wins + losses)


def is_win(outcome: TradeOutcome) -> bool:
    """A win beats SPY over the same hold; a tie is not a win."""
    return outcome.return_pct > outcome.spy_return_pct


def apply_outcome(counts: Counts, outcome: TradeOutcome) -> dict[str, tuple[int, int]]:
    updated = dict(counts)
    win = is_win(outcome)
    for source in dict.fromkeys(outcome.sources):
        wins, losses = updated.get(source, (0, 0))
        updated[source] = (wins + 1, losses) if win else (wins, losses + 1)
    return updated


def update_rows(outcome: TradeOutcome, *, run_id: str) -> list[dict]:
    win = is_win(outcome)
    return [{"run_id": run_id, "trade_id": outcome.trade_id, "symbol": outcome.symbol, "source": source, "win": win,
             "return_pct": outcome.return_pct, "spy_return_pct": outcome.spy_return_pct}
            for source in dict.fromkeys(outcome.sources)]


def counts_from_rows(rows: Sequence[Mapping]) -> dict[str, tuple[int, int]]:
    counts: dict[str, tuple[int, int]] = {}
    for row in rows:
        wins, losses = counts.get(row["source"], (0, 0))
        counts[row["source"]] = (wins + 1, losses) if row["win"] else (wins, losses + 1)
    return counts


def trust_table(sources, counts: Counts, strength: float) -> dict[str, float]:
    """Current trust for every source that has a prior (context-only sources have none)."""
    return {name: trust_score(cfg.prior_trust, strength, *counts.get(name, (0, 0)))
            for name, cfg in sources.items() if cfg.prior_trust is not None}


def reason_allowed(cited: Sequence[str], table: Mapping[str, float], floor: float) -> bool:
    """A source below the floor cannot be the only reason for a buy; it needs a second source."""
    usable = {source for source in cited if source in table}
    if not usable:
        return False
    if len(usable) >= 2:
        return True
    return table[next(iter(usable))] >= floor
