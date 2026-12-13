"""run.py: every mode, the quiet exits, paper assertion at startup, secrets never printed or logged."""
import pytest
import yaml

from autopilot.clients import NotPaperAccount
from autopilot.halt import create_halt
from autopilot.logs import JsonlLog, Redactor
from autopilot.run import build_parser, run
from fakes import (
    LIVE_URL, MON, MON_CLOSE, MON_MIDDAY, MON_NIGHT, MON_OPEN, SECRET_GEMINI, SECRET_KEY, SECRET_SECRET,
    FakeTradingClient, env_with_secrets,
)

SECRETS = (SECRET_KEY, SECRET_SECRET, SECRET_GEMINI)


def runs(project):
    return JsonlLog(project / "data", Redactor({})).read("runs")


def test_outside_the_window_exits_quietly_without_touching_the_broker(project, capsys):
    result = run("open", root=project, env={}, now=MON_NIGHT, trading_client=None)
    assert (result.status, result.reason, result.exit_code) == ("skipped", "outside_window", 0)
    assert capsys.readouterr().out == ""
    assert runs(project) == []


def fake_services(**kw):
    from job_helpers import services
    built = services(**kw)
    return lambda cfg, env, client: built


def test_in_window_trading_job_runs_the_pipeline_and_records_the_run(project):
    client = FakeTradingClient(trading_days={MON})
    result = run("open", root=project, env=env_with_secrets(), now=MON_OPEN, trading_client=client, services=fake_services())
    assert (result.status, result.exit_code, result.run_id) == ("done", 0, "2026-12-14-open")
    assert "submit_order" not in client.calls
    row = runs(project)[0]
    assert row["status"] == "done" and row["mode"] == "normal" and row["orders"] == 0


@pytest.mark.parametrize("pin", [None, "PA3SOMEONEELSE"])
def test_a_missing_or_wrong_account_pin_sends_nothing(project, pin, capsys):
    env = {k: v for k, v in env_with_secrets().items() if k != "ALPACA_ACCOUNT_NUMBER"} | ({"ALPACA_ACCOUNT_NUMBER": pin} if pin else {})
    client = FakeTradingClient(trading_days={MON})
    called = []
    result = run("open", root=project, env=env, now=MON_OPEN, trading_client=client,
                 services=lambda *a: called.append(1))
    assert (result.status, result.exit_code, result.reason) == ("error", 2, "account_pin") and called == []
    assert "ALPACA_ACCOUNT_NUMBER" in capsys.readouterr().err


def test_dry_run_reports_the_account_pin(project, capsys):
    client = FakeTradingClient(trading_days={MON})
    env = {k: v for k, v in env_with_secrets().items() if k != "ALPACA_ACCOUNT_NUMBER"}
    run("dry-run", root=project, env=env, now=MON_OPEN, trading_client=client)
    assert "account pin: ALPACA_ACCOUNT_NUMBER is not set" in capsys.readouterr().out


def test_a_services_failure_is_an_error_and_sends_nothing(project):
    client = FakeTradingClient(trading_days={MON})

    def broken(*a):
        raise RuntimeError("data client down")

    result = run("open", root=project, env=env_with_secrets(), now=MON_OPEN, trading_client=client, services=broken)
    assert (result.status, result.reason) == ("error", "services") and "submit_order" not in client.calls


@pytest.mark.parametrize("job,now", [("report", None), ("mark", None)])
def test_report_and_mark_modes_run_as_stubs_in_their_windows(project, job, now):
    from datetime import datetime, timezone
    when = {"report": datetime(2026, 12, 14, 13, 30, tzinfo=timezone.utc), "mark": datetime(2026, 12, 14, 21, 15, tzinfo=timezone.utc)}[job]
    client = FakeTradingClient(trading_days={MON})
    result = run(job, root=project, env=env_with_secrets(), now=when, trading_client=client)
    assert result.status == "stub"


def test_inbox_mode_runs_without_the_broker_and_records_counts(project):
    from datetime import datetime, timezone
    from autopilot.inbox import InboxReport
    seen = []
    result = run("inbox", root=project, env={}, now=datetime(2026, 12, 13, 12, 5, tzinfo=timezone.utc), trading_client=None,
                 inbox=lambda *a: seen.append(1) or InboxReport(processed=1, applied=1))
    assert (result.status, result.exit_code, result.run_id) == ("done", 0, "2026-12-13-inbox-07") and seen == [1]
    assert runs(project)[0]["applied"] == 1


def test_inbox_mode_reports_mailbox_errors_without_crashing(project):
    from datetime import datetime, timezone
    result = run("inbox", root=project, env={}, now=datetime(2026, 12, 13, 12, 5, tzinfo=timezone.utc), trading_client=None)
    assert result.status == "done" and result.exit_code == 1 and "EMAIL_ADDRESS" in result.reason


def test_every_trading_run_checks_the_inbox_first_and_a_change_applies_in_that_run(project):
    from autopilot.inbox import InboxReport

    def inbox(cfg, env, log, now, data_dir):
        log.append("conditions", {"id": "email-x", "effective_at": now.isoformat(), "changes": [{"field": "pause_new_buys", "value": True}]})
        return InboxReport(processed=1, applied=1)

    client = FakeTradingClient(trading_days={MON})
    result = run("open", root=project, env=env_with_secrets(), now=MON_OPEN, trading_client=client, services=fake_services(), inbox=inbox)
    assert result.status == "done" and runs(project)[-1]["mode"] == "exits_only"


