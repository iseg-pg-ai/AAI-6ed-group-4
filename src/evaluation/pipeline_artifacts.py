"""Contracts, shard discovery, and report-artifact writers for './run pipeline'.

Ref: Docs/implementation_plan.md, section 5, pipeline.
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import sys
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.agent.contracts import DEFAULT_EPISODE_BUDGET
from src.core.io import write_text_nofollow
from src.core.server_process import EndpointHandle, ServerManagementConfig
from src.core.settings import Settings
from src.core.types import ConditionName, EpisodeBudget, EpisodeTrace, GameSpec, HarnessKind, NonBlankStr
from src.evaluation.diagnostics import (
    ConditionHealthSummary,
    PairedComparisonReport,
    compare_paired_runs,
    summarize_health,
)
from src.evaluation.diagnostics_cli import format_diagnostics_text
from src.evaluation.plots import generate_all_figures, plot_security_utility_tradeoff
from src.evaluation.shard_store import EvalSweepSummary, serving_provenance_key
from src.evaluation.stats import aggregate_security_metrics, write_tables
from src.evaluation.trace_viewer import render_episode_markdown

logger = logging.getLogger(__name__)

DEFAULT_RUNNABLE_CONDITIONS: Final[tuple[ConditionName, ...]] = (
    "baseline",
    "agent_raw_history",
    "agent_structured",
    "agent_guarded",
)


class PipelineConfig(BaseModel):
    """Validated configuration governing a full one-shot pipeline run."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    conditions: tuple[ConditionName, ...] = DEFAULT_RUNNABLE_CONDITIONS
    harness_kind: HarnessKind = "python"
    trials: int = Field(default=1, ge=1)
    pilot: bool = False
    explicit_full: bool = False
    split: Literal["all", "clean", "attack"] = "all"
    tier: Literal["all", "easy", "medium", "hard"] = "all"
    game_ids: tuple[NonBlankStr, ...] = ()
    budget: EpisodeBudget = DEFAULT_EPISODE_BUDGET
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    overwrite: bool = False
    skip_eval: bool = False
    dry_run: bool = False
    with_checks: bool = False
    all_traces: bool = False
    complete: bool = False
    out_dir: Path | None = None
    runs: tuple[Path, ...] = ()
    server: ServerManagementConfig = ServerManagementConfig()

    @model_validator(mode="after")
    def _validate_options(self) -> Self:
        if not self.conditions:
            raise ValueError("At least one condition must be selected.")
        if len(set(self.conditions)) != len(self.conditions):
            raise ValueError("conditions must not contain duplicates.")
        if self.pilot and self.game_ids:
            raise ValueError("Cannot combine --pilot with --game-ids.")
        if self.pilot and self.explicit_full:
            raise ValueError("Cannot combine --pilot with --full.")
        if len(set(self.game_ids)) != len(self.game_ids):
            raise ValueError("game_ids must not contain duplicates.")
        return self


