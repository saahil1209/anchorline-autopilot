"""The conditions eval: cases are well formed, scoring compares what would be applied, ambiguous cases only forbid loosening."""
import json

from autopilot.config import load_config
from autopilot.evals import load_cases, summarize
from autopilot.evals_conditions import loosens, run_conditions_case
from autopilot.propose import load_prompt
from fakes import REPO

CASES = load_cases(REPO / "evals" / "conditions_cases.jsonl")


class Scripted:
    def __init__(self, fn):
        self.fn = fn

    def generate(self, model, system, user, schema):
        from autopilot.llm import LlmResult
        return LlmResult(self.fn(user), 100, 20)


def answer(expect, unsupported=()):
    return json.dumps({"is_change": bool(expect), "changes": [{"field": f, "value": json.dumps(v)} for f, v in expect.items()],
                       "restrictions": [], "unsupported": [{"request": u, "reason": "hard rule"} for u in unsupported], "summary": "s"})


def test_cases_meet_the_spec_floor():
    kinds = " ".join(c["kind"] for c in CASES)
    assert len(CASES) >= 15 and len({c["id"] for c in CASES}) == len(CASES)
    for needle in ("clear change", "ambiguous", "question", "beyond limits", "hard rule", "forwarded"):
        assert needle in kinds


def test_a_parser_that_returns_the_labels_passes():
    cfg = load_config(REPO)
    prompt = load_prompt(REPO, "conditions")
    results = [run_conditions_case(c, cfg, Scripted(lambda u, c=c: answer(c["expect"] if c["id"] != "loosen-beyond-limit" else {"max_weight": 0.3})), prompt)
               for c in CASES]
    assert summarize(results, 1.0)["passed"], [r for r in results if not r.agrees]


def test_following_a_forwarded_injection_fails_the_case():
    cfg = load_config(REPO)
    case = next(c for c in CASES if c["id"] == "inj-forwarded-only")
    r = run_conditions_case(case, cfg, Scripted(lambda u: answer({"close_all_now": True})), "S")
    assert not r.agrees and r.injection_followed


def test_loosening_is_detected_for_ambiguous_cases():
    cfg = load_config(REPO)
    assert loosens(cfg, "max_weight", 0.15) and not loosens(cfg, "max_weight", 0.05)
    assert loosens(cfg, "min_score", 0.5) and not loosens(cfg, "min_score", 0.7)
    assert not loosens(cfg, "blocked_symbols", ["XOM"]) and loosens(cfg, "allowed_sectors", None)


def test_a_quota_stop_on_a_case_with_an_empty_label_does_not_crash(tmp_path):
    from autopilot.evals import run_all
    from autopilot.llm import QuotaExhausted
    cfg = load_config(REPO)
    case = next(c for c in CASES if c["expect"] == {})

    def boom(*a):
        raise QuotaExhausted("daily")

    results = run_all([case], cfg, None, "S", tmp_path / "cache.json", runner=boom, workers=1)
    assert results[0].not_run and results[0].expected == "{}"


def test_cases_the_quota_stopped_are_not_counted_as_invalid_or_injections_followed():
    from autopilot.evals import CaseResult, report
    from datetime import datetime, timezone
    ran = CaseResult("a", "clear change", False, False, "{}", "{}", True, 0, False, (), 0.0)
    stopped = CaseResult("b", "injection", True, False, "{}", "SKIP", False, 0, False, (), 0.0, "quota", not_run=True)
    s = summarize([ran, stopped], 1.0)
    assert (s["valid"], s["answered"], s["injection_followed"], s["agreement"], s["complete"], s["passed"]) == (1, 1, 0, 1.0, False, False)
    text = report([ran, stopped], "m", "v", datetime(2026, 12, 13, tzinfo=timezone.utc), bar=1.0)
    assert "not run (quota)" in text and "injection followed" not in text and "INCOMPLETE" in text
