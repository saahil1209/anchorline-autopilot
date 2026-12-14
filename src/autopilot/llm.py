"""Gemini REST client (D29). The key goes only in a request header. Transient errors are retried;
invalid output gets exactly `max_retries` more tries, each carrying the validation error."""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable, Mapping, TypeVar

import httpx

from .logs import JsonlLog, log_llm_call

BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
TIMEOUT_S = 60.0                 # one call; two models at four attempts each must fit the 20-minute job limit
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
BACKOFF_S = (5.0, 20.0, 60.0)    # waits between the four attempts (14 Dec: 25 s of patience was too little for an overloaded model)
MAX_RETRY_DELAY_S = 70.0         # a per-minute 429 says how long to wait (RetryInfo); never wait longer than this
T = TypeVar("T")


class LlmError(Exception):
    """The model could not be reached or returned nothing usable."""


class QuotaExhausted(LlmError):
    """A daily quota is spent: retrying cannot help, so fail at once."""


class InvalidOutput(Exception):
    def __init__(self, message: str, calls: int, input_tokens: int, output_tokens: int, cost_usd: float):
        super().__init__(message)
        self.calls, self.input_tokens, self.output_tokens, self.cost_usd = calls, input_tokens, output_tokens, cost_usd


@dataclass(frozen=True)
class LlmResult:
    text: str
    input_tokens: int
    output_tokens: int      # includes thinking tokens, which Google bills as output


@dataclass(frozen=True)
class Validated:
    value: object
    calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: float


def _retry_delay(response: httpx.Response) -> float | None:
    """Seconds from Google's RetryInfo detail ("51s"), if present."""
    try:
        details = response.json().get("error", {}).get("details", [])
    except ValueError:
        return None
    for d in details:
        delay = str(d.get("retryDelay", ""))
        if delay.endswith("s"):
            try:
                return float(delay[:-1])
            except ValueError:
                return None
    return None


class GeminiClient:
    def __init__(self, http: httpx.Client, api_key: str, *, sleep: Callable[[float], None] = time.sleep):
        self._http, self._key, self._sleep = http, api_key, sleep

    @classmethod
    def create(cls, api_key: str) -> "GeminiClient":
        return cls(httpx.Client(timeout=TIMEOUT_S), api_key)

    def _scrub(self, text: str) -> str:
        return text.replace(self._key, "[key]")[:300]

    def generate(self, model: str, system: str, user: str, schema: Mapping) -> LlmResult:
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"responseMimeType": "application/json", "responseSchema": schema},
        }
        url = f"{BASE_URL}/models/{model}:generateContent"
        last = "no attempt made"
        for attempt in range(len(BACKOFF_S) + 1):
            try:
                response = self._http.post(url, json=body, headers={"x-goog-api-key": self._key})
            except httpx.HTTPError as exc:
                last = f"{type(exc).__name__}: {self._scrub(str(exc))}"
            else:
                if response.status_code == 200:
                    return self._parse(response.json())
                last = f"HTTP {response.status_code}: {self._scrub(response.text)}"
                if response.status_code == 429 and "PerDay" in response.text:
                    raise QuotaExhausted(f"Gemini daily quota exhausted: {last}")
                if response.status_code not in RETRY_STATUSES:
                    raise LlmError(f"Gemini request failed: {last}")
                wait = _retry_delay(response) if response.status_code == 429 else None
                if wait is not None and attempt < len(BACKOFF_S):
                    self._sleep(min(wait + 1.0, MAX_RETRY_DELAY_S))
                    continue
            if attempt < len(BACKOFF_S):
                self._sleep(BACKOFF_S[attempt])
        raise LlmError(f"Gemini request failed after {len(BACKOFF_S) + 1} attempts: {last}")

    @staticmethod
    def _parse(data: Mapping) -> LlmResult:
        candidates = data.get("candidates") or []
        parts = (candidates[0].get("content") or {}).get("parts") or [] if candidates else []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        if not text:
            reason = (candidates[0].get("finishReason") if candidates else None) or (data.get("promptFeedback") or {}).get("blockReason") or "empty reply"
            raise LlmError(f"Gemini returned no output ({reason})")
        usage = data.get("usageMetadata") or {}
        return LlmResult(text, int(usage.get("promptTokenCount", 0)),
                         int(usage.get("candidatesTokenCount", 0)) + int(usage.get("thoughtsTokenCount", 0)))


def generate_validated(client, *, model: str, system: str, user: str, schema: Mapping, parse: Callable[[str], T], max_retries: int,
                       log: JsonlLog, pricing, run_id: str, call_type: str, prompt_version: str) -> Validated:
    """Call, validate with `parse`, and retry up to `max_retries` times with the validation error. Fails closed."""
    prompt, tokens_in, tokens_out, cost = user, 0, 0, 0.0
    error = ""
    for attempt in range(max_retries + 1):
        result = client.generate(model, system, prompt, schema)
        record = log_llm_call(log, pricing, run_id=run_id, call_type=call_type, model=model, prompt_version=prompt_version,
                              input_tokens=result.input_tokens, output_tokens=result.output_tokens)
        tokens_in, tokens_out, cost = tokens_in + result.input_tokens, tokens_out + result.output_tokens, cost + record["cost_usd"]
        try:
            return Validated(parse(result.text), attempt + 1, tokens_in, tokens_out, cost)
        except ValueError as exc:
            error = " ".join(str(exc).split())[:600]
            prompt = f"{user}\n\nYour previous reply was invalid: {error}\nReply again with valid JSON only, matching the schema."
    raise InvalidOutput(f"output still invalid after {max_retries + 1} calls: {error}", max_retries + 1, tokens_in, tokens_out, cost)
