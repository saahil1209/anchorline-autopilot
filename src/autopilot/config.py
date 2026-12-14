"""Config loading (pilot.yaml, limits.yaml, sources.yaml, families.csv) and the active conditions.

Active conditions = pilot.yaml defaults + every applied change in data/conditions.jsonl, in order.
A change can never pass the ceilings in limits.yaml, and only the typed fields below can change.
"""
from __future__ import annotations

import csv
import re
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from typing import Literal


class ConfigError(Exception):
    """A config file is missing, malformed or out of range."""


class ConditionsError(ConfigError):
    """data/conditions.jsonl holds a row that is malformed or breaks limits.yaml."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# ---- pilot.yaml ------------------------------------------------------------------------------

Window = tuple[time, time]


class PilotWindow(_Model):
    start: date
    end: date
    starting_equity: float = Field(gt=0)
    target_completed_trades: int = Field(gt=0)
    flat_by_end: bool

    @model_validator(mode="after")
    def _dates(self):
        if self.end < self.start:
            raise ValueError("pilot.end is before pilot.start")
        return self


class ScheduleET(_Model):
    report: Window
    open: Window
    midday: Window
    close: Window
    mark: Window

    @field_validator("report", "open", "midday", "close", "mark")
    @classmethod
    def _start_before_end(cls, window: Window) -> Window:
        if window[0] >= window[1]:
            raise ValueError("window start must be before its end")
        return window


class News(_Model):
    max_age_hours: float = Field(gt=0)
    max_items_per_symbol: int = Field(gt=0)
    max_items_per_call: int = Field(gt=0)
    require_working_url: bool


class Propose(_Model):
    model: str = Field(min_length=1)
    fallback_model: str | None = None      # tried once, after the main model cannot be reached; same validators and gate
    prompt_version: str = Field(min_length=1)
    max_retries: int = Field(ge=0, le=3)
    min_score: float = Field(ge=0, le=1)
    corroboration_bonus: float = Field(ge=0, le=1)
    max_chase_pct: float = Field(gt=0)


class Trust(_Model):
    prior_strength: float = Field(gt=0)
    sole_source_floor: float = Field(ge=0, le=1)


class Sizing(_Model):
    target_weight: float = Field(gt=0, le=1)
    high_conviction_score: float = Field(ge=0, le=1)
    high_conviction_weight: float = Field(gt=0, le=1)


class Exits(_Model):
    max_hold_days: int = Field(ge=1)
    stop_loss_pct: float = Field(gt=0)
    take_profit_pct: float = Field(gt=0)


class Risk(_Model):
    max_weight: float = Field(gt=0, le=1)
    trim_to_weight: float = Field(gt=0, le=1)
    max_open_positions: int = Field(ge=1)
    max_per_sector: int = Field(ge=1)
    min_cash_weight: float = Field(ge=0, lt=1)
    max_new_per_run: int = Field(ge=0)
    max_new_buys_per_day: int = Field(ge=0)
    max_orders_per_run: int = Field(ge=1)
    daily_loss_stop_pct: float = Field(gt=0)
    drawdown_halt_pct: float = Field(gt=0)
    max_price_gap_pct: float = Field(gt=0)
    no_rebuy_days: int = Field(ge=0)

    @model_validator(mode="after")
    def _trim_below_cap(self):
        if self.trim_to_weight >= self.max_weight:
            raise ValueError("risk.trim_to_weight must be below risk.max_weight")
        return self


class ConditionsModel(_Model):
    model: str = Field(min_length=1)
    prompt_version: str = Field(min_length=1)


class Report(_Model):
    summary_model: str = Field(min_length=1)
    send_at_et: time
    final_report: bool


class Orders(_Model):
    fill_timeout_seconds: int = Field(gt=0)


class ModelPrice(_Model):
    input: float = Field(ge=0)
    output: float = Field(ge=0)


class PilotConfig(_Model):
    universe_file: str
    sources_file: str
    families_file: str
    limits_file: str
    benchmark: str = Field(min_length=1)
    pilot: PilotWindow
    schedule_et: ScheduleET
    news: News
    propose: Propose
    trust: Trust
    sizing: Sizing
    exits: Exits
    risk: Risk
    conditions: ConditionsModel
    report: Report
    orders: Orders
    pricing: dict[str, ModelPrice]

    @model_validator(mode="after")
    def _cross_checks(self):
        if self.sizing.target_weight > self.sizing.high_conviction_weight:
            raise ValueError("sizing.target_weight is above sizing.high_conviction_weight")
        if self.sizing.high_conviction_weight > self.risk.max_weight:
            raise ValueError("sizing.high_conviction_weight is above risk.max_weight")
        for name in (self.propose.model, self.propose.fallback_model, self.conditions.model, self.report.summary_model):
            if name is not None and name not in self.pricing:
                raise ValueError(f"model '{name}' has no entry in pricing")
        return self


# ---- limits.yaml: what an emailed change may set -----------------------------------------------

# Typed, numeric fields an email may change, and where each lives in pilot.yaml.
NUMERIC_FIELDS: dict[str, tuple[str, str]] = {
    "max_weight": ("risk", "max_weight"),
    "target_weight": ("sizing", "target_weight"),
    "high_conviction_weight": ("sizing", "high_conviction_weight"),
    "max_open_positions": ("risk", "max_open_positions"),
    "max_per_sector": ("risk", "max_per_sector"),
    "max_new_per_run": ("risk", "max_new_per_run"),
    "max_new_buys_per_day": ("risk", "max_new_buys_per_day"),
    "max_hold_days": ("exits", "max_hold_days"),
    "stop_loss_pct": ("exits", "stop_loss_pct"),
    "take_profit_pct": ("exits", "take_profit_pct"),
    "min_score": ("propose", "min_score"),
    "min_cash_weight": ("risk", "min_cash_weight"),
}
LIST_FIELDS = ("blocked_symbols", "blocked_sectors", "allowed_sectors", "disabled_sources")
BOOL_FIELDS = ("pause_new_buys", "close_all_now")
CHANGEABLE_FIELDS = frozenset(NUMERIC_FIELDS) | frozenset(LIST_FIELDS) | frozenset(BOOL_FIELDS)

GICS_SECTORS = frozenset({
    "Communication Services", "Consumer Discretionary", "Consumer Staples", "Energy", "Financials", "Health Care",
    "Industrials", "Information Technology", "Materials", "Real Estate", "Utilities",
})
_SYMBOL = re.compile(r"^[A-Z]{1,5}(\.[A-Z])?$")


class LimitSpec(_Model):
    tighter: Literal["lower", "higher"]
    loosest: float
    bound: float
    integer: bool = False

    @model_validator(mode="after")
    def _ordered(self):
        low_is_tight = self.tighter == "lower"
        if (low_is_tight and self.bound > self.loosest) or (not low_is_tight and self.bound < self.loosest):
            raise ValueError("bound must lie on the strict side of loosest")
        return self

    def contains(self, value: float) -> bool:
        low, high = sorted((self.loosest, self.bound))
        return low <= value <= high

    def describe(self) -> str:
        low, high = sorted((self.loosest, self.bound))
        return f"{low:g} to {high:g}"


class Limits(_Model):
    fields: dict[str, LimitSpec]

    @field_validator("fields")
    @classmethod
    def _known_fields_only(cls, fields: dict[str, LimitSpec]) -> dict[str, LimitSpec]:
        unknown = sorted(set(fields) - set(NUMERIC_FIELDS))
        if unknown:
            raise ValueError(f"'{unknown[0]}' is not a field an email may change")
        return fields


# ---- sources.yaml and families.csv --------------------------------------------------------------

class SourceCfg(_Model):
    description: str = ""
    prior_trust: float | None = Field(default=None, ge=0, le=1)
    can_be_reason: bool

    @model_validator(mode="after")
    def _reason_needs_prior(self):
        if self.can_be_reason and self.prior_trust is None:
            raise ValueError("a source that can be a trade reason needs a prior_trust")
        return self


class SourcesFile(_Model):
    sources: dict[str, SourceCfg]


class Family(_Model):
    id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    share: float = Field(gt=0, le=1)


EXPECTED_FAMILIES = 14
SHARE_TOLERANCE = 1e-4


class AppConfig(_Model):
    root: Path
    pilot: PilotConfig
    limits: Limits
    sources: dict[str, SourceCfg]
    families: tuple[Family, ...]


# ---- loading -----------------------------------------------------------------------------------

def _read_yaml(path: Path) -> dict:
    try:
        text = path.read_text()
    except FileNotFoundError:
        raise ConfigError(f"{path.name}: file not found at {path}") from None
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path.name}: invalid YAML: {exc}") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{path.name}: expected a mapping at the top level")
    return data


def _format(file: str, exc: ValidationError) -> str:
    lines = []
    for err in exc.errors():
        where = ".".join(str(part) for part in err["loc"])
        message = err["msg"].removeprefix("Value error, ")
        lines.append(f"{file}: {where}: {message}" if where else f"{file}: {message}")
    return "\n".join(lines)


def _validate(model: type[BaseModel], data: Any, file: str):
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(_format(file, exc)) from None


def _read_families(path: Path) -> tuple[Family, ...]:
    try:
        rows = list(csv.DictReader(path.read_text().splitlines()))
    except FileNotFoundError:
        raise ConfigError(f"{path.name}: file not found at {path}") from None
    families = tuple(_validate(Family, row, path.name) for row in rows)
    if len(families) != EXPECTED_FAMILIES:
        raise ConfigError(f"{path.name}: expected {EXPECTED_FAMILIES} families, found {len(families)}")
    if len({f.id for f in families}) != len(families):
        raise ConfigError(f"{path.name}: family ids must be unique")
    total = sum(f.share for f in families)
    if abs(total - 1) > SHARE_TOLERANCE:
        raise ConfigError(f"{path.name}: share values add up to {total:.6f}, not 1")
    return families


def _check_limits_against_pilot(pilot: PilotConfig, limits: Limits) -> None:
    for name, spec in limits.fields.items():
        section, key = NUMERIC_FIELDS[name]
        default = getattr(getattr(pilot, section), key)
        if not spec.contains(default):
            raise ConfigError(f"limits.yaml: {name}: the pilot.yaml value {default} is outside the allowed range {spec.describe()}")


def load_config(root: Path) -> AppConfig:
    pilot = _validate(PilotConfig, _read_yaml(root / "config" / "pilot.yaml"), "pilot.yaml")
    limits = _validate(Limits, _read_yaml(root / pilot.limits_file), "limits.yaml")
    sources = _validate(SourcesFile, _read_yaml(root / pilot.sources_file), "sources.yaml").sources
    families = _read_families(root / pilot.families_file)
    _check_limits_against_pilot(pilot, limits)
    return AppConfig(root=root, pilot=pilot, limits=limits, sources=sources, families=families)


# ---- active conditions -------------------------------------------------------------------------

class ActiveConditions(_Model):
    max_weight: float
    target_weight: float
    high_conviction_weight: float
    max_open_positions: int
    max_per_sector: int
    max_new_per_run: int
    max_new_buys_per_day: int
    max_hold_days: int
    stop_loss_pct: float
    take_profit_pct: float
    min_score: float
    min_cash_weight: float
    blocked_symbols: frozenset[str] = frozenset()
    blocked_sectors: frozenset[str] = frozenset()
    allowed_sectors: frozenset[str] | None = None
    disabled_sources: frozenset[str] = frozenset()
    pause_new_buys: bool = False
    close_all_now: bool = False
    restrictions: tuple[str, ...] = ()
    applied_ids: tuple[str, ...] = ()

    @property
    def effective_target_weight(self) -> float:
        return min(self.target_weight, self.max_weight)

    @property
    def effective_high_conviction_weight(self) -> float:
        return min(self.high_conviction_weight, self.max_weight)


class _Change(BaseModel):
    model_config = ConfigDict(frozen=True)
    field: str
    value: Any = None


class ConditionRow(BaseModel):
    """One line of data/conditions.jsonl. Extra keys (message hash, sender domain) are allowed."""
    model_config = ConfigDict(extra="allow", frozen=True)
    id: str = Field(min_length=1)
    effective_at: datetime
    changes: list[_Change]
    restrictions: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("effective_at")
    @classmethod
    def _has_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("effective_at needs a timezone")
        return value

    @field_validator("restrictions")
    @classmethod
    def _short_text(cls, items: list[str]) -> list[str]:
        if any(len(item) > 500 for item in items):
            raise ValueError("a restriction is longer than 500 characters")
        return items


def base_conditions(pilot: PilotConfig) -> ActiveConditions:
    values = {name: getattr(getattr(pilot, section), key) for name, (section, key) in NUMERIC_FIELDS.items()}
    return ActiveConditions(**values)


def _numeric(field: str, value: Any, limits: Limits) -> float | int:
    spec = limits.fields.get(field)
    if spec is None:
        raise ConditionsError(f"'{field}' cannot be changed by email (no limit is set for it)")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConditionsError(f"{field} must be a number, got {value!r}")
    if spec.integer:
        if isinstance(value, float) and not value.is_integer():
            raise ConditionsError(f"{field} must be a whole number, got {value!r}")
        value = int(value)
    if not spec.contains(value):
        raise ConditionsError(f"{field}={value} is outside the allowed range {spec.describe()}")
    return value


def _string_set(field: str, value: Any, allowed: frozenset[str] | None, pattern: re.Pattern | None = None) -> frozenset[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConditionsError(f"{field} must be a list of strings")
    for item in value:
        if allowed is not None and item not in allowed:
            raise ConditionsError(f"{field}: '{item}' is not a recognised value")
        if pattern is not None and not pattern.match(item):
            raise ConditionsError(f"{field}: '{item}' is not a valid ticker symbol")
    return frozenset(value)


def _validate_value(field: str, value: Any, cfg: AppConfig) -> Any:
    if field in NUMERIC_FIELDS:
        return _numeric(field, value, cfg.limits)
    if field == "blocked_symbols":
        return _string_set(field, value, None, _SYMBOL)
    if field == "blocked_sectors":
        return _string_set(field, value, GICS_SECTORS)
    if field == "allowed_sectors":
        return None if value is None else _string_set(field, value, GICS_SECTORS)
    if field == "disabled_sources":
        return _string_set(field, value, frozenset(cfg.sources))
    if field in BOOL_FIELDS:
        if not isinstance(value, bool):
            raise ConditionsError(f"{field} must be true or false")
        return value
    raise ConditionsError(f"'{field}' cannot be changed by email")


def validate_change_value(field: str, value: Any, cfg: "AppConfig") -> Any:
    """Public check for one emailed change (S6). Raises ConditionsError with the reason."""
    return _validate_value(field, value, cfg)


def _apply_row(values: dict[str, Any], row: ConditionRow, cfg: AppConfig) -> dict[str, Any]:
    updated = dict(values)
    try:
        for change in row.changes:
            updated[change.field] = _validate_value(change.field, change.value, cfg)
    except ConditionsError as exc:
        raise ConditionsError(f"conditions row '{row.id}': {exc}") from None
    updated["restrictions"] = (*values["restrictions"], *row.restrictions)
    updated["applied_ids"] = (*values["applied_ids"], row.id)
    return updated


def load_active_conditions(cfg: AppConfig, data_dir: Path, as_of: datetime) -> ActiveConditions:
    """Defaults plus every applied change that is in force at `as_of`. Raises ConditionsError if unreadable."""
    if as_of.tzinfo is None:
        raise ValueError("as_of needs a timezone")
    values = base_conditions(cfg.pilot).model_dump()
    path = data_dir / "conditions.jsonl"
    if not path.exists():
        return ActiveConditions(**values)
    for number, line in enumerate(path.read_text().splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = ConditionRow.model_validate_json(line)
        except ValidationError as exc:
            detail = "; ".join(err["msg"] for err in exc.errors())
            raise ConditionsError(f"conditions.jsonl line {number}: {detail}") from None
        if row.effective_at <= as_of:
            values = _apply_row(values, row, cfg)
    return ActiveConditions(**values)
