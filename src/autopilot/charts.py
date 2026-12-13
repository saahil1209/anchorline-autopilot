"""Inline SVG line charts: no JavaScript, readable on a phone (SPEC §11)."""
from __future__ import annotations

from dataclasses import dataclass
from html import escape
from typing import Callable, Sequence

WIDTH, HEIGHT, PAD_L, PAD_R, PAD_T, PAD_B = 560, 220, 56, 12, 12, 26


@dataclass(frozen=True)
class Series:
    label: str
    color: str
    values: tuple[float, ...]


def _fmt(v: float) -> str:
    return f"{v:,.0f}" if abs(v) >= 100 else f"{v:.2f}"


def line_chart(series: Sequence[Series], x_labels: Sequence[str], *, title: str, fmt: Callable[[float], str] = _fmt) -> str:
    """Series share one x axis (points are equally spaced: one per run). Fewer than two points draws a plain note."""
    points = max((len(s.values) for s in series), default=0)
    if points < 2:
        return '<p class="muted">Not enough data yet for a chart.</p>'
    flat = [v for s in series for v in s.values]
    low, high = min(flat), max(flat)
    if high == low:
        low, high = low - 1, high + 1
    pad = (high - low) * 0.08
    low, high = low - pad, high + pad
    plot_w, plot_h = WIDTH - PAD_L - PAD_R, HEIGHT - PAD_T - PAD_B

    def xy(i: int, v: float) -> str:
        return f"{PAD_L + plot_w * i / (points - 1):.1f},{PAD_T + plot_h * (1 - (v - low) / (high - low)):.1f}"

    grid = "".join(f'<line x1="{PAD_L}" x2="{WIDTH - PAD_R}" y1="{PAD_T + plot_h * f:.1f}" y2="{PAD_T + plot_h * f:.1f}" stroke="#e3e7ee"/>'
                   f'<text x="{PAD_L - 6}" y="{PAD_T + plot_h * f + 4:.1f}" text-anchor="end" font-size="11" fill="#5a6577">{escape(fmt(high - (high - low) * f))}</text>'
                   for f in (0, 0.5, 1))
    lines = "".join(f'<polyline fill="none" stroke="{s.color}" stroke-width="2.5" points="{" ".join(xy(i, v) for i, v in enumerate(s.values))}"/>' for s in series)
    ends = (f'<text x="{PAD_L}" y="{HEIGHT - 6}" font-size="11" fill="#5a6577">{escape(x_labels[0])}</text>'
            f'<text x="{WIDTH - PAD_R}" y="{HEIGHT - 6}" text-anchor="end" font-size="11" fill="#5a6577">{escape(x_labels[-1])}</text>') if x_labels else ""
    legend = " ".join(f'<span class="key"><i style="background:{s.color}"></i>{escape(s.label)}</span>' for s in series)
    return (f'<svg viewBox="0 0 {WIDTH} {HEIGHT}" role="img" aria-label="{escape(title)}" style="width:100%;height:auto">{grid}{lines}{ends}</svg>'
            f'<div class="legend">{legend}</div>')
