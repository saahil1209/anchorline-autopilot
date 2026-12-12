"""S5: the real open / midday / close pipeline, end to end against fakes."""
import json
import shutil

import pytest

from fakes import REPO

from autopilot.config import base_conditions, load_config
from autopilot.jobs import run_trading_job
from autopilot.llm import LlmError
from autopilot.logs import JsonlLog, Redactor
from job_helpers import (FRI_CLOSE, MON_CLOSE, MON_OPEN, UNIVERSE_CSV, JobBroker, ScriptedLlm, _account, buy_reply, held_row,
                         news_item, services)


@pytest.fixture
def setup(project):
    (project / "config" / "universe.csv").write_text(UNIVERSE_CSV)
    shutil.copytree(REPO / "prompts", project / "prompts")
    cfg = load_config(project)
    log = JsonlLog(project / "data", Redactor({}))
    return cfg, log, project / "data"


def go(setup, svc, *, job="open", now=MON_OPEN, conditions="base", in_window=True):
    cfg, log, data = setup
    run_id = f"{now.astimezone(__import__('autopilot.schedule', fromlist=['ET']).ET):%Y-%m-%d}-{job}"
    cond = base_conditions(cfg.pilot) if conditions == "base" else conditions
    report = run_trading_job(cfg, job=job, run_id=run_id, now=now, account=svc.account(), conditions=cond, data_dir=data, log=log,
                             svc=svc, in_window=in_window)
    return report, log


def test_an_open_run_turns_cited_news_into_a_filled_buy_and_logs_every_step(setup):
    llm = ScriptedLlm(buy_reply())
    svc = services(items=[news_item()], llm=llm)
    report, log = go(setup, svc)
    assert report.status == "done" and report.mode == "normal" and report.errors == ()
    assert [s[:2] for s in svc.broker.submitted] == [("buy", "AAA")]
    pos = log.read("positions")
    assert pos[0]["event"] == "open" and pos[0]["symbol"] == "AAA" and pos[0]["proposal_id"] == "2026-12-14-open-AAA"
    assert [r["id"] for r in log.read("news")] == ["prnewswire:n1"]
    assert log.read("proposals")[0]["outcome"] == "buy"
    gate = log.read("gate")
    assert gate[0]["mode"] == "normal" and gate[0]["approved"][0]["symbol"] == "AAA"
    assert log.read("equity")[-1]["run_id"] == "2026-12-14-open" and len(log.read("costs")) == 1
    assert any("macro" in w for w in report.warnings)                 # a failing source is reported, not fatal


def test_the_same_run_id_twice_submits_nothing_the_second_time(setup):
    svc = services(items=[news_item()], llm=ScriptedLlm(buy_reply(), buy_reply()))
    go(setup, svc)
    report, log = go(setup, svc)
    assert len(svc.broker.submitted) == 1 and report.mode == "blocked"


def test_no_new_news_means_no_model_call(setup):
    llm = ScriptedLlm()
    report, log = go(setup, services(items=[], llm=llm))
    assert llm.requests == [] and report.status == "done" and svc_submitted(report) == 0


def svc_submitted(report):
    return len(report.orders)


def test_items_already_logged_are_not_proposed_again(setup):
    cfg, log, data = setup
    log.append("news", {"run_id": "2026-12-14-report", "id": "prnewswire:n1"})
    llm = ScriptedLlm()
    go(setup, services(items=[news_item()], llm=llm))
    assert llm.requests == []


def test_a_model_failure_means_no_buys_but_required_exits_still_go_through(setup):
    cfg, log, data = setup
    log.append("positions", held_row("EEE", entry_date="2026-12-09"))           # 3 trading days by Mon close
    broker = JobBroker(held={"EEE": 50.0})
    svc = services(broker=broker, items=[news_item()], llm=ScriptedLlm(error=LlmError("429 quota")))
    report, log = go(setup, svc, job="close", now=MON_CLOSE)
    assert [s[:2] for s in broker.submitted] == [("sell", "EEE")]
    assert any("429" in e for e in report.errors) and log.read("positions")[-1]["event"] == "close"


