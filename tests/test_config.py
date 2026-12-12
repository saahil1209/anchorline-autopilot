"""Config loading: invalid values are rejected with a clear message; emailed changes never pass limits.yaml."""
import json
from datetime import datetime, timezone

import pytest
import yaml

from autopilot.config import (
    ConditionsError, ConfigError, base_conditions, load_active_conditions, load_config,
)

AS_OF = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
EARLIER = "2026-12-14T15:00:00+00:00"


def edit_yaml(root, name, mutate):
    path = root / "config" / name
    data = yaml.safe_load(path.read_text())
    mutate(data)
    path.write_text(yaml.safe_dump(data, sort_keys=False))


def test_real_config_loads_with_the_approved_numbers(project):
    cfg = load_config(project)
    assert cfg.pilot.risk.max_weight == 0.10
    assert cfg.pilot.exits.max_hold_days == 3
    assert cfg.pilot.risk.trim_to_weight == 0.095
    assert cfg.pilot.pilot.target_completed_trades == 20
    assert cfg.pilot.propose.model == "claude-sonnet-5-5"
    assert len(cfg.families) == 14
    assert cfg.sources["macro"].can_be_reason is False
    assert cfg.sources["sec_filings"].prior_trust == 0.80


INVALID_PILOT = [
    ("weight_over_one", lambda d: d["risk"].update(max_weight=1.5), "risk.max_weight"),
    ("unknown_key", lambda d: d["risk"].update(max_wieght=0.1), "max_wieght"),
    ("negative_stop", lambda d: d["exits"].update(stop_loss_pct=-1), "exits.stop_loss_pct"),
    ("string_for_number", lambda d: d["risk"].update(max_orders_per_run="many"), "risk.max_orders_per_run"),
    ("zero_equity", lambda d: d["pilot"].update(starting_equity=0), "pilot.starting_equity"),
    ("negative_retries", lambda d: d["propose"].update(max_retries=-1), "propose.max_retries"),
    ("window_reversed", lambda d: d["schedule_et"].update(open=["10:45", "09:40"]), "schedule_et.open"),
    ("window_bad_time", lambda d: d["schedule_et"].update(close=["25:00", "26:00"]), "schedule_et.close"),
    ("dates_reversed", lambda d: d["pilot"].update(end=d["pilot"]["start"].replace(day=1)), "pilot.end"),
    ("target_above_conviction", lambda d: d["sizing"].update(target_weight=0.095), "target_weight"),
    ("conviction_above_max", lambda d: d["sizing"].update(high_conviction_weight=0.2), "high_conviction_weight"),
    ("trim_above_max", lambda d: d["risk"].update(trim_to_weight=0.11), "trim_to_weight"),
    ("model_without_price", lambda d: d["propose"].update(model="claude-nope"), "claude-nope"),
]


@pytest.mark.parametrize("name,mutate,expected", INVALID_PILOT, ids=[c[0] for c in INVALID_PILOT])
def test_invalid_pilot_config_is_rejected_with_a_clear_message(project, name, mutate, expected):
    edit_yaml(project, "pilot.yaml", mutate)
    with pytest.raises(ConfigError) as excinfo:
        load_config(project)
    assert "pilot.yaml" in str(excinfo.value)
    assert expected in str(excinfo.value)


def test_missing_and_broken_files_are_rejected(project):
    (project / "config" / "pilot.yaml").write_text("risk: [unclosed")
    with pytest.raises(ConfigError, match="pilot.yaml"):
        load_config(project)
    (project / "config" / "pilot.yaml").unlink()
    with pytest.raises(ConfigError, match="pilot.yaml"):
        load_config(project)


def test_limits_must_name_known_fields_and_contain_the_defaults(project):
    edit_yaml(project, "limits.yaml", lambda d: d["fields"].update(paper={"tighter": "lower", "loosest": 1, "bound": 0}))
    with pytest.raises(ConfigError, match="paper"):
        load_config(project)


def test_limits_that_exclude_the_pilot_default_are_rejected(project):
    edit_yaml(project, "limits.yaml", lambda d: d["fields"]["max_weight"].update(loosest=0.05))
    with pytest.raises(ConfigError, match="max_weight"):
        load_config(project)


def test_source_that_can_be_a_reason_needs_a_prior(project):
    edit_yaml(project, "sources.yaml", lambda d: d["sources"]["macro"].update(can_be_reason=True))
    with pytest.raises(ConfigError, match="macro"):
        load_config(project)


def test_families_must_be_fourteen_and_sum_to_one(project):
    path = project / "config" / "families.csv"
    lines = path.read_text().splitlines()
    path.write_text("\n".join(lines[:-1]) + "\n")
    with pytest.raises(ConfigError, match="14"):
        load_config(project)
    path.write_text("\n".join(lines[:-1] + ["N,Family N,0.5"]) + "\n")
    with pytest.raises(ConfigError, match="share"):
        load_config(project)


