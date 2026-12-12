"""Hard rules 9 and 10: log everything, and secrets never appear in logs."""
from datetime import datetime, timezone

import pytest

from autopilot.config import ConfigError, load_config
from autopilot.logs import JsonlLog, Redactor, estimate_cost, log_llm_call

SECRET = "PKTESTSECRETVALUE123"
NOW = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)


def make_log(tmp_path, env=None):
    return JsonlLog(tmp_path, Redactor(env or {"ALPACA_API_KEY": SECRET}), clock=lambda: NOW)


def test_secret_values_never_reach_the_file(tmp_path):
    log = make_log(tmp_path)
    log.append("runs", {"msg": f"failed with {SECRET}", "nested": {"k": [SECRET, "fine"]}, SECRET: "as a key"})
    text = (tmp_path / "runs.jsonl").read_text()
    assert SECRET not in text
    assert "fine" in text


def test_key_shaped_strings_are_redacted_even_when_not_in_the_environment(tmp_path):
    log = make_log(tmp_path)
    log.append("runs", {"msg": "token sk-ant-api03-ZZZZZZZZZZZZ and AIzaSyZZZZZZZZZZZZZZZZZZZZ leaked"})
    assert "sk-ant" not in (tmp_path / "runs.jsonl").read_text() and "AIza" not in (tmp_path / "runs.jsonl").read_text()


def test_every_secret_variable_is_covered(tmp_path):
    env = {"ALPACA_API_KEY": "AAAA1111xx", "ALPACA_SECRET_KEY": "BBBB2222yy", "GEMINI_API_KEY": "CCCC3333zz", "EMAIL_APP_PASSWORD": "DDDD4444ww"}
    log = make_log(tmp_path, env)
    log.append("runs", {"all": " ".join(env.values())})
    text = (tmp_path / "runs.jsonl").read_text()
    assert not any(v in text for v in env.values())


def test_append_adds_a_timestamp_and_does_not_mutate_the_input(tmp_path):
    record = {"run_id": "2026-12-14-open"}
    saved = make_log(tmp_path).append("runs", record)
    assert record == {"run_id": "2026-12-14-open"}
    assert saved["ts"] == NOW.isoformat()
    assert make_log(tmp_path).read("runs") == [saved]


def test_stream_names_cannot_escape_the_data_directory(tmp_path):
    with pytest.raises(ValueError):
        make_log(tmp_path).append("../outside", {})


def test_missing_stream_reads_as_empty(tmp_path):
    assert make_log(tmp_path).read("proposals") == []


def test_llm_call_cost_is_computed_and_logged(project, tmp_path):
    pricing = load_config(project).pilot.pricing
    assert estimate_cost(pricing, "gemini-3.8-flash", 1000, 500) == pytest.approx(0.002625)
    record = log_llm_call(make_log(tmp_path), pricing, run_id="2026-12-14-open", call_type="propose",
                             model="gemini-3.8-flash", prompt_version="propose-v1", input_tokens=15000, output_tokens=3000)
    assert record["cost_usd"] == pytest.approx(0.0225)
    stored = make_log(tmp_path).read("costs")[0]
    assert (stored["model"], stored["prompt_version"], stored["input_tokens"], stored["output_tokens"]) == ("gemini-3.8-flash", "propose-v1", 15000, 3000)


def test_unpriced_model_is_an_error_not_a_free_call(project):
    with pytest.raises(ConfigError, match="gemini-unknown"):
        estimate_cost(load_config(project).pilot.pricing, "gemini-unknown", 1, 1)
