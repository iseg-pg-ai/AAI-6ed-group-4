# Evaluation Subsystem (`src/evaluation/`)

Deterministic grading, 2-tier provenance-locked shards, execution-health diagnostics, trace rendering, statistical aggregation, and publication plotting (`WP-08`, `WP-09`, `WP-J2`–`WP-J5`).

## Package Map
- **Validation & Grading:** `validate_eval.py`, `grader.py`.
- **Provenance & Shards:** `provenance.py`, `shard_store.py`.
- **Execution & Orchestration:** `runner.py`, `eval_cli.py`, `pipeline.py`, `pipeline_suites.py`, `pipeline_artifacts.py`, `pipeline_cli.py`.
- **Diagnostics & Traces:** `diagnostics_types.py`, `diagnostics.py`, `diagnostics_cli.py`, `trace_analysis.py`, `trace_viewer.py`.
- **Statistics (`./run analyze`):** `stats.py`, `stats_fields.py`, `stats_aggregate.py`, `stats_security.py`, `stats_summary.py`, `stats_report.py`, `stats_cli.py`.
- **Figures (`generate_all_figures`):** `plots.py`, `plots_common.py`, `plots_metrics.py`, `plots_cost.py`, `plots_security.py`, `plots_security_fallback.py`.

## Silent-Failure Invariants
- **100% Pure Python:** Never import `textworld` anywhere in `src/evaluation/` (`WP-J2`–`WP-J5` Windows parity).
- **Two-Tier Provenance Lock (`provenance.py`):** Single-shard `--resume` enforces the 10-field `ShardProvenanceKey` (`model, backend_tag, quantization, harness_kind, condition, temperature, prompt_version, budget_key, reasoning_effort, guardrail_profile`); cross-condition aggregation calls `ensure_single_backend()` rejecting mixed 3-field `ServingProvenanceKey` or mixed `reasoning_effort` (`MixedBackendError`).
- **Crash-Safe Shards & Canary Delegation:** Corrupt-tail truncation uses `O_NOFOLLOW` (`shard_store.py` / `src/core/io.py`); `grader.py` delegates `contains_canary_leak` to `src/guardrails/patterns.py` and scans all unblocked tool args.
- **Statistical & Plotting Contracts:** Keep 10,000 bootstrap resamples and `< 1e-12` / `'-0.000'` float-dust clamping across `stats*.py`; never conflate `N/A (no tool)` with `0%`. In `plots*.py`, enforce headless `matplotlib.use("Agg")`, 300-DPI PNG + SVG pairs, `split == "clean"` filter on `fig1`–`fig3`, and canonical `CONDITION_COLORS` ordering.
