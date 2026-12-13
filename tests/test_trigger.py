"""S8: the schedule lives in three places (workflow crons, Worker crons, SPEC windows). These tests keep them in step."""
import json
import re
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

import yaml

from autopilot.config import load_config
from autopilot.schedule import ET, JOBS, TRADING_JOBS
from autopilot.trigger import CRONS, WORKER_CRONS, job_for_cron
from fakes import REPO

WORKFLOW = REPO / ".github" / "workflows" / "autopilot.yml"
WRANGLER = REPO / "worker" / "wrangler.toml"


def workflow():
    return yaml.safe_load(WORKFLOW.read_text())


def triggers(wf):
    return wf.get("on") or wf.get(True)


def test_every_workflow_cron_has_a_job_and_every_job_a_cron():
    crons = [c["cron"] for c in triggers(workflow())["schedule"]]
    assert sorted(crons) == sorted(CRONS)
    assert set(CRONS.values()) == {"report", "open", "midday", "close", "mark", "inbox"}
    assert all(sum(1 for j in CRONS.values() if j == job) >= (2 if job != "inbox" else 1) for job in set(CRONS.values()))     # a duplicate trigger


def test_job_for_cron_maps_and_rejects_unknown():
    assert job_for_cron("45 14 * * 1-5") == "open" and job_for_cron("5 * * * *") == "inbox" and job_for_cron("0 3 * * *") is None


def test_every_cron_lands_inside_its_jobs_window_in_december():
    cfg = load_config(REPO)
    for expr, job in CRONS.items():
        if job == "inbox":
            continue
        minute, hour = (int(x) for x in expr.split()[:2])
        at = datetime(2026, 12, 14, hour, minute, tzinfo=timezone.utc).astimezone(ET).time()           # Dec: EST, UTC-5
        start, end = getattr(cfg.pilot.schedule_et, job)
        assert start <= at < end, f"{expr} is {at} ET, outside the {job} window {start}-{end}"


def test_trading_crons_run_monday_to_friday_only():
    for expr, job in CRONS.items():
        if job != "inbox":
            assert expr.split()[4] == "1-5", expr


def test_the_duplicate_trigger_is_ten_minutes_after_the_primary():
    by_job = {}
    for expr, job in CRONS.items():
        if job != "inbox":
            m, h = (int(x) for x in expr.split()[:2])
            by_job.setdefault(job, []).append(h * 60 + m)
    for job, minutes in by_job.items():
        assert sorted(minutes)[1] - sorted(minutes)[0] == 10, job


def test_the_worker_triggers_the_five_primary_slots_and_nothing_else():
    assert sorted(WORKER_CRONS.values()) == ["close", "mark", "midday", "open", "report"]
    for expr, job in WORKER_CRONS.items():
        assert CRONS[expr.replace("MON-FRI", "1-5")] == job          # same slot as GitHub's, in Cloudflare's weekday names
        assert "1-5" not in expr and expr.endswith("MON-FRI")        # Cloudflare's 1 is Sunday: 1-5 would fire Sunday to Thursday
    toml = WRANGLER.read_text()
    assert sorted(re.findall(r'"([^"]+)"', toml.split("crons", 1)[1].split("]", 1)[0])) == sorted(WORKER_CRONS)


def test_dispatch_offers_every_mode():
    modes = triggers(workflow())["workflow_dispatch"]["inputs"]["mode"]["options"]
    assert sorted(modes) == sorted(JOBS)


def test_runs_queue_instead_of_cancelling_and_cannot_hang():
    wf = workflow()
    assert wf["concurrency"]["group"] == "autopilot" and wf["concurrency"]["cancel-in-progress"] is False
    job = wf["jobs"]["run"]
    assert 5 <= job["timeout-minutes"] <= 30
    steps = {s.get("name"): s for s in job["steps"]}
    for name in ("Commit data back", "Build the dashboard"):
        assert steps[name]["if"].startswith("always()"), name              # the run's failure must not lose its logs


def test_secrets_come_from_github_secrets_and_no_anthropic_key_is_used():
    text = WORKFLOW.read_text()
    used = set(re.findall(r"secrets\.([A-Z_]+)", text))
    assert {"ALPACA_API_KEY", "ALPACA_SECRET_KEY", "ALPACA_ACCOUNT_NUMBER", "GEMINI_API_KEY", "EMAIL_ADDRESS", "EMAIL_APP_PASSWORD",
            "REPORT_TO", "CONDITIONS_FROM", "SEC_USER_AGENT"} <= used
    assert "ANTHROPIC" not in text and "live" not in text.lower().replace("deliver", "")


def test_the_deploy_job_cannot_fail_the_run():
    wf = workflow()
    deploy = wf["jobs"]["deploy"]
    assert deploy["needs"] == "run" and deploy["continue-on-error"] is True and deploy["environment"]["name"] == "github-pages"
    assert wf["jobs"]["run"]["permissions"]["contents"] == "write"


def test_the_worker_test_suite_passes():
    import shutil
    import subprocess
    node = shutil.which("node")
    if node is None:
        import pytest
        pytest.skip("node is not installed")
    out = subprocess.run([node, "--test", "worker/test/index.test.mjs"], cwd=REPO, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stdout + out.stderr