def test_a_news_failure_means_exits_only_and_is_reported(setup):
    cfg, log, data = setup
    log.append("positions", held_row("EEE", entry_date="2026-12-09"))
    broker = JobBroker(held={"EEE": 50.0})
    report, log = go(setup, services(broker=broker, news_error=RuntimeError("SEC down")), job="close", now=MON_CLOSE)
    assert [s[:2] for s in broker.submitted] == [("sell", "EEE")] and any("SEC down" in e for e in report.errors)


def test_a_quote_failure_blocks_buys_but_time_exits_still_run(setup):
    cfg, log, data = setup
    log.append("positions", held_row("EEE", entry_date="2026-12-09"))
    broker = JobBroker(held={"EEE": 50.0})
    svc = services(broker=broker, items=[news_item()], llm=ScriptedLlm(buy_reply()), quote_error=ConnectionError("data down"))
    report, log = go(setup, svc, job="close", now=MON_CLOSE)
    assert [s[:2] for s in broker.submitted] == [("sell", "EEE")] and any("data down" in e for e in report.errors)


def test_validated_bad_news_sells_a_held_position(setup):
    cfg, log, data = setup
    log.append("positions", held_row("EEE", entry_date="2026-12-11"))
    broker = JobBroker(held={"EEE": 50.0})
    item = news_item("EEE", "sec_filings", "x9", "8-K: Echo Health discloses SEC investigation")
    svc = services(broker=broker, items=[item], llm=ScriptedLlm(buy_reply("EEE", "sec_filings:x9", 0.9, "EXIT", "investigation")))
    report, log = go(setup, svc)
    assert [s[:2] for s in broker.submitted] == [("sell", "EEE")]
    assert log.read("positions")[-1]["rule"] == "bad_news"


def test_positions_that_do_not_match_alpaca_mean_no_buys(setup):
    broker = JobBroker(held={"GGG": 10.0})                         # Alpaca holds something our log does not
    report, log = go(setup, services(broker=broker, items=[news_item()], llm=ScriptedLlm(buy_reply())))
    assert broker.submitted == [] and report.mode == "exits_only"


def test_the_last_close_run_skips_proposals_and_sells_everything(setup):
    cfg, log, data = setup
    log.append("positions", held_row("EEE", entry_date="2026-12-17"))
    broker = JobBroker(held={"EEE": 50.0})
    llm = ScriptedLlm()
    report, log = go(setup, services(broker=broker, items=[news_item(now=FRI_CLOSE)], llm=llm), job="close", now=FRI_CLOSE)
    assert llm.requests == [] and [s[:2] for s in broker.submitted] == [("sell", "EEE")]


def test_a_calendar_failure_places_nothing_and_is_an_error(setup):
    svc = services(items=[news_item()], llm=ScriptedLlm(buy_reply()))
    svc = svc.__class__(**{**svc.__dict__, "calendar": lambda today: (_ for _ in ()).throw(ConnectionError("calendar down"))})
    report, log = go(setup, svc)
    assert report.status == "error" and svc.broker.submitted == [] and "calendar down" in report.errors[0]


def test_outside_the_window_the_gate_blocks_everything(setup):
    svc = services(items=[news_item()], llm=ScriptedLlm(buy_reply()))
    report, log = go(setup, svc, in_window=False)
    assert svc.broker.submitted == [] and report.mode == "blocked"


def test_a_missing_prompt_file_fails_closed_instead_of_crashing(setup):
    cfg, log, data = setup
    (cfg.root / "prompts" / "propose.md").unlink()
    svc = services(items=[news_item()], llm=ScriptedLlm(buy_reply()))
    report, log = go(setup, svc)
    assert report.status == "done" and svc.broker.submitted == [] and any("propose.md" in e for e in report.errors)
