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


def account_pin_problem(env: Mapping[str, str], account, name: str = "ALPACA_ACCOUNT_NUMBER") -> str | None:
    """Orders go only to the account named in .env (or GitHub Secrets). Unset or different means no orders."""
    expected = (env.get(name) or "").strip()
    if not expected:
        return f"{name} is not set: set it to the paper account number before any order can be sent"
    if str(account.account_number) != expected:
        return f"connected account {account.account_number} is not {name} ({expected}): no orders sent"
    return None


def _inbox_check(inbox, cfg: AppConfig, env: Mapping[str, str], log: JsonlLog, now: datetime, data_dir: Path):
    from .inbox import InboxReport, check_inbox
    try:
        return (inbox or check_inbox)(cfg, env, log, now, data_dir)
    except Exception as exc:  # noqa: BLE001 - a broken inbox never stops a run; conditions stay as they are
        return InboxReport(errors=(f"inbox: {type(exc).__name__}: {exc}",))


def _trading(cfg: AppConfig, job: str, run_id: str, now: datetime, account, conditions, data_dir: Path, log: JsonlLog, svc,
             alert: str | None, fail, inbox_warnings: tuple[str, ...] = ()) -> RunResult:
    from .jobs import run_trading_job
    report = run_trading_job(cfg, job=job, run_id=run_id, now=now, account=account, conditions=conditions, data_dir=data_dir,
                             log=log, svc=svc, in_window=True)
    errors = ([alert] if alert else []) + list(report.errors)
    for line in report.gate_lines:
        print(line)
    for message in errors:
        fail(f"ERROR {message}", EXIT_ERROR)
    warnings = [*inbox_warnings, *report.warnings]
    for message in warnings:
        print(f"warning: {message}", file=sys.stderr)
    _record(log, run_id, job, report.status, mode=report.mode, orders=len(report.orders), errors=errors, warnings=warnings)
    code = EXIT_OK if report.status == "done" and not errors else EXIT_ERROR
    return RunResult(report.status, code, "; ".join(errors), run_id)


def _llm_for(env: Mapping[str, str], llm):
    if llm is not None:
        return llm
    from .clients import make_llm_client
    try:
        return make_llm_client(env)
    except ConfigError:
        return None                      # the report falls back to its template summary


def _report_job(cfg: AppConfig, env, data_dir: Path, log: JsonlLog, now: datetime, run_id: str, fail, llm, smtp) -> RunResult:
    from .mailbox import SmtpSender
    from .report import deliver_report
    try:
        source = deliver_report(cfg, env, data_dir, log, now, llm=_llm_for(env, llm), smtp=smtp or SmtpSender, final=False, run_id=run_id)
    except Exception as exc:  # noqa: BLE001 - not sent means not recorded as done, so the next trigger retries
        message = f"report not sent: {type(exc).__name__}: {exc}"
        fail(message, EXIT_ERROR)
        _record(log, run_id, "report", "error", error=message)
        return RunResult("error", EXIT_ERROR, message, run_id)
    _record(log, run_id, "report", "done", summary_source=source)
    return RunResult("done", EXIT_OK, "", run_id)


def _mark_job(cfg: AppConfig, env, data_dir: Path, root: Path, log: JsonlLog, now: datetime, run_id: str, svc, fail, llm, smtp) -> RunResult:
    from .dashboard import build_site
    from .mailbox import SmtpSender
    from .mark import run_mark
    from .report import deliver_report
    marked = run_mark(cfg, run_id=run_id, now=now, log=log, svc=svc)
    errors, warnings = list(marked.errors), list(marked.warnings)
    try:
        build_site(cfg, data_dir, root / "site", now=now, secrets=[v for k, v in env.items() if v and any(w in k for w in ("KEY", "SECRET", "PASSWORD", "TOKEN"))])
    except Exception as exc:  # noqa: BLE001 - the old site stays up; the next run rebuilds it
        errors.append(f"dashboard: {type(exc).__name__}: {exc}")
    today = to_et(now).date()
    final_id = f"{today.isoformat()}-final"
    if cfg.pilot.report.final_report and today == cfg.pilot.pilot.end and not _already_ran(log, final_id):
        try:
            source = deliver_report(cfg, env, data_dir, log, now, llm=_llm_for(env, llm), smtp=smtp or SmtpSender, final=True, run_id=final_id)
            _record(log, final_id, "final", "done", summary_source=source)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"final report not sent: {type(exc).__name__}: {exc}")
            _record(log, final_id, "final", "error", error=errors[-1])
    for message in errors:
        fail(f"ERROR {message}", EXIT_ERROR)
    for message in warnings:
        print(f"warning: {message}", file=sys.stderr)
    _record(log, run_id, "mark", "done", trades_closed=marked.trades_closed, trust_updates=marked.trust_updates, errors=errors, warnings=warnings)
    return RunResult("done", EXIT_ERROR if errors else EXIT_OK, "; ".join(errors), run_id)


