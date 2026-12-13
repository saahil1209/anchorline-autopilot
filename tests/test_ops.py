"""S8 hardening: the inbox sweep job, timeouts, a mailbox login failure, a dashboard failure, and the dashboard command."""
import imaplib
import socket
from datetime import datetime, timezone

import pytest

from autopilot.dashboard import main as dashboard_main
from autopilot.halt import create_halt
from autopilot.inbox import check_inbox
from autopilot.logs import JsonlLog, Redactor
from autopilot.run import apply_network_timeout, run
from fakes import MON_OPEN, FakeTradingClient, env_with_secrets
from mail_helpers import FakeSmtp
from report_helpers import make_pilot, utc

SUN_NOON = datetime(2026, 12, 13, 17, 5, tzinfo=timezone.utc)
MAIL_ENV = {**env_with_secrets(), "EMAIL_ADDRESS": "autopilot@gmail.com", "EMAIL_APP_PASSWORD": "abcdabcdabcdabcd", "REPORT_TO": "squad_1@pg27.mesaschool.co"}


def runs(project):
    return JsonlLog(project / "data", Redactor({})).read("runs")


def test_the_inbox_job_also_sweeps_pr_newswire_and_records_how_many(project):
    from autopilot.inbox import InboxReport
    seen = []
    result = run("inbox", root=project, env={}, now=SUN_NOON, trading_client=None, inbox=lambda *a: InboxReport(), sweep=lambda *a: seen.append(1) or 3)
    assert result.status == "done" and seen == [1] and runs(project)[-1]["swept"] == 3


def test_a_failing_sweep_is_a_warning_not_an_error(project):
    from autopilot.inbox import InboxReport

    def broken(*a):
        raise RuntimeError("feed down")

    result = run("inbox", root=project, env={}, now=SUN_NOON, trading_client=None, inbox=lambda *a: InboxReport(), sweep=broken)
    assert (result.status, result.exit_code) == ("done", 0) and "feed down" in runs(project)[-1]["warnings"][0]


def test_a_gmail_login_failure_is_reported_and_changes_nothing(project, monkeypatch):
    import shutil
    from autopilot.config import load_config
    from fakes import REPO
    shutil.copytree(REPO / "prompts", project / "prompts")
    cfg = load_config(project)

    class Refused:
        def __init__(self, env):
            raise imaplib.IMAP4.error("[AUTHENTICATIONFAILED] Invalid credentials")

    monkeypatch.setattr("autopilot.mailbox.GmailInbox", Refused)
    log = JsonlLog(project / "data", Redactor({}))
    report = check_inbox(cfg, MAIL_ENV, log, SUN_NOON, project / "data")
    assert report.errors and "AUTHENTICATIONFAILED" in report.errors[0] and report.processed == 0
    assert not (project / "data" / "conditions.jsonl").exists()


def test_a_trading_run_still_goes_ahead_when_the_mailbox_login_fails(project):
    from job_helpers import services

    def refused(cfg, env, log, now, data_dir):
        from autopilot.inbox import InboxReport
        return InboxReport(errors=("inbox: error: [AUTHENTICATIONFAILED]",))

    client = FakeTradingClient(trading_days={MON_OPEN.date()})
    result = run("open", root=project, env=env_with_secrets(), now=MON_OPEN, trading_client=client, services=lambda *a: services(), inbox=refused)
    assert result.status == "done" and "AUTHENTICATIONFAILED" in runs(project)[-1]["warnings"][0]


def test_a_dashboard_failure_is_recorded_but_the_mark_run_and_its_ledger_stand(project, monkeypatch):
    import shutil
    from fakes import REPO
    from job_helpers import services
    shutil.copytree(REPO / "prompts", project / "prompts")
    make_pilot(project)

    def boom(*a, **k):
        raise RuntimeError("template exploded")

    monkeypatch.setattr("autopilot.dashboard.build_site", boom)
    when = utc(16, 21, 15)
    result = run("mark", root=project, env=MAIL_ENV, now=when, trading_client=FakeTradingClient(trading_days={when.date()}),
                 services=lambda *a: services(), smtp=FakeSmtp())
    row = runs(project)[-1]
    assert row["run_id"] == "2026-12-16-mark" and row["status"] == "done" and "template exploded" in row["errors"][0]
    assert result.exit_code == 1 and not (project / "site").exists()


def test_the_network_timeout_caps_every_socket():
    before = socket.getdefaulttimeout()
    try:
        apply_network_timeout(7)
        assert socket.getdefaulttimeout() == 7
    finally:
        socket.setdefaulttimeout(before)


