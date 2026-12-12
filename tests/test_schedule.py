"""Each job exits quietly outside its window, outside the pilot dates, and on a weekend."""
from datetime import datetime, timezone

import pytest

from autopilot.config import load_config
from autopilot.schedule import check_slot, make_run_id, to_et


def utc(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=timezone.utc)


@pytest.fixture
def cfg(project):
    return load_config(project)


def slot(cfg, job, when):
    return check_slot(job, to_et(when), cfg.pilot.schedule_et, cfg.pilot.pilot)


@pytest.mark.parametrize("job,minute_utc,expected", [
    ("open", (14, 39), "outside_window"), ("open", (14, 40), None), ("open", (15, 44), None), ("open", (15, 45), "outside_window"),
    ("report", (12, 59), "outside_window"), ("report", (13, 0), None), ("report", (14, 24), None), ("report", (14, 25), "outside_window"),
    ("midday", (17, 30), None), ("close", (20, 25), None), ("close", (20, 50), "outside_window"),
    ("mark", (21, 10), None), ("mark", (21, 9), "outside_window"), ("mark", (23, 59), None), ("mark", (0, 0), "outside_window"),
])
def test_window_edges_are_start_inclusive_end_exclusive(cfg, job, minute_utc, expected):
    hour, minute = minute_utc
    when = utc(14, hour, minute) if hour else utc(15, hour, minute)
    result = slot(cfg, job, when)
    assert (None if result.ok else result.reason) == expected


def test_outside_the_pilot_dates_is_skipped(cfg):
    assert slot(cfg, "open", utc(11, 14, 45)).reason == "outside_pilot_dates"      # Fri 11 Dec
    assert slot(cfg, "open", utc(21, 14, 45)).reason == "outside_pilot_dates"      # Mon 21 Dec
    assert slot(cfg, "open", utc(18, 14, 45)).ok                                   # Fri 18 Dec


def test_a_weekend_is_skipped(project):
    import yaml
    path = project / "config" / "pilot.yaml"
    data = yaml.safe_load(path.read_text())
    data["pilot"]["start"], data["pilot"]["end"] = data["pilot"]["start"].replace(day=12), data["pilot"]["end"]
    path.write_text(yaml.safe_dump(data))
    cfg = load_config(project)
    assert slot(cfg, "open", utc(12, 14, 45)).reason == "weekend"                  # Sat 12 Dec


def test_inbox_runs_from_sunday_13_to_saturday_19(cfg):
    assert not slot(cfg, "inbox", utc(12, 12)).ok
    assert slot(cfg, "inbox", utc(13, 12)).ok
    assert slot(cfg, "inbox", utc(19, 12)).ok
    assert not slot(cfg, "inbox", utc(20, 12)).ok


def test_dry_run_is_always_allowed(cfg):
    assert slot(cfg, "dry-run", utc(1, 0)).ok


def test_run_id_uses_the_new_york_date_and_the_job():
    assert make_run_id("open", to_et(datetime(2026, 12, 15, 3, 0, tzinfo=timezone.utc))) == "2026-12-14-open"


def test_naive_datetimes_are_refused():
    with pytest.raises(ValueError):
        to_et(datetime(2026, 12, 14, 10, 0))
