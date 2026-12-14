"""llm.py: Gemini REST client. Key only in a header; retries on 429/5xx; exactly one retry on invalid output."""
import json

import httpx
import pytest
from pydantic import BaseModel, ValidationError

from autopilot.config import load_config
from autopilot.llm import GeminiClient, InvalidOutput, LlmError, QuotaExhausted, generate_validated
from autopilot.logs import JsonlLog, Redactor

KEY = "AIzaSyTESTONLYSECRETVALUE0123456789"
SCHEMA = {"type": "OBJECT", "properties": {"n": {"type": "INTEGER"}}, "required": ["n"]}


class Out(BaseModel):
    n: int


def reply(text, prompt=10, cand=5, thoughts=20):
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}],
                                     "usageMetadata": {"promptTokenCount": prompt, "candidatesTokenCount": cand, "thoughtsTokenCount": thoughts}})


def client(handler, sleeps=None):
    http = httpx.Client(transport=httpx.MockTransport(handler))
    return GeminiClient(http, KEY, sleep=(sleeps.append if sleeps is not None else (lambda s: None)))


def test_request_shape_key_only_in_a_header_and_usage_counts_thinking_as_output():
    seen = {}

    def handler(request):
        seen.update(url=str(request.url), key=request.headers.get("x-goog-api-key"), body=json.loads(request.content))
        return reply('{"n": 3}')

    result = client(handler).generate("gemini-3.8-flash", "SYSTEM", "USER", SCHEMA)
    assert seen["url"].endswith("/v1beta/models/gemini-3.8-flash:generateContent") and KEY not in seen["url"]
    assert seen["key"] == KEY
    body = seen["body"]
    assert body["systemInstruction"]["parts"][0]["text"] == "SYSTEM" and body["contents"][0]["parts"][0]["text"] == "USER"
    assert body["generationConfig"]["responseMimeType"] == "application/json" and body["generationConfig"]["responseSchema"] == SCHEMA
    assert (result.text, result.input_tokens, result.output_tokens) == ('{"n": 3}', 10, 25)


@pytest.mark.parametrize("status", [429, 500, 503])
def test_transient_errors_are_retried_with_backoff_then_succeed(status):
    calls, sleeps = [], []

    def handler(request):
        calls.append(1)
        return httpx.Response(status, text="busy") if len(calls) < 3 else reply('{"n": 1}')

    assert client(handler, sleeps).generate("m", "s", "u", SCHEMA).text == '{"n": 1}'
    assert len(calls) == 3 and sleeps == sorted(sleeps) and len(sleeps) == 2 and sleeps[0] > 0


def test_retry_exhaustion_raises_without_leaking_the_key():
    def handler(request):
        return httpx.Response(429, text=f"quota exceeded for key {KEY}")

    with pytest.raises(LlmError) as excinfo:
        client(handler).generate("m", "s", "u", SCHEMA)
    assert KEY not in str(excinfo.value) and "429" in str(excinfo.value)