def test_the_dashboard_command_builds_the_site_from_data(project, monkeypatch):
    import autopilot.dashboard as dash
    make_pilot(project)
    monkeypatch.setattr(dash, "__file__", str(project / "src" / "autopilot" / "dashboard.py"))
    monkeypatch.setenv("GEMINI_API_KEY", "SECRET-KEY-VALUE-123")
    dashboard_main()
    assert (project / "site" / "karthik" / "index.html").exists()


def test_the_dashboard_command_exits_nonzero_if_a_page_would_leak_a_secret(project, monkeypatch):
    import autopilot.dashboard as dash
    from report_helpers import put
    make_pilot(project)
    put(project / "data", "news", utc(15, 18, 0), id="x:1", source="prnewswire", symbols=["AAA"], headline="x SECRET-KEY-VALUE-123", url="https://example.com/a", url_ok=True)
    monkeypatch.setattr(dash, "__file__", str(project / "src" / "autopilot" / "dashboard.py"))
    monkeypatch.setenv("GEMINI_API_KEY", "SECRET-KEY-VALUE-123")
    monkeypatch.setattr(dash, "build_site", lambda *a, **k: (_ for _ in ()).throw(dash.SiteError("would publish a secret")))
    with pytest.raises(SystemExit) as exc:
        dashboard_main()
    assert exc.value.code == 1


# ---- committing data/ back ----------------------------------------------------------------------

def _git(cwd, *args):
    import subprocess
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout


def _clone(origin, path):
    _git(origin.parent, "clone", "-q", str(origin), str(path))
    _git(path, "config", "user.name", "t")
    _git(path, "config", "user.email", "t@example.com")


def test_the_commit_script_pushes_new_data_and_does_nothing_when_there_is_none(tmp_path):
    import subprocess
    from fakes import REPO
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    a = tmp_path / "a"
    _clone(origin, a)
    (a / "README").write_text("seed\n")
    _git(a, "add", "."); _git(a, "commit", "-q", "-m", "seed"); _git(a, "push", "-q", "origin", "HEAD:main")
    (a / "data").mkdir()
    (a / "data" / "runs.jsonl").write_text('{"x": 1}\n')
    script = str(REPO / "scripts" / "commit_data.sh")
    assert subprocess.run(["bash", script, "open", "main"], cwd=a).returncode == 0
    assert "data: open" in _git(origin, "log", "main", "--format=%s")
    before = _git(origin, "rev-parse", "main")
    assert subprocess.run(["bash", script, "open", "main"], cwd=a).returncode == 0 and _git(origin, "rev-parse", "main") == before


def test_the_commit_script_rebases_over_a_racing_push(tmp_path):
    import subprocess
    from fakes import REPO
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    a, b = tmp_path / "a", tmp_path / "b"
    _clone(origin, a)
    (a / "data").mkdir()
    (a / "data" / "one.jsonl").write_text("1\n")
    _git(a, "add", "."); _git(a, "commit", "-q", "-m", "seed"); _git(a, "push", "-q", "origin", "HEAD:main")
    _clone(origin, b)
    (b / "data" / "two.jsonl").write_text("2\n")
    (a / "data" / "three.jsonl").write_text("3\n")
    script = str(REPO / "scripts" / "commit_data.sh")
    assert subprocess.run(["bash", script, "b-run", "main"], cwd=b).returncode == 0         # b pushes first, so a's push is behind
    assert subprocess.run(["bash", script, "a-run", "main"], cwd=a, env={**__import__("os").environ, "COMMIT_RETRY_SLEEP": "0"}).returncode == 0
    names = _git(origin, "ls-tree", "-r", "--name-only", "main").split()
    assert {"data/one.jsonl", "data/two.jsonl", "data/three.jsonl"} <= set(names)


def test_the_commit_script_gives_up_loudly_when_the_remote_is_unreachable(tmp_path):
    import subprocess
    from fakes import REPO
    a = tmp_path / "a"
    _git(tmp_path, "init", "-q", "-b", "main", str(a))
    _git(a, "remote", "add", "origin", str(tmp_path / "missing.git"))
    (a / "data").mkdir()
    (a / "data" / "x.jsonl").write_text("x\n")
    out = subprocess.run(["bash", str(REPO / "scripts" / "commit_data.sh"), "x", "main"], cwd=a, capture_output=True, text=True,
                         env={**__import__("os").environ, "COMMIT_RETRY_SLEEP": "0"})
    assert out.returncode == 1 and "could not push" in out.stderr
