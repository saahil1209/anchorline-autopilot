"""S7 report: every section renders, quiet days explain, the summary is guarded, subjects and sends are locked down."""
import json

import pytest

from autopilot.halt import create_halt
from autopilot.logs import JsonlLog, Redactor
from autopilot.mailbox import MailError
from autopilot.report import build_summary, render_report, report_subject, send_report
from autopilot.report_data import build_report_data
from fakes import REPO
from job_helpers import ScriptedLlm
from mail_helpers import FakeSmtp
from report_helpers import AS_OF, URL_E, make_pilot, put, utc

ENV = {"EMAIL_ADDRESS": "autopilot@gmail.com", "EMAIL_APP_PASSWORD": "abcdabcdabcdabcd", "REPORT_TO": "squad_1@pg27.mesaschool.co"}
TEMPLATE_SUMMARY_MARK = "Equity is"


@pytest.fixture
def world(project):
    import shutil
    shutil.copytree(REPO / "prompts", project / "prompts")
    cfg, d = make_pilot(project)
    data = build_report_data(cfg, d, as_of=AS_OF)
    return cfg, d, data, JsonlLog(d, Redactor({}))


def good_summary(data):
    return json.dumps({"summary": f"One position was bought and one sold, and equity is ${data.numbers.equity:,.0f}."})


def test_every_section_renders_in_html_and_text(world):
    _, _, data, _ = world
    out = render_report(data, "A summary.", dashboard_url="https://example.github.io/pilot/")
    for heading in ("Numbers", "Trades since the last report", "Earlier trades", "Sources", "Conditions", "Next session", "Summary", "Run health"):
        assert heading in out.html and heading.upper() in out.text.upper(), heading
    assert "Alerts" in out.html                                                  # the fixture has a missed run and ignored mail
    assert "https://example.github.io/pilot/" in out.html and "https://example.github.io/pilot/" in out.text


def test_trades_show_reason_linked_headline_source_and_rule(world):
    _, _, data, _ = world
    out = render_report(data, "S", dashboard_url=None)
    assert f'<a href="{URL_E}">Echo Health wins FDA approval</a>' in out.html and "regulatory approval" in out.html and "alpaca_news" in out.html
    assert URL_E in out.text and "take_profit" in out.text and "take_profit" in out.html


def test_a_day_without_alerts_has_no_alerts_section(project):
    cfg, d = make_pilot(project)
    (d / "inbox.jsonl").write_text("")
    put(d, "runs", utc(15, 17, 40), run_id="2026-12-15-midday", job="midday", status="done", errors=[], warnings=[])
    data = build_report_data(cfg, d, as_of=AS_OF)
    assert data.alerts == ()
    out = render_report(data, "S", dashboard_url=None)
    assert "Alerts" not in out.html and "ALERTS" not in out.text.upper()


def test_a_quiet_day_says_no_trades_because(project):
    cfg, d = make_pilot(project, quiet=True)
    out = render_report(build_report_data(cfg, d, as_of=AS_OF), "S", dashboard_url=None)
    assert "No trades because" in out.html and "FFF" in out.html and "chase" in out.html and "items reviewed" in out.text.lower()


def test_html_is_escaped_and_single_column_for_phones(world):
    _, d, data, _ = world
    nasty = render_report(data, "<script>alert(1)</script>", dashboard_url=None)
    assert "<script>" not in nasty.html and "&lt;script&gt;" in nasty.html
    assert 'name="viewport"' in nasty.html and "max-width" in nasty.html and "<table" not in nasty.html


def test_subject_has_the_day_counts_and_equity(world):
    _, _, data, _ = world
    assert report_subject(data) == "Anchorline pilot, Wed 16 Dec: 1 bought, 1 sold, equity $100,400 (+0.40%)"


def test_final_report_subject_says_final(project):
    cfg, d = make_pilot(project)
    assert report_subject(build_report_data(cfg, d, as_of=AS_OF, final=True)).startswith("Anchorline pilot FINAL, Wed 16 Dec")


