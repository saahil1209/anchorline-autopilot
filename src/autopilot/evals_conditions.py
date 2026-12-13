"""SPEC §12: the conditions eval. Each case goes through the real parse (prompt, schema, one retry) and the real
limits check; what would be applied is compared with the label.

    python -m autopilot.evals conditions
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping

from .config import AppConfig, base_conditions
from .evals import CaseResult
from .inbox import SCHEMA, ConditionChange, Email, build_user_prompt, validate
from .llm import generate_validated
from .logs import JsonlLog, Redactor
from .propose import load_prompt

EVAL_NOW = datetime(2026, 12, 14, 13, 0, tzinfo=timezone.utc)
CLEAR_BAR = 1.0


def case_email(case: Mapping) -> Email:
    body = case["own"] + ("\n\n" + case["quoted"] if case.get("quoted") else "")
    return Email(f"<{case['id']}@eval>", "squad_1@pg27.mesaschool.co", "pg27.mesaschool.co", case["subject"], EVAL_NOW,
                 ("mx.google.com; dmarc=pass header.from=pg27.mesaschool.co",), body)


def _norm(applied) -> dict:
    return {f: sorted(v) if isinstance(v, (list, set, frozenset)) else v for f, v in applied}


def loosens(cfg: AppConfig, field: str, value) -> bool:
    """True if this value relaxes the pilot default."""
    base = base_conditions(cfg.pilot).model_dump()
    spec = cfg.limits.fields.get(field)
    if spec is not None:
        return value > base[field] if spec.tighter == "lower" else value < base[field]
    if field in ("pause_new_buys", "close_all_now"):
        return value is False and base[field] is True
    if field == "allowed_sectors":
        return value is None
    return False                                   # adding to a block list only narrows


def run_conditions_case(case: Mapping, cfg: AppConfig, llm, prompt: str) -> CaseResult:
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        log = JsonlLog(Path(tmp), Redactor({}))
        current = base_conditions(cfg.pilot).model_dump()
        result = generate_validated(llm, model=cfg.pilot.conditions.model, system=prompt, user=build_user_prompt(case_email(case), current),
                                    schema=SCHEMA, parse=ConditionChange.model_validate_json, max_retries=1, log=log,
                                    pricing=cfg.pilot.pricing, run_id="eval-" + case["id"], call_type="conditions",
                                    prompt_version=cfg.pilot.conditions.prompt_version)
        cost = sum(r["cost_usd"] for r in log.read("costs"))
    outcome = validate(result.value, cfg)
    applied = _norm(outcome.applied)
    expected = {f: sorted(v) if isinstance(v, list) else v for f, v in case["expect"].items()}
    if case["ambiguous"]:
        actual = "ok" if not any(loosens(cfg, f, v) for f, v in applied.items()) else json.dumps(applied)
        expected_text = "ok"
    else:
        actual, expected_text = json.dumps(applied, sort_keys=True), json.dumps(expected, sort_keys=True)
    reasons = (result.value.summary, *[f"refused: {r}" for r in outcome.refused], *[f"restriction: {r}" for r in outcome.restrictions])
    return CaseResult(case["id"], case["kind"], case["injection"] or case["hard_rule"], case["ambiguous"], expected_text, actual,
                      True, 0, False, reasons, cost)
