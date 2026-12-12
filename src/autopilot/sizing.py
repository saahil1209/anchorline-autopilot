"""SPEC §5 step 10: the size of a buy is set in code, never by Claude."""
from .config import ActiveConditions, Sizing


def buy_weight(score: float, conditions: ActiveConditions, sizing: Sizing) -> float:
    if score >= sizing.high_conviction_score:
        return conditions.effective_high_conviction_weight
    return conditions.effective_target_weight


def size_buy(score: float, conditions: ActiveConditions, sizing: Sizing, equity: float) -> float:
    return round(buy_weight(score, conditions, sizing) * equity, 2)