# ---- the summary and numberGuard ----------------------------------------------------------------

def test_a_guarded_summary_is_used(world):
    cfg, _, data, log = world
    text, source, misses = build_summary(cfg, data, ScriptedLlm(good_summary(data)), log, run_id="2026-12-16-report")
    assert source == "claude" and misses == () and "$100,400" in text


def test_an_invented_number_falls_back_to_the_template_and_is_logged(world):
    cfg, d, data, log = world
    bad = json.dumps({"summary": "Equity is $100,400, up 7.3% on the pilot."})
    text, source, misses = build_summary(cfg, data, ScriptedLlm(bad), log, run_id="2026-12-16-report")
    assert source == "template" and misses == ("7.3",) and "7.3" not in text and "$100,400" in text
    row = [r for r in log.read("reports") if r["run_id"] == "2026-12-16-report"][0]
    assert row["summary_source"] == "template" and row["guard_misses"] == ["7.3"]


@pytest.mark.parametrize("llm", [ScriptedLlm(error=RuntimeError("quota")), ScriptedLlm("not json", "still not json")])
def test_a_model_failure_falls_back_to_the_template(world, llm):
    cfg, _, data, log = world
    text, source, _ = build_summary(cfg, data, llm, log, run_id="2026-12-16-report")
    assert source == "template" and "$100,400" in text


def test_the_model_sees_the_computed_facts_and_the_summary_prompt(world):
    cfg, _, data, log = world
    llm = ScriptedLlm(good_summary(data))
    build_summary(cfg, data, llm, log, run_id="2026-12-16-report")
    assert "100,400" in llm.requests[0] and "<facts" in llm.requests[0]


def test_summary_cost_is_logged(world):
    cfg, _, data, log = world
    build_summary(cfg, data, ScriptedLlm(good_summary(data)), log, run_id="2026-12-16-report")
    assert [c["call_type"] for c in log.read("costs")][-1] == "summary" and log.read("costs")[-1]["model"] == "gemini-3.5-flash"


# ---- sending ------------------------------------------------------------------------------------

def test_the_report_goes_only_to_report_to_as_html_and_text(world):
    _, d, data, _ = world
    smtp = FakeSmtp()
    send_report(ENV, render_report(data, "S", dashboard_url=None), data, data_dir=d, smtp=smtp)
    msg, = smtp.sent
    assert msg["To"] == ENV["REPORT_TO"] and msg["Cc"] is None and msg["Bcc"] is None
    assert msg.get_body(("plain",)) is not None and msg.get_body(("html",)) is not None


def test_sending_refuses_without_report_to_or_with_two_recipients(world):
    _, d, data, _ = world
    out = render_report(data, "S", dashboard_url=None)
    for report_to in (None, "", "a@x.com,b@y.com"):
        env = {k: v for k, v in ENV.items() if k != "REPORT_TO"}
        if report_to is not None:
            env["REPORT_TO"] = report_to
        smtp = FakeSmtp()
        with pytest.raises(MailError):
            send_report(env, out, data, data_dir=d, smtp=smtp)
        assert smtp.sent == []


def test_a_halted_report_starts_with_halted_and_says_why(world):
    _, d, data, _ = world
    create_halt(d, "drawdown 10.4% below peak")
    data = build_report_data(world[0], d, as_of=AS_OF)
    smtp = FakeSmtp()
    send_report(ENV, render_report(data, "S", dashboard_url=None), data, data_dir=d, smtp=smtp)
    assert smtp.sent[0]["Subject"].startswith("[HALTED] ") and "drawdown 10.4% below peak" in smtp.sent[0].get_body(("plain",)).get_content()


def test_a_report_with_a_failed_run_starts_with_error(project):
    cfg, d = make_pilot(project, extra_alert=True)
    data = build_report_data(cfg, d, as_of=AS_OF)
    smtp = FakeSmtp()
    send_report(ENV, render_report(data, "S", dashboard_url=None), data, data_dir=d, smtp=smtp)
    assert smtp.sent[0]["Subject"].startswith("[ERROR] ")