# ---- active conditions: pilot.yaml + emailed changes, never past limits.yaml ----

def write_rows(project, *rows):
    (project / "data" / "conditions.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")


def row(row_id, changes, effective_at=EARLIER, **extra):
    return {"id": row_id, "effective_at": effective_at, "changes": [{"field": f, "value": v} for f, v in changes], **extra}


def active(project, as_of=AS_OF):
    return load_active_conditions(load_config(project), project / "data", as_of)


def test_no_conditions_file_means_the_pilot_defaults(project):
    cfg = load_config(project)
    assert active(project) == base_conditions(cfg.pilot)
    assert active(project).max_weight == 0.10


def test_tightening_and_loosening_within_limits_are_applied(project):
    write_rows(project, row("m1", [("max_weight", 0.15), ("max_hold_days", 2)]), row("m2", [("min_cash_weight", 0.03)]))
    cond = active(project)
    assert (cond.max_weight, cond.max_hold_days, cond.min_cash_weight) == (0.15, 2, 0.03)
    assert cond.applied_ids == ("m1", "m2")


@pytest.mark.parametrize("field,value", [
    ("max_weight", 0.25),            # loosens past the 0.20 ceiling
    ("max_hold_days", 6),            # past the 5-day ceiling
    ("max_open_positions", 16),
    ("min_cash_weight", 0.01),       # below the 2% floor
    ("max_per_sector", 4),           # D28: tighten-only
    ("stop_loss_pct", 8),            # D28: tighten-only
    ("min_score", 0.40),             # D28: tighten-only
    ("max_weight", 0.001),           # tighter than the hard bound
    ("max_hold_days", 0),
    ("max_open_positions", 7.5),     # must be a whole number
    ("max_weight", True),            # a bool is not a number
    ("max_weight", "0.10"),
])
def test_changes_outside_limits_are_rejected(project, field, value):
    write_rows(project, row("bad", [(field, value)]))
    with pytest.raises(ConditionsError, match="bad"):
        active(project)


@pytest.mark.parametrize("field", ["paper", "live", "REPORT_TO", "recipients", "applied_ids", "restrictions", "universe_file", "drawdown_halt_pct"])
def test_fields_outside_the_typed_list_cannot_change(project, field):
    write_rows(project, row("evil", [(field, 1)]))
    with pytest.raises(ConditionsError, match="cannot be changed"):
        active(project)


def test_list_and_flag_fields_are_validated(project):
    write_rows(project, row("ok", [("blocked_symbols", ["TSLA", "BRK.B"]), ("blocked_sectors", ["Financials"]),
                                   ("disabled_sources", ["alpaca_news"]), ("pause_new_buys", True), ("allowed_sectors", None)]))
    cond = active(project)
    assert cond.blocked_symbols == {"TSLA", "BRK.B"}
    assert cond.blocked_sectors == {"Financials"}
    assert cond.disabled_sources == {"alpaca_news"}
    assert cond.pause_new_buys is True
    assert cond.allowed_sectors is None


@pytest.mark.parametrize("field,value", [
    ("blocked_symbols", ["tsla"]), ("blocked_symbols", "TSLA"), ("blocked_symbols", ["TOOLONGSYMBOL"]),
    ("blocked_sectors", ["Crypto"]), ("allowed_sectors", ["Banks"]), ("disabled_sources", ["rumour_mill"]),
    ("pause_new_buys", "yes"), ("close_all_now", 1),
])
def test_bad_list_and_flag_values_are_rejected(project, field, value):
    write_rows(project, row("bad", [(field, value)]))
    with pytest.raises(ConditionsError):
        active(project)


def test_future_changes_are_not_applied_yet(project):
    write_rows(project, row("later", [("max_weight", 0.05)], effective_at="2026-12-16T15:00:00+00:00"))
    assert active(project).max_weight == 0.10


def test_effective_weights_are_clamped_to_max_weight(project):
    write_rows(project, row("tight", [("max_weight", 0.05)]))
    cond = active(project)
    assert cond.effective_target_weight == 0.05
    assert cond.effective_high_conviction_weight == 0.05


def test_restrictions_are_carried_as_text_only(project):
    write_rows(project, row("r1", [], restrictions=["avoid banks"]))
    assert active(project).restrictions == ("avoid banks",)


def test_malformed_conditions_file_is_unreadable_not_ignored(project):
    (project / "data" / "conditions.jsonl").write_text('{"id": "x", \n')
    with pytest.raises(ConditionsError, match="line 1"):
        active(project)
    write_rows(project, {"id": "no-time", "changes": []})
    with pytest.raises(ConditionsError):
        active(project)