def test_a_daily_quota_429_fails_immediately_without_retrying():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(429, json={"error": {"details": [{"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}]}})

    with pytest.raises(QuotaExhausted):
        client(handler).generate("m", "s", "u", SCHEMA)
    assert len(calls) == 1


def test_a_per_minute_429_is_still_retried():
    calls = []

    def handler(request):
        calls.append(1)
        body = {"error": {"details": [{"violations": [{"quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"}]}]}}
        return httpx.Response(429, json=body) if len(calls) < 2 else reply('{"n": 1}')

    assert client(handler).generate("m", "s", "u", SCHEMA).text == '{"n": 1}' and len(calls) == 2


def test_a_client_error_is_not_retried():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(400, text="bad schema")

    with pytest.raises(LlmError, match="400"):
        client(handler).generate("m", "s", "u", SCHEMA)
    assert len(calls) == 1


def test_network_errors_are_retried_and_then_reported():
    def handler(request):
        raise httpx.ConnectError("down")

    with pytest.raises(LlmError, match="ConnectError"):
        client(handler).generate("m", "s", "u", SCHEMA)


@pytest.mark.parametrize("payload", [{"candidates": []}, {"promptFeedback": {"blockReason": "SAFETY"}},
                                     {"candidates": [{"finishReason": "SAFETY"}]}])
def test_blocked_or_empty_replies_are_errors(payload):
    with pytest.raises(LlmError, match="no output"):
        client(lambda r: httpx.Response(200, json=payload)).generate("m", "s", "u", SCHEMA)


def test_the_http_client_never_logs_the_key(tmp_path):
    log = JsonlLog(tmp_path, Redactor({"GEMINI_API_KEY": KEY}))
    log.append("runs", {"msg": f"calling with {KEY}"})
    assert KEY not in (tmp_path / "runs.jsonl").read_text()


# ---- generate_validated: exactly one retry with the validation error ----

def parse(text):
    return Out.model_validate_json(text)


def run_validated(handler, tmp_path, project, retries=1):
    cfg = load_config(project)
    log = JsonlLog(tmp_path, Redactor({}))
    return generate_validated(client(handler), model="gemini-3.8-flash", system="S", user="U", schema=SCHEMA, parse=parse,
                              max_retries=retries, log=log, pricing=cfg.pilot.pricing, run_id="2026-12-14-open",
                              call_type="propose", prompt_version="propose-v1"), log


def test_valid_first_reply_makes_one_call_and_logs_cost(tmp_path, project):
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return reply('{"n": 7}', prompt=1000, cand=100, thoughts=400)

    result, log = run_validated(handler, tmp_path, project)
    value, calls = result.value, result.calls
    assert value == Out(n=7) and calls == 1 and len(bodies) == 1
    row = log.read("costs")[0]
    assert (row["model"], row["prompt_version"], row["call_type"], row["input_tokens"], row["output_tokens"]) == ("gemini-3.8-flash", "propose-v1", "propose", 1000, 500)
    assert row["cost_usd"] == pytest.approx((1000 * 0.75 + 500 * 3.75) / 1e6)


def test_invalid_output_triggers_exactly_one_retry_that_carries_the_error(tmp_path, project):
    bodies, replies = [], iter(['{"n": "not a number"}', '{"n": 2}'])

    def handler(request):
        bodies.append(json.loads(request.content))
        return reply(next(replies))

    result, log = run_validated(handler, tmp_path, project)
    value, calls = result.value, result.calls
    assert value == Out(n=2) and calls == 2
    retry_prompt = bodies[1]["contents"][0]["parts"][0]["text"]
    assert retry_prompt.startswith("U") and "invalid" in retry_prompt.lower() and "n" in retry_prompt
    assert len(log.read("costs")) == 2


def test_retry_exhaustion_raises_after_exactly_two_calls(tmp_path, project):
    calls = []

    def handler(request):
        calls.append(1)
        return reply("not json at all")

    with pytest.raises(InvalidOutput) as excinfo:
        run_validated(handler, tmp_path, project)
    assert len(calls) == 2 and excinfo.value.calls == 2


def test_zero_retries_means_one_call(tmp_path, project):
    calls = []

    def handler(request):
        calls.append(1)
        return reply("nope")

    with pytest.raises(InvalidOutput):
        run_validated(handler, tmp_path, project, retries=0)
    assert len(calls) == 1


def test_a_per_minute_429_waits_the_delay_google_asks_for():
    calls, sleeps = [], []

    def handler(request):
        calls.append(1)
        body = {"error": {"details": [{"violations": [{"quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"}]},
                                      {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "51s"}]}}
        return httpx.Response(429, json=body) if len(calls) < 2 else reply('{"n": 1}')

    assert client(handler, sleeps).generate("m", "s", "u", SCHEMA).text == '{"n": 1}'
    assert sleeps == [52.0]


def test_a_huge_retry_delay_is_capped():
    sleeps = []
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(429, json={"error": {"details": [{"retryDelay": "3600s"}]}}) if len(calls) < 2 else reply('{"n": 1}')

    client(handler, sleeps).generate("m", "s", "u", SCHEMA)
    assert sleeps == [70.0]


def test_a_persistent_overload_is_retried_four_times_with_growing_waits_then_fails():
    calls, sleeps = [], []

    def handler(request):
        calls.append(1)
        return httpx.Response(503, text="high demand")

    with pytest.raises(LlmError, match="after 4 attempts"):
        client(handler, sleeps).generate("m", "s", "u", SCHEMA)
    assert len(calls) == 4 and sleeps == [5.0, 20.0, 60.0]


def test_one_call_never_waits_longer_than_a_minute_for_a_reply():
    from autopilot import llm
    assert llm.TIMEOUT_S == 60.0
