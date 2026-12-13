"""JSONL log writer with secret redaction, plus the LLM cost logger (CLAUDE.md hard rules 9 and 10)."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from .config import ConfigError, ModelPrice

REDACTED = "[REDACTED]"
SECRET_ENV_VARS = ("ALPACA_API_KEY", "ALPACA_SECRET_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "EMAIL_APP_PASSWORD")
MIN_SECRET_LENGTH = 6
_KEY_SHAPES = (re.compile(r"sk-ant-[A-Za-z0-9_\-]{8,}"), re.compile(r"AIza[0-9A-Za-z_\-]{16,}"))
_STREAM = re.compile(r"^[a-z][a-z_]*$")
TOKENS_PER_MILLION = 1_000_000


class Redactor:
    def __init__(self, env: Mapping[str, str]):
        values = {env[name] for name in SECRET_ENV_VARS if len(env.get(name, "")) >= MIN_SECRET_LENGTH}
        self._secrets = tuple(sorted(values, key=len, reverse=True))

    def text(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, REDACTED)
        for shape in _KEY_SHAPES:
            text = shape.sub(REDACTED, text)
        return text

    def value(self, obj: Any) -> Any:
        """A redacted copy; the input is never modified."""
        if isinstance(obj, str):
            return self.text(obj)
        if isinstance(obj, Mapping):
            return {self.text(str(key)): self.value(item) for key, item in obj.items()}
        if isinstance(obj, (list, tuple, set, frozenset)):
            return [self.value(item) for item in obj]
        return obj


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class JsonlLog:
    def __init__(self, data_dir: Path, redactor: Redactor, clock: Callable[[], datetime] = _utc_now):
        self._dir = data_dir
        self._redactor = redactor
        self._clock = clock

    @property
    def directory(self) -> Path:
        return self._dir

    def _path(self, stream: str) -> Path:
        if not _STREAM.match(stream):
            raise ValueError(f"invalid log stream name: {stream!r}")
        return self._dir / f"{stream}.jsonl"

    def append(self, stream: str, record: Mapping[str, Any]) -> dict:
        path = self._path(stream)
        safe = self._redactor.value({"ts": self._clock().isoformat(), **record})
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(safe, default=str, ensure_ascii=False) + "\n")
        return safe

    def read(self, stream: str) -> list[dict]:
        path = self._path(stream)
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def estimate_cost(pricing: Mapping[str, ModelPrice], model: str, input_tokens: int, output_tokens: int) -> float:
    price = pricing.get(model)
    if price is None:
        raise ConfigError(f"no price for model '{model}' in pilot.yaml pricing")
    return (input_tokens * price.input + output_tokens * price.output) / TOKENS_PER_MILLION


def log_llm_call(
    log: JsonlLog, pricing: Mapping[str, ModelPrice], *, run_id: str, call_type: str, model: str,
    prompt_version: str, input_tokens: int, output_tokens: int,
) -> dict:
    cost = estimate_cost(pricing, model, input_tokens, output_tokens)
    return log.append("costs", {
        "run_id": run_id, "call_type": call_type, "model": model, "prompt_version": prompt_version,
        "input_tokens": input_tokens, "output_tokens": output_tokens, "cost_usd": round(cost, 6),
    })
