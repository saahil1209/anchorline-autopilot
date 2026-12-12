"""Entry point: report | open | midday | close | mark | inbox | dry-run.

S1 is the foundation only: every job checks its slot, the halt switch, the paper account and the
conditions, logs the run, and stops. The real work is added slice by slice.
"""
from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping

from .clients import assert_paper, make_trading_client
from .config import AppConfig, ConditionsError, ConfigError, load_active_conditions, load_config
from .halt import halt_reason, is_halted
from .logs import JsonlLog, Redactor
from .market import is_trading_day, market_is_open
from .trading import gate_preview
from .schedule import JOBS, TRADING_JOBS, check_slot, make_run_id, to_et

ROOT = Path(__file__).resolve().parents[2]
EXIT_OK, EXIT_ERROR, EXIT_CONFIG = 0, 1, 2
COUNTED_STATUSES = ("done", "stub")  # a slot with one of these already ran


@dataclass(frozen=True)
class RunResult:
    status: str
    exit_code: int = EXIT_OK
    reason: str = ""
    run_id: str = ""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="autopilot", description="Anchorline news pilot (Alpaca paper only)")
    parser.add_argument("job", choices=JOBS)
    return parser


def _already_ran(log: JsonlLog, run_id: str) -> bool:
    return any(r.get("run_id") == run_id and r.get("status") in COUNTED_STATUSES for r in log.read("runs"))


def _record(log: JsonlLog, run_id: str, job: str, status: str, **extra) -> None:
    log.append("runs", {"run_id": run_id, "job": job, "status": status, **extra})


def _print_dry_run(cfg: AppConfig, account, conditions, data_dir: Path) -> None:
    print(f"paper account confirmed ({account.account_number})")
    print(f"status {account.status}, equity {float(account.equity):,.2f}, cash {float(account.cash):,.2f}")
    reason = halt_reason(data_dir)
    print(f"HALT: {'present (' + reason + ')' if reason is not None else 'none'}")
    if conditions is None:
        print("conditions: unreadable")
        return
    print("active conditions:")
    for name, value in conditions.model_dump().items():
        print(f"  {name}: {value}")


def run(job: str, *, root: Path, env: Mapping[str, str], now: datetime, trading_client=None, news_report=None) -> RunResult:
    redactor = Redactor(env)

    def fail(message: str, code: int) -> None:
        print(redactor.text(message), file=sys.stderr)

    try:
        cfg = load_config(root)
    except ConfigError as exc:
        fail(str(exc), EXIT_CONFIG)
        return RunResult("error", EXIT_CONFIG, "config")
    data_dir = root / "data"
    log = JsonlLog(data_dir, redactor)
    now_et = to_et(now)
    run_id = make_run_id(job, now_et)

    slot = check_slot(job, now_et, cfg.pilot.schedule_et, cfg.pilot.pilot)
    if not slot.ok:
        return RunResult("skipped", EXIT_OK, slot.reason, run_id)

    if job == "dry-run":
        print("config: ok")
    else:
        if job in TRADING_JOBS and is_halted(data_dir):
            _record(log, run_id, job, "halted", reason=halt_reason(data_dir))
            return RunResult("halted", EXIT_OK, "halt_file", run_id)
        if _already_ran(log, run_id):
            return RunResult("skipped", EXIT_OK, "already_ran", run_id)

    account = None
    if job != "inbox":
        try:
            client = trading_client if trading_client is not None else make_trading_client(env)
        except ConfigError as exc:
            fail(str(exc), EXIT_CONFIG)
            return RunResult("error", EXIT_CONFIG, "missing_keys", run_id)
        try:
            account = client.get_account()
        except Exception as exc:  # noqa: BLE001 - logged, never raised past the job boundary
            message = f"{type(exc).__name__}: {exc}"
            fail(message, EXIT_ERROR)
            if job != "dry-run":
                _record(log, run_id, job, "error", error=message)
            return RunResult("error", EXIT_ERROR, "account", run_id)
        assert_paper(client, account)

        if job != "dry-run":
            try:
                if not is_trading_day(client, now_et.date()):
                    return RunResult("skipped", EXIT_OK, "not_a_trading_day", run_id)
                if job in TRADING_JOBS and not market_is_open(client):
                    return RunResult("skipped", EXIT_OK, "market_closed", run_id)
            except Exception as exc:  # noqa: BLE001
                message = f"{type(exc).__name__}: {exc}"
                fail(message, EXIT_ERROR)
                _record(log, run_id, job, "error", error=message)
                return RunResult("error", EXIT_ERROR, "calendar", run_id)

    reason, alert, conditions = "", None, None
    try:
        conditions = load_active_conditions(cfg, data_dir, now)
    except ConditionsError as exc:
        alert = f"conditions unreadable: {exc}"
        reason = "exits_only: conditions unreadable"

    if job == "dry-run":
        _print_dry_run(cfg, account, conditions, data_dir)
        try:
            result = gate_preview(cfg, client, account, data_dir, now, job=job, run_id=run_id, conditions=conditions,
                                  in_window=True)  # dry-run has no window
            print("\n".join(result.lines()))
        except Exception as exc:  # noqa: BLE001 - dry-run reports, never trades
            fail(f"gate preview failed: {type(exc).__name__}: {exc}", EXIT_ERROR)
            return RunResult("error", EXIT_ERROR, "gate_preview", run_id)
        if alert:
            print(alert, file=sys.stderr)
        if news_report is not None:
            try:
                print("\n".join(news_report(cfg, env, now, data_dir)))
            except Exception as exc:  # noqa: BLE001 - dry-run reports, never trades
                fail(f"news report failed: {type(exc).__name__}: {exc}", EXIT_ERROR)
                return RunResult("error", EXIT_ERROR, "news_report", run_id)
        return RunResult("done", EXIT_OK, reason, run_id)

    extra = {"alert": alert} if alert else {}
    _record(log, run_id, job, "stub", reason=reason, **extra)
    return RunResult("stub", EXIT_OK, reason, run_id)


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    env_file = ROOT / ".env"
    if env_file.exists():
        from dotenv import dotenv_values
        env = {**dotenv_values(env_file), **os.environ}
    else:
        env = dict(os.environ)
    from .news.collect import news_dry_run
    result = run(args.job, root=ROOT, env=env, now=datetime.now(timezone.utc), news_report=news_dry_run)
    sys.exit(result.exit_code)


if __name__ == "__main__":
    main()
