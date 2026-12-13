"""When each job may run (SPEC §3). Windows are America/New_York, start inclusive, end exclusive."""
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from .config import PilotWindow, ScheduleET

ET = ZoneInfo("America/New_York")
IST = ZoneInfo("Asia/Kolkata")

TRADING_JOBS = frozenset({"open", "midday", "close"})
WINDOWED_JOBS = frozenset({"report", "open", "midday", "close", "mark"})
JOBS = ("report", "open", "midday", "close", "mark", "inbox", "dry-run")
WEEKEND_START = 5  # Monday is 0


@dataclass(frozen=True)
class SlotCheck:
    ok: bool
    reason: str = ""


def to_et(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        raise ValueError("a timezone-aware datetime is required")
    return moment.astimezone(ET)


def make_run_id(job: str, now_et: datetime) -> str:
    if job == "inbox":                       # hourly: one slot per hour
        return f"{now_et.date().isoformat()}-inbox-{now_et.hour:02d}"
    return f"{now_et.date().isoformat()}-{job}"


def _within(day: date, first: date, last: date) -> bool:
    return first <= day <= last


def check_slot(job: str, now_et: datetime, schedule: ScheduleET, window: PilotWindow) -> SlotCheck:
    """Is `now_et` inside this job's slot? Cheap checks only; the calendar and clock come later."""
    if job == "dry-run":
        return SlotCheck(True)
    today = now_et.date()
    if job == "inbox":
        one_day = timedelta(days=1)
        ok = _within(today, window.start - one_day, window.end + one_day)
        return SlotCheck(ok, "" if ok else "outside_pilot_dates")
    if not _within(today, window.start, window.end):
        return SlotCheck(False, "outside_pilot_dates")
    if today.weekday() >= WEEKEND_START:
        return SlotCheck(False, "weekend")
    start, end = getattr(schedule, job)
    if not start <= now_et.time() < end:
        return SlotCheck(False, "outside_window")
    return SlotCheck(True)