def _failure_detail(data_dir: Path, env: Mapping[str, str], result: RunResult) -> str:
    """What the run recorded about its failure (already scrubbed of keys by the log), else the short reason."""
    rows = [r for r in JsonlLog(data_dir, Redactor(env)).read("runs") if r.get("run_id") == result.run_id]
    row = rows[-1] if rows else {}
    problems = list(row.get("errors") or ([row["error"]] if row.get("error") else []))
    return "; ".join(problems) or result.reason


def run(job: str, *, root: Path, env: Mapping[str, str], now: datetime, trading_client=None, news_report=None,
        services=None, inbox=None, llm=None, smtp=None, sweep=None) -> RunResult:
    """One job, then an alert email if a trading or mark run failed or halted (alerts never change the result)."""
    result = _run(job, root=root, env=env, now=now, trading_client=trading_client, news_report=news_report, services=services,
                  inbox=inbox, llm=llm, smtp=smtp, sweep=sweep)
    if job in (*TRADING_JOBS, "mark") and (result.status in ("error", "halted") or result.exit_code != EXIT_OK):
        from .mailbox import SmtpSender
        from .report import send_alert
        try:
            send_alert(env, job=job, run_id=result.run_id, status=result.status, detail=_failure_detail(root / "data", env, result),
                       data_dir=root / "data", smtp=smtp or SmtpSender)
        except Exception as exc:  # noqa: BLE001 - the failure is already recorded; say that the alert could not go out
            print(Redactor(env).text(f"alert not sent: {type(exc).__name__}: {exc}"), file=sys.stderr)
    return result


def _run(job: str, *, root: Path, env: Mapping[str, str], now: datetime, trading_client=None, news_report=None,
         services=None, inbox=None, llm=None, smtp=None, sweep=None) -> RunResult:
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

    if job == "report":                       # needs no broker: a report must still go out if Alpaca is down
        return _report_job(cfg, env, data_dir, log, now, run_id, fail, llm, smtp)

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
        pin = account_pin_problem(env, account)
        if job == "dry-run":
            print(f"account pin: {pin or 'ok'}")
        elif job in TRADING_JOBS and pin:
            fail(pin, EXIT_CONFIG)
            _record(log, run_id, job, "error", error=pin)
            return RunResult("error", EXIT_CONFIG, "account_pin", run_id)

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

    if job == "inbox":
        checked = _inbox_check(inbox, cfg, env, log, now, data_dir)
        for message in checked.errors:
            fail(f"ERROR {message}", EXIT_ERROR)
        stored, warnings = 0, []
        try:
            from .news.sweep import run_sweep
            stored = (sweep or run_sweep)(cfg, env, log, now)
        except Exception as exc:  # noqa: BLE001 - the trading runs still collect the live feed; the sweep only adds older items
            warnings.append(f"PR Newswire sweep: {type(exc).__name__}: {exc}")
            print(redactor.text(f"warning: {warnings[-1]}"), file=sys.stderr)
        _record(log, run_id, job, "done", processed=checked.processed, applied=checked.applied, ignored=checked.ignored,
                errors=list(checked.errors), swept=stored, warnings=warnings)
        return RunResult("done", EXIT_ERROR if checked.errors else EXIT_OK, "; ".join(checked.errors), run_id)

    inbox_warnings: tuple[str, ...] = ()
    if job in TRADING_JOBS:                  # SPEC §9: an inbox check at the start of every trading run
        checked = _inbox_check(inbox, cfg, env, log, now, data_dir)
        inbox_warnings = tuple(checked.errors)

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

    if job in TRADING_JOBS or job == "mark":
        from .jobs import build_services
        try:
            svc = (services or build_services)(cfg, env, client)
        except Exception as exc:  # noqa: BLE001 - without services nothing can be sent; say so loudly
            message = f"services: {type(exc).__name__}: {exc}"
            fail(message, EXIT_ERROR)
            _record(log, run_id, job, "error", error=message)
            return RunResult("error", EXIT_ERROR, "services", run_id)
        if job == "mark":
            return _mark_job(cfg, env, data_dir, root, log, now, run_id, svc, fail, llm, smtp)
        return _trading(cfg, job, run_id, now, account, conditions, data_dir, log, svc, alert, fail, inbox_warnings)

    extra = {"alert": alert} if alert else {}
    _record(log, run_id, job, "stub", reason=reason, **extra)
    return RunResult("stub", EXIT_OK, reason, run_id)


NETWORK_TIMEOUT_S = 60


def apply_network_timeout(seconds: int = NETWORK_TIMEOUT_S) -> None:
    """alpaca-py sets no connect timeout, so a dead connection would hang until the workflow's own limit. Cap every socket."""
    import socket
    socket.setdefaulttimeout(seconds)


def main(argv: list[str] | None = None) -> None:
    apply_network_timeout()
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
