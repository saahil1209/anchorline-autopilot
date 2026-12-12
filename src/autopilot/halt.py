"""The halt switch: data/HALT. Only Saahil deletes it (CLAUDE.md)."""
from pathlib import Path

HALT_FILE = "HALT"


def _path(data_dir: Path) -> Path:
    return data_dir / HALT_FILE


def is_halted(data_dir: Path) -> bool:
    return _path(data_dir).exists()


def halt_reason(data_dir: Path) -> str | None:
    path = _path(data_dir)
    return path.read_text().strip() if path.exists() else None


def create_halt(data_dir: Path, reason: str) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    _path(data_dir).write_text(reason.strip() + "\n")