def test_an_inbox_failure_never_stops_a_trading_run(project):
    def broken(*a):
        raise RuntimeError("imap exploded")

    client = FakeTradingClient(trading_days={MON})
    result = run("open", root=project, env=env_with_secrets(), now=MON_OPEN, trading_client=client, services=fake_services(), inbox=broken)
    assert result.status == "done" and any("imap exploded" in w for w in runs(project)[-1]["warnings"])


def test_holiday_and_closed_market_are_skipped(project):
    holiday = FakeTradingClient(trading_days=())
    assert run("open", root=project, env=env_with_secrets(), now=MON_OPEN, trading_client=holiday).reason == "not_a_trading_day"
    closed = FakeTradingClient(trading_days={MON}, is_open=False)
    assert run("midday", root=project, env=env_with_secrets(), now=MON_MIDDAY, trading_client=closed).reason == "market_closed"
    assert "submit_order" not in holiday.calls + closed.calls


def test_a_slot_that_already_ran_is_skipped_before_any_api_call(project):
    JsonlLog(project / "data", Redactor({})).append("runs", {"run_id": "2026-12-14-close", "job": "close", "status": "done"})
    client = FakeTradingClient(trading_days={MON})
    result = run("close", root=project, env=env_with_secrets(), now=MON_CLOSE, trading_client=client)
    assert (result.status, result.reason) == ("skipped", "already_ran")
    assert client.calls == []


def test_non_paper_account_exits_and_nothing_is_sent(project):
    client = FakeTradingClient(base_url=LIVE_URL, trading_days={MON})
    with pytest.raises(NotPaperAccount):
        run("open", root=project, env=env_with_secrets(), now=MON_OPEN, trading_client=client)
    assert "submit_order" not in client.calls


def test_unreadable_conditions_mean_exits_only_not_a_crash(project):
    (project / "data" / "conditions.jsonl").write_text("{not json\n")
    client = FakeTradingClient(trading_days={MON})
    result = run("open", root=project, env=env_with_secrets(), now=MON_OPEN, trading_client=client, services=fake_services())
    assert result.status == "done" and result.exit_code == 1 and "conditions unreadable" in result.reason
    row = runs(project)[0]
    assert row["mode"] == "exits_only" and any("conditions" in e for e in row["errors"])


def test_errors_are_logged_and_printed_without_secrets(project, capsys):
    client = FakeTradingClient(trading_days={MON}, account_error=RuntimeError(f"401 for key {SECRET_KEY} / {SECRET_SECRET}"))
    result = run("open", root=project, env=env_with_secrets(), now=MON_OPEN, trading_client=client)
    assert (result.status, result.exit_code) == ("error", 1)
    captured = capsys.readouterr()
    everything = captured.out + captured.err + "".join(p.read_text() for p in (project / "data").glob("*.jsonl"))
    assert not any(secret in everything for secret in SECRETS)
    assert runs(project)[0]["status"] == "error"


def test_invalid_config_exits_with_code_2_and_names_the_file(project, capsys):
    path = project / "config" / "pilot.yaml"
    data = yaml.safe_load(path.read_text())
    data["risk"]["max_weight"] = 5
    path.write_text(yaml.safe_dump(data))
    result = run("open", root=project, env=env_with_secrets(), now=MON_OPEN, trading_client=FakeTradingClient())
    assert result.exit_code == 2
    assert "pilot.yaml" in capsys.readouterr().err


def test_dry_run_prints_the_paper_account_status_and_no_secrets(project, capsys):
    client = FakeTradingClient(trading_days={MON})
    result = run("dry-run", root=project, env=env_with_secrets(), now=MON_OPEN, trading_client=client)
    out = capsys.readouterr().out
    assert result.exit_code == 0
    assert "paper account confirmed" in out
    assert "ACTIVE" in out and "100,000.00" in out
    assert "HALT: none" in out
    assert "max_weight" in out
    assert "gate mode: blocked (market is closed)" in out or "gate mode: normal" in out
    assert "no orders" in out
    assert not any(secret in out for secret in SECRETS)
    assert "submit_order" not in client.calls


def test_dry_run_reports_a_halt(project, capsys):
    create_halt(project / "data", "drawdown")
    run("dry-run", root=project, env=env_with_secrets(), now=MON_OPEN, trading_client=FakeTradingClient())
    assert "HALT: present (drawdown)" in capsys.readouterr().out


def test_dry_run_without_keys_prints_the_local_checks_then_explains(project, capsys):
    result = run("dry-run", root=project, env={}, now=MON_OPEN, trading_client=None)
    captured = capsys.readouterr()
    assert result.exit_code == 2
    assert "config: ok" in captured.out
    assert "ALPACA_API_KEY" in captured.err


def test_parser_accepts_every_mode():
    for job in ("report", "open", "midday", "close", "mark", "inbox", "dry-run"):
        assert build_parser().parse_args([job]).job == job
