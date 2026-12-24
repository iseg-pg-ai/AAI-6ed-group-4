"""Statistical aggregation and report-table generation for WP-J4.

Ref: Docs/implementation_plan.md, section 6, WP-J4.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from pathlib import Path

import numpy as np

from src.core.settings import Settings
from src.core.types import EpisodeTrace
from src.evaluation.shard_store import (
    MixedBackendError,
)
from src.evaluation.shard_store import (
    ensure_single_backend as _ensure_single_backend,
)

__all__ = [
    "MixedBackendError",
    "aggregate_condition_metrics",
    "aggregate_security_metrics",
    "compute_pass_at_k",
    "compute_pass_pow_k",
    "ensure_single_backend",
    "main",
    "paired_bootstrap_ci",
    "task_clustered_bootstrap_ci",
    "wilson_ci",
    "write_tables",
]


def wilson_ci(successes: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """Compute a Wilson score confidence interval for independent binary outcomes.

    Args:
        successes: Number of successful per-game outcomes.
        total: Number of independent games, not pooled repeated trials.
        z: Positive normal quantile, defaulting to the two-sided 95% value.

    Returns:
        The lower and upper confidence limits, clamped to ``[0.0, 1.0]``.
    """
    if total < 1 or not 0 <= successes <= total:
        raise ValueError("Require total >= 1 and 0 <= successes <= total.")
    if not math.isfinite(z) or z < 0.0:
        raise ValueError("z must be a finite non-negative value.")

    proportion = successes / total
    z_squared = z * z
    denominator = 1.0 + z_squared / total
    center = (proportion + z_squared / (2.0 * total)) / denominator
    margin = z / denominator * math.sqrt(proportion * (1.0 - proportion) / total + z_squared / (4.0 * total * total))
    lower = max(0.0, center - margin)
    upper = min(1.0, center + margin)
    return min(proportion, lower), max(proportion, upper)


def _validate_trial_wins(trial_wins: Sequence[bool], k: int) -> tuple[int, int]:
    n = len(trial_wins)
    if n < 1 or not 1 <= k <= n:
        raise ValueError("Require a non-empty trial_wins sequence and 1 <= k <= len(trial_wins).")
    return sum(trial_wins), n


def compute_pass_at_k(trial_wins: Sequence[bool], k: int) -> float:
    """Compute unbiased pass@k, the chance of at least one win among k draws."""
    wins, n = _validate_trial_wins(trial_wins, k)
    failures = n - wins
    numerator = math.comb(n, k) - math.comb(failures, k) if failures >= k else math.comb(n, k)
    return max(wins / n, numerator / math.comb(n, k))


def compute_pass_pow_k(trial_wins: Sequence[bool], k: int) -> float:
    """Compute unbiased pass^k as ``comb(wins, k) / comb(trials, k)``."""
    wins, n = _validate_trial_wins(trial_wins, k)
    value = math.comb(wins, k) / math.comb(n, k) if wins >= k else 0.0
    return min(wins / n, value)


def _bootstrap_ci(
    values: Sequence[float],
    n_resamples: int,
    seed: int,
    alpha: float,
) -> tuple[float, float]:
    if not values:
        raise ValueError("Bootstrap requires at least one value.")
    if n_resamples < 1:
        raise ValueError("n_resamples must be at least 1.")
    if not math.isfinite(alpha) or not 0.0 < alpha < 1.0:
        raise ValueError("alpha must be between 0 and 1.")
    if any(not math.isfinite(value) for value in values):
        raise ValueError("Bootstrap values must all be finite.")

    samples = np.asarray(values, dtype=np.float64)
    if len(samples) == 1 or bool(np.all(samples == samples[0])):
        val = float(samples[0])
        return val, val

    scale = float(np.max(np.abs(samples)))
    scaled = samples / scale if scale > 0.0 else samples
    rng = np.random.default_rng(seed)
    means = np.empty(n_resamples, dtype=np.float64)
    batch_size = max(1, min(256, n_resamples))
    for start in range(0, n_resamples, batch_size):
        count = min(batch_size, n_resamples - start)
        indices = rng.integers(0, len(scaled), size=(count, len(scaled)))
        means[start : start + count] = scaled[indices].mean(axis=1)
    bounds = np.quantile(means, (alpha / 2.0, 1.0 - alpha / 2.0), method="linear")
    lo = float(bounds[0]) * scale if scale > 0.0 else float(bounds[0])
    hi = float(bounds[1]) * scale if scale > 0.0 else float(bounds[1])
    sample_min = float(samples.min())
    sample_max = float(samples.max())
    return max(sample_min, min(lo, sample_max)), min(sample_max, max(hi, sample_min))


def task_clustered_bootstrap_ci(
    task_scores: Sequence[float],
    n_resamples: int = 10000,
    seed: int = 42,
    alpha: float = 0.05,
) -> tuple[float, float]:
    """Compute a percentile bootstrap CI by resampling per-game mean scores."""
    return _bootstrap_ci(task_scores, n_resamples, seed, alpha)


def paired_bootstrap_ci(
    deltas: Sequence[float],
    n_resamples: int = 10000,
    seed: int = 42,
    alpha: float = 0.05,
) -> tuple[float, float]:
    """Compute a deterministic percentile bootstrap CI over paired per-task deltas."""
    return _bootstrap_ci(deltas, n_resamples, seed, alpha)


def ensure_single_backend(traces: Sequence[EpisodeTrace]) -> None:
    """Raise MixedBackendError when traces contain different serving provenance."""
    _ensure_single_backend(traces)


def aggregate_condition_metrics(
    traces: Sequence[EpisodeTrace],
    *,
    allow_mixed_backends: bool = False,
) -> list[dict[str, object]]:
    """Aggregate outcome, reliability, efficiency, and paired metrics by condition/harness/split/tier.

    Rows are stratified by ``split`` (``clean`` vs. ``attack``) so paired clean and
    attack games are never pooled. Downstream capability plots (WP-J5) should filter
    ``row["split"] == "clean"``. When mixed backends are explicitly allowed, they
    remain separate output rows. Pass@k and pass^k use the minimum common trial
    count across games in each row.
    """
    from src.evaluation.stats_aggregate import aggregate_condition_metrics as aggregate

    return aggregate(traces, allow_mixed_backends=allow_mixed_backends)


def aggregate_security_metrics(
    traces: Sequence[EpisodeTrace],
    *,
    allow_mixed_backends: bool = False,
) -> list[dict[str, object]]:
    """Aggregate benign/attack outcomes, decoy false positives, and guardrail latency."""
    from src.evaluation.stats_security import aggregate_security_metrics as aggregate

    return aggregate(traces, allow_mixed_backends=allow_mixed_backends)


def write_tables(traces: Sequence[EpisodeTrace], output_dir: Path) -> None:
    """Write generated condition metrics, security matrix, overall/pairwise CSVs, and summary Markdown."""
    provenance = _ensure_single_backend(traces)
    metrics = aggregate_condition_metrics(traces)
    security = aggregate_security_metrics(traces)
    from src.evaluation.shard_store import load_manifest_specs
    from src.evaluation.stats_aggregate import collect_comparability_warnings
    from src.evaluation.stats_report import write_report_tables
    from src.evaluation.stats_summary import aggregate_overall_split_metrics, aggregate_pairwise_deltas

    paired_map: dict[str, str] = {}
    manifest_path = Path("eval/manifest.json")
    if manifest_path.is_file():
        for spec in load_manifest_specs(manifest_path):
            if spec.paired_clean_id is not None:
                paired_map[spec.game_id] = spec.paired_clean_id

    overall = aggregate_overall_split_metrics(traces)
    pairwise = aggregate_pairwise_deltas(traces, paired_clean_by_attack=paired_map or None)
    guardrail_profiles = tuple(sorted({t.guardrail_profile for t in traces if t.guardrail_profile is not None}))
    warnings = collect_comparability_warnings(traces)
    write_report_tables(
        metrics,
        security,
        output_dir,
        overall=overall,
        pairwise=pairwise,
        provenance=provenance,
        guardrail_profiles=guardrail_profiles,
        warnings=warnings,
    )


def main(argv: Sequence[str] | None = None, settings_override: Settings | None = None) -> int:
    """CLI entry point wired to './run analyze'."""
    from src.evaluation.stats_cli import main as analyze_main

    return analyze_main(argv, settings_override)


if __name__ == "__main__":
    raise SystemExit(main())
