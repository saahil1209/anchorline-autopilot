"""S5 smoke test: a one-share buy and sell on the TEST account, through the gate, logged apart from the pilot."""
import json
import shutil

import pytest

from autopilot.config import load_config
from autopilot.halt import create_halt
from autopilot.logs import JsonlLog, Redactor
from autopilot.smoke import load_smoke_settings, run_smoke
from fakes import REPO, FakeTradingClient
from job_helpers import MON_OPEN, UNIVERSE_CSV, JobBroker, ScriptedLlm, buy_reply, news_item, services

TEST_ACCOUNT = "PA3EXAMPLE"
# What config/smoke.yaml held while the live smoke test was pending. The file was deleted after the test passed (14 Dec 2026).
SMOKE_YAML = """account_env: ALPACA_TEST_ACCOUNT_NUMBER
data_dir: data/smoke
shares: 1
"""


@pytest.fixture
def cfg(project):
    (project / "config" / "universe.csv").write_text(UNIVERSE_CSV)
    (project / "config" / "smoke.yaml").write_text(SMOKE_YAML)
    shutil.copytree(REPO / "prompts", project / "prompts")
    return load_config(project)


def env(pin=TEST_ACCOUNT):
    return {"ALPACA_TEST_ACCOUNT_NUMBER": pin} if pin else {}


def go(cfg, *, svc=None, pin=TEST_ACCOUNT, client=None):
    client = client or FakeTradingClient(account_number=TEST_ACCOUNT)
    svc = svc or services(items=[news_item()], llm=ScriptedLlm(buy_reply()))
    built = []
    result = run_smoke(cfg, env(pin), MON_OPEN, client, lambda *a: built.append(1) or svc)
    return result, svc, built


def smoke_log(cfg):
    return JsonlLog(cfg.root / "data" / "smoke", Redactor({}))


@pytest.mark.parametrize("pin", [None, "PA3PILOTACCOUNT"])
def test_it_refuses_any_account_but_the_test_account(cfg, pin):
    result, svc, built = go(cfg, pin=pin)
    assert not result.ok and built == [] and "ALPACA_TEST_ACCOUNT_NUMBER" in result.lines[0]


def test_it_refuses_while_halted(cfg):
    create_halt(cfg.root / "data", "test")
    result, svc, built = go(cfg)
    assert not result.ok and built == [] and "HALT" in result.lines[0]


def test_it_refuses_when_the_market_is_closed(cfg):
    svc = services(broker=JobBroker(market_open=False), items=[news_item()], llm=ScriptedLlm(buy_reply()))
    result, svc, built = go(cfg, svc=svc)
    assert not result.ok and svc.broker.submitted == [] and "closed" in " ".join(result.lines)


def test_one_share_is_bought_and_sold_through_the_gate_and_logged_apart(cfg):
    result, svc, built = go(cfg)
    assert result.ok, result.lines
    sent = svc.broker.submitted
    assert [(s[0], s[1]) for s in sent] == [("buy", "AAA"), ("sell", "AAA")]
    assert sent[0][4] == 100.0                                        # one share at $100, as notional
    assert sent[0][2] == "ap-2026-12-14-smoke-buy-AAA-buy" and sent[1][2] == "ap-2026-12-14-smoke-sell-AAA-sell"
    assert svc.broker.positions() == {}
    log = smoke_log(cfg)
    assert [r["event"] for r in log.read("positions")] == ["open", "close"]
    assert [g["mode"] for g in log.read("gate")] == ["normal", "blocked", "exits_only"]   # buy, rerun, sell (close_all_now: D30)
    assert not (cfg.root / "data" / "positions.jsonl").exists()        # the pilot's logs are untouched
    assert any("rerun" in line and "nothing sent" in line for line in result.lines)
    assert any("orders match Alpaca" in line for line in result.lines)


def test_a_second_run_sends_nothing_new(cfg):
    svc = services(items=[news_item()], llm=ScriptedLlm(buy_reply(), buy_reply()))
    go(cfg, svc=svc)
    result, svc, built = go(cfg, svc=svc)
    assert len(svc.broker.submitted) == 2


def test_without_a_model_buy_it_falls_back_to_the_newest_verified_item(cfg):
    svc = services(items=[news_item("BBB", native="n7", headline="Beta Corp wins contract")],
                   llm=ScriptedLlm(json.dumps({"decisions": []})))
    result, svc, built = go(cfg, svc=svc)
    assert result.ok and [(s[0], s[1]) for s in svc.broker.submitted] == [("buy", "BBB"), ("sell", "BBB")]
    opened = smoke_log(cfg).read("positions")[0]
    assert opened["citations"] == [{"source": "prnewswire", "url": "https://example.com/n7"}] and "fallback" in opened["reason"]


def test_no_verified_news_at_all_means_no_smoke_buy(cfg):
    svc = services(items=[], llm=ScriptedLlm())
    result, svc, built = go(cfg, svc=svc)
    assert not result.ok and svc.broker.submitted == [] and "no verified news" in " ".join(result.lines)


def test_a_buy_that_does_not_fill_is_reported(cfg):
    svc = services(broker=JobBroker(behaviour={"AAA": "never"}), items=[news_item()], llm=ScriptedLlm(buy_reply()))
    result, svc, built = go(cfg, svc=svc)
    assert not result.ok and "did not fill" in " ".join(result.lines)


def test_the_settings_file_names_the_test_account_and_a_separate_data_dir(project):
    (project / "config" / "smoke.yaml").write_text(SMOKE_YAML)
    s = load_smoke_settings(project)
    assert s.account_env == "ALPACA_TEST_ACCOUNT_NUMBER" and s.data_dir == "data/smoke" and s.shares == 1


def test_rehearsal_refuses_while_the_market_is_open(cfg):
    from autopilot.smoke import rehearse
    svc = services(items=[news_item()], llm=ScriptedLlm(buy_reply()))
    result = rehearse(cfg, env(), MON_OPEN, FakeTradingClient(account_number=TEST_ACCOUNT), lambda *a: svc)
    assert not result.ok and svc.broker.submitted == [] and "closed" in result.lines[0]


def test_rehearsal_runs_the_whole_path_and_sends_nothing(cfg):
    from autopilot.smoke import rehearse
    svc = services(broker=JobBroker(market_open=False), items=[news_item()], llm=ScriptedLlm(buy_reply()))
    result = rehearse(cfg, env(), MON_OPEN, FakeTradingClient(account_number=TEST_ACCOUNT), lambda *a: svc)
    text = "\n".join(result.lines)
    assert result.ok and svc.broker.submitted == [] and "AAA" in text and "gate mode: blocked" in text
    assert not (cfg.root / "data" / "news.jsonl").exists()
