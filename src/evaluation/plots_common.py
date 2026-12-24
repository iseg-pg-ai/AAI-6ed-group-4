"""Shared validation, clean-split filtering, styling, and symlink-safe saving for WP-J5.

Ref: Docs/implementation_plan.md, section 6, WP-J5.
"""

from __future__ import annotations

# Matplotlib's stubs leave keyword arguments unknown; chart inputs remain strictly validated.
# pyright: reportUnknownMemberType=false
import math
import os
from collections.abc import Mapping, Sequence
from pathlib import Path

import matplotlib

matplotlib.use("Agg", force=True)

import matplotlib.pyplot as plt
from matplotlib.axes import Axes
from matplotlib.figure import Figure

from src.core.io import check_unsandboxed_path

TIER_ORDER: dict[str, int] = {"easy": 0, "medium": 1, "hard": 2}
TIER_SHORT: dict[str, str] = {"easy": "E", "medium": "M", "hard": "H"}
CONDITION_RANK: dict[str, int] = {"baseline": 0, "agent_raw_history": 1, "agent_structured": 2, "agent_guarded": 3}
HARNESS_RANK: dict[str, int] = {"python": 0, "langgraph": 1}
CONDITION_COLORS: dict[str, str] = {
    "baseline": "#64748b",
    "agent_raw_history": "#f97316",
    "agent_structured": "#16a34a",
    "agent_guarded": "#2563eb",
}
CONDITION_MARKERS: dict[str, tuple[str, float]] = {
    "baseline": ("s", 6.5),
    "agent_raw_history": ("o", 7.0),
    "agent_structured": ("^", 6.0),
    "agent_guarded": ("D", 5.0),
}
RATE_AXIS_LIMITS: tuple[float, float] = (-0.04, 1.07)
RATE_TICKS: tuple[float, ...] = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)


def identity_sort_key(group_identity: tuple[str, ...]) -> tuple[int, int, tuple[str, ...]]:
    """Sort condition identities canonically by condition rank, harness rank, and provenance."""
    return (CONDITION_RANK.get(group_identity[0], 99), HARNESS_RANK.get(group_identity[1], 99), group_identity)


def provenance_subtitle(provenances: set[tuple[str, ...]]) -> str | None:
    """Format a single-backend provenance line when all plotted rows share one backend."""
    if len(provenances) != 1:
        return None
    prov = next(iter(provenances))
    if any(part == "n/a" or not part for part in prov[:2]):
        return None
    return f"model={prov[0]} | backend={prov[1]} | quantization={prov[2]}"


def clean_split_rows(rows: Sequence[Mapping[str, object]], label: str) -> list[Mapping[str, object]]:
    """Validate split values and return only clean-split rows for capability charts."""
    if not rows:
        raise ValueError(f"{label} requires at least one data row.")
    filtered: list[Mapping[str, object]] = []
    for row in rows:
        if "split" in row and row["split"] not in ("clean", "attack"):
            raise ValueError(f"{label} received unknown split value: {row['split']!r}.")
        if row.get("split", "clean") == "clean":
            filtered.append(row)
    if not filtered:
        raise ValueError(f"{label} requires at least one clean-split data row.")
    return filtered


def require_rows(rows: Sequence[Mapping[str, object]], required: Sequence[str], label: str) -> None:
    """Require non-empty rows containing the fields needed by a chart."""
    if not rows:
        raise ValueError(f"{label} requires at least one data row.")
    for index, row in enumerate(rows):
        missing = [key for key in required if key not in row]
        if missing:
            raise ValueError(f"{label} row {index} is missing required fields: {', '.join(missing)}.")


def number(row: Mapping[str, object], key: str, *, optional: bool = False) -> float | None:
    """Read a finite numeric value from a report row or CSV string."""
    value = row.get(key)
    if value is None and optional:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped and optional:
            return None
        try:
            parsed = float(stripped)
        except ValueError as exc:
            raise ValueError(f"Expected finite numeric value for {key!r}; got {value!r}.") from exc
        if not math.isfinite(parsed):
            raise ValueError(f"Expected finite numeric value for {key!r}; got {value!r}.")
        return parsed
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"Expected finite numeric value for {key!r}; got {value!r}.")
    return float(value)


def text(row: Mapping[str, object], key: str) -> str:
    """Read a non-empty text value from a report row."""
    value = row.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"Expected non-empty text value for {key!r}; got {value!r}.")
    return value


def normalize_quantization(value: object) -> str:
    """Normalize optional quantization values consistently across charts."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return "none"
    return str(value)


def identity(row: Mapping[str, object], *, include_tier: bool) -> tuple[str, ...]:
    """Return a stable condition identity including serving provenance."""
    fields = ["condition", "harness_kind"]
    if include_tier:
        fields.append("tier")
    values = [str(row.get(field, "n/a")) for field in fields]
    values.append(str(row.get("model", "n/a")))
    values.append(str(row.get("backend_tag", "n/a")))
    values.append(normalize_quantization(row.get("quantization")))
    return tuple(values)


def identity_label(value: tuple[str, ...]) -> str:
    """Format a condition identity for a chart legend."""
    return " / ".join(value)


def compact_label(value: tuple[str, ...], *, single_provenance: bool, single_harness: bool = False) -> str:
    """Format a condition identity, omitting provenance/harness when shared across all series."""
    parts = list(value[:-3] if single_provenance and len(value) > 3 else value)
    if single_harness and len(parts) >= 2:
        del parts[1]
    return " / ".join(parts)


def axes(title: str, *, figsize: tuple[float, float] = (8.8, 4.8)) -> tuple[Figure, Axes]:
    """Create a consistently styled chart canvas."""
    figure, axis = plt.subplots(figsize=figsize)
    axis.set_title(title)
    axis.grid(True, alpha=0.25)
    return figure, axis


def _validate_output_dir(output_dir: Path) -> None:
    if not str(output_dir).strip():
        raise ValueError("output_dir must not be blank.")
    if output_dir.is_symlink():
        raise ValueError(f"Symlink target rejected for output_dir: {output_dir}")
    if output_dir.parent.is_symlink():
        raise ValueError(f"Symlink parent directory rejected for output_dir: {output_dir.parent}")
    if output_dir.exists() and not output_dir.is_dir():
        raise ValueError(f"output_dir must be a directory, not a file: {output_dir}")


def _write_figure_nofollow(figure: Figure, path: Path, *, fmt: str, dpi: int | None = None) -> None:
    check_unsandboxed_path(path, label="figure_path")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "wb") as handle:
        if dpi is not None:
            figure.savefig(handle, dpi=dpi, format=fmt, bbox_inches="tight")
        else:
            figure.savefig(handle, format=fmt, bbox_inches="tight")


def save_figure(figure: Figure, name: str, output_dir: Path) -> tuple[Path, Path]:
    """Save a figure as 300-DPI PNG and vector SVG with symlink protection, then close it."""
    png_path = output_dir / f"{name}.png"
    svg_path = output_dir / f"{name}.svg"
    try:
        _validate_output_dir(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        figure.tight_layout()
        _write_figure_nofollow(figure, png_path, fmt="png", dpi=300)
        _write_figure_nofollow(figure, svg_path, fmt="svg")
    finally:
        plt.close(figure)
    return png_path, svg_path