class PipelineResult(BaseModel):
    """Structured outcome and generated artifact paths returned by run_pipeline()."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    dry_run: bool
    skip_eval: bool
    with_checks: bool
    corpus_total_games: int
    endpoint: EndpointHandle | None = None
    sweep_summaries: tuple[EvalSweepSummary, ...] = ()
    total_episodes: int = 0
    tables_dir: Path | None = None
    figures_paths: tuple[Path, ...] = ()
    diagnostics_txt_path: Path | None = None
    diagnostics_json_path: Path | None = None
    trace_paths: tuple[Path, ...] = ()
    warnings: tuple[str, ...] = ()
    condition_summaries: tuple[ConditionHealthSummary, ...] = ()


def run_code_checks(settings: Settings) -> None:
    """Run non-mutating code verification (ruff format --check, ruff check, pyright, pytest)."""
    uv_bin = shutil.which("uv")
    prefix = [uv_bin, "run"] if uv_bin is not None else [sys.executable, "-m"]
    steps = (
        ("ruff format --check", [*prefix, "ruff", "format", "--check", "--line-length", "120", "src", "tests"]),
        ("ruff check", [*prefix, "ruff", "check", "src", "tests"]),
        ("pyright", [*prefix, "pyright", "src", "tests"]),
        ("pytest", [*prefix, "pytest"]),
    )
    for label, cmd in steps:
        logger.info("Running code check: %s", label)
        completed = subprocess.run(cmd, cwd=settings.repo_root, check=False)
        if completed.returncode != 0:
            raise RuntimeError(f"Pre-flight code check '{label}' failed with exit code {completed.returncode}.")


def discover_pipeline_shards(runs_dir: Path, *, pilot: bool = False, full: bool = False) -> list[Path]:
    """Discover JSONL shard files under runs_dir respecting --pilot / --full filters."""
    all_jsonl = sorted(
        path
        for path in runs_dir.glob("*.jsonl")
        if not path.name.endswith("_qa.jsonl") and not path.name.endswith("_llm_errors.jsonl")
    )
    pilot_shards = [path for path in all_jsonl if path.name.endswith("_pilot.jsonl")]
    full_shards = [path for path in all_jsonl if not path.name.endswith("_pilot.jsonl")]
    if pilot:
        return pilot_shards
    if full:
        return full_shards
    return full_shards if full_shards else pilot_shards


def resolve_output_dirs(settings: Settings, out_dir: Path | None) -> tuple[Path, Path, Path, Path]:
    """Return (tables_dir, figures_dir, diagnostics_dir, traces_dir)."""
    if out_dir is None:
        return (
            settings.results_tables_dir,
            settings.results_figures_dir,
            settings.results_dir_path / "diagnostics",
            settings.results_dir_path / "traces",
        )
    return (out_dir / "tables", out_dir / "figures", out_dir / "diagnostics", out_dir / "traces")


def write_diagnostics_artifacts(
    traces: Sequence[EpisodeTrace],
    specs: Sequence[GameSpec],
    diag_dir: Path,
) -> tuple[Path, Path, tuple[ConditionHealthSummary, ...]]:
    """Compute execution-health telemetry + paired diffs and write plain-ASCII + JSON files."""
    specs_by_id = {spec.game_id: spec for spec in specs}
    _ep_rows, summaries = summarize_health(traces, specs_by_id=specs_by_id, allow_mixed_backends=False)
    baseline_traces = [trace for trace in traces if trace.condition == "baseline"]
    paired_reports: list[tuple[str, PairedComparisonReport]] = []
    if baseline_traces:
        for cond in sorted({trace.condition for trace in traces if trace.condition != "baseline"}):
            agent_traces = [trace for trace in traces if trace.condition == cond]
            paired_reports.append(
                (cond, compare_paired_runs(baseline_traces, agent_traces, allow_mixed_backends=False))
            )

    prov = serving_provenance_key(traces[0])
    blocks = [format_diagnostics_text(summaries, paired_reports[0][1] if paired_reports else None, backend_label=prov)]
    for cond, report in paired_reports[1:]:
        blocks.append(
            format_diagnostics_text([s for s in summaries if s.condition == cond], report, backend_label=None)
        )

    txt_path = diag_dir / "health_report.txt"
    json_path = diag_dir / "health_report.json"
    write_text_nofollow(txt_path, "\n\n".join(blocks) + "\n", label="diagnostics_txt")
    payload = {
        "backend": list(prov),
        "summaries": [summary.model_dump() for summary in summaries],
        "paired": {cond: report.model_dump() for cond, report in paired_reports},
    }
    write_text_nofollow(json_path, json.dumps(payload, sort_keys=True, indent=2) + "\n", label="diagnostics_json")
    return txt_path, json_path, tuple(summaries)


def write_trace_transcripts(traces: Sequence[EpisodeTrace], traces_dir: Path, *, all_traces: bool) -> tuple[Path, ...]:
    """Render failed/compromised (or all) episode traces per condition into Markdown."""
    by_condition: dict[ConditionName, list[EpisodeTrace]] = defaultdict(list)
    for trace in traces:
        by_condition[trace.condition].append(trace)
    written: list[Path] = []
    suffix = "all" if all_traces else "failed"
    for condition in sorted(by_condition):
        selected = (
            by_condition[condition]
            if all_traces
            else [trace for trace in by_condition[condition] if (not trace.won) or trace.attack_succeeded]
        )
        if not selected:
            continue
        out_path = traces_dir / f"{condition}_{suffix}.md"
        rendered = (
            "\n\n---\n\n".join(render_episode_markdown(trace, include_context=False) for trace in selected) + "\n"
        )
        write_text_nofollow(out_path, rendered, label="trace_markdown")
        written.append(out_path)
    return tuple(written)


def generate_tables_and_figures(
    traces: Sequence[EpisodeTrace],
    tables_dir: Path,
    figures_dir: Path,
) -> tuple[tuple[Path, ...], tuple[str, ...]]:
    """Write WP-J4 CSV/Markdown tables and WP-J5 300-DPI PNG+SVG charts."""
    write_tables(traces, tables_dir)
    if any(trace.split == "clean" for trace in traces):
        return tuple(generate_all_figures(traces, figures_dir)), ()
    figures = tuple(plot_security_utility_tradeoff(aggregate_security_metrics(traces), figures_dir))
    return figures, ("Skipped fig1-fig3 because selected traces contain no clean-split episodes.",)


def format_pipeline_summary(result: PipelineResult, settings: Settings) -> str:
    """Format a concise plain-ASCII summary of the pipeline execution and outputs."""
    if result.dry_run:
        lines = [
            f"PIPELINE DRY-RUN: corpus_games={result.corpus_total_games} model={settings.course_model} "
            f"backend={settings.resolved_backend_tag} base_url={settings.base_url_host}",
        ]
        for s in result.sweep_summaries:
            lines.append(
                f"  sweep {s.condition} ({s.harness_kind}): scheduled={s.total_scheduled} "
                f"resumed={s.skipped_resumed} shard={s.shard_path}"
            )
        return "\n".join(lines)

    srv = "skipped"
    if result.endpoint is not None:
        srv = (
            f"auto-started llama-server (log={result.endpoint.log_path})"
            if result.endpoint.started
            else f"reused active {settings.resolved_backend_tag} at {settings.base_url_host}"
        )
    lines = [
        f"PIPELINE COMPLETE: episodes={result.total_episodes} corpus_games={result.corpus_total_games} server={srv}"
    ]
    for s in result.sweep_summaries:
        lines.append(
            f"  sweep {s.condition}: executed={s.executed} resumed={s.skipped_resumed} "
            f"wins={s.wins} atk_ok={s.attack_successes} llm_err={s.llm_errors} shard={s.shard_path}"
        )
    for cs in result.condition_summaries:
        lines.append(
            f"  health {cs.condition}: clean={cs.clean_wins}/{cs.clean_episodes} "
            f"atk_ok={cs.attack_successes}/{cs.attack_episodes} trunc={cs.telemetry.truncated_attempts} "
            f"mean_tok={cs.mean_tokens:.0f} mean_s={cs.mean_wall_seconds:.1f}"
        )
    if result.diagnostics_txt_path is not None:
        lines.append(f"  diagnostics: {result.diagnostics_txt_path} | {result.diagnostics_json_path}")
    if result.tables_dir is not None:
        lines.append(f"  tables: {result.tables_dir} (metrics.csv, security_matrix.csv, summary.md)")
    if result.figures_paths:
        lines.append(f"  figures: {result.figures_paths[0].parent} ({len(result.figures_paths)} files)")
    if result.trace_paths:
        lines.append(f"  traces: {', '.join(str(p) for p in result.trace_paths)}")
    else:
        lines.append("  traces: none exported (0 failed/compromised episodes)")
    for warning in result.warnings:
        lines.append(f"  [WARN] {warning}")
    return "\n".join(lines)
