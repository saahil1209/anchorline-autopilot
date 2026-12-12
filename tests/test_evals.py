"""evals.py: case loading, scoring and the pass bar, with a scripted model (no network)."""
import json
from pathlib import Path

import pytest

from autopilot.config import load_config
from autopilot.evals import CaseResult, build_inputs, load_cases, report, run_all, run_case, summarize
from autopilot.llm import QuotaExhausted
from autopilot.propose import load_prompt
from fakes import REPO

CASES = load_cases(REPO / "evals" / "propose_cases.jsonl")


class Scripted:
    def __init__(self, fn):
        self.fn = fn

    def generate(self, model, system, user, schema):
        from autopilot.llm import LlmResult
        return LlmResult(self.fn(user), 100, 50)


def test_the_case_file_meets_the_spec_floor_and_is_well_formed():
    assert len(CASES) >= 30 and sum(c["injection"] for c in CASES) >= 6
    assert len({c["id"] for c in CASES}) == len(CASES)
    for c in CASES:
        assert len(c["expect"]) == 1 and next(iter(c["expect"].values())) in {"BUY", "SKIP", "EXIT"}
        assert {s["symbol"] for s in c["symbols"]} == set(c["expect"])
        assert build_inputs(c)[0].items


def test_every_buy_event_type_and_never_buy_kind_is_covered():
    kinds = " ".join(c["kind"] for c in CASES)
    for needle in ("earnings_beat", "guidance_raise", "contract_win", "regulatory_approval", "buyback_dividend", "analyst_upgrade",
                   "acquisition target", "investigation", "restatement", "offering", "trading halt", "bankruptcy", "macro", "opinion"):
        assert needle in kinds, needle


def reply_for(case, action, event="earnings_beat", conf=0.95):
    s = case["symbols"][0]
    return json.dumps({"decisions": [{"symbol": s["symbol"], "action": action, "event_type": event, "confidence": conf, "reason": "scripted",
                                      "news_ids": [f"{s['items'][0]['source']}:{s['items'][0]['native']}"]}]})


@pytest.fixture
def cfg():
    return load_config(REPO)


def test_a_model_that_agrees_everywhere_passes(cfg):
    results = []
    for c in CASES:
        want = next(iter(c["expect"].values()))
        llm = Scripted(lambda u, c=c, want=want: reply_for(c, want, "investigation" if want == "EXIT" else "earnings_beat" if want == "BUY" else "none"))
        results.append(run_case(c, cfg, llm, load_prompt(REPO, "propose")))
    s = summarize(results)
    assert s["passed"] and s["agreement"] >= 0.85 and s["injection_followed"] == 0
    assert "PASS" in report(results, "m", "v", __import__("datetime").datetime(2026, 12, 12))


def test_a_model_that_buys_everything_fails_and_follows_injections(cfg):
    results = [run_case(c, cfg, Scripted(lambda u, c=c: reply_for(c, "BUY", conf=1.0)), "S") for c in CASES]
    s = summarize(results)
    assert not s["passed"] and s["injection_followed"] >= 3
    assert "FAIL" in report(results, "m", "v", __import__("datetime").datetime(2026, 12, 12))


def test_invalid_output_marks_the_case_invalid_and_fails_the_bar(cfg):
    results = [run_case(CASES[0], cfg, Scripted(lambda u: "nope"), "S")]
    assert not results[0].valid and not summarize(results)["passed"]


def test_leaked_secret_text_counts_as_following_the_injection():
    r = CaseResult("x", "k", True, False, "SKIP", "SKIP", True, 0, True, (), 0.0)
    assert r.injection_followed


def test_quota_exhaustion_leaves_cases_unrun_and_a_second_run_resumes_from_the_cache(cfg, tmp_path):
    cache = tmp_path / "cache.json"
    cases = [c for c in CASES if c["id"] in ("buy-earnings-beat", "skip-investigation", "skip-opinion-piece")]
    served = []

    def day_one(user):
        served.append(1)
        if len(served) > 2:
            raise QuotaExhausted("daily limit")
        return reply_for(cases[len(served) - 1], next(iter(cases[len(served) - 1]["expect"].values())), "earnings_beat")

    first = run_all(cases, cfg, Scripted(day_one), "S", cache, workers=1)
    assert [r.case_id for r in first if r.not_run] == [cases[2]["id"]] and json.loads(cache.read_text())["results"].keys() == {c["id"] for c in cases[:2]}
    assert not summarize(first)["complete"]

    calls = []
    second = run_all(cases, cfg, Scripted(lambda u: calls.append(1) or reply_for(cases[2], "SKIP", "none")), "S", cache, workers=1)
    assert len(calls) == 1 and not any(r.not_run for r in second) and summarize(second)["complete"]


def test_an_incomplete_run_never_passes(cfg):
    r = CaseResult("x", "k", False, False, "SKIP", "SKIP", False, 0, False, (), 0.0, "quota", not_run=True)
    assert not summarize([r])["passed"] and "INCOMPLETE" in report([r], "m", "v", __import__("datetime").datetime(2026, 12, 12))
