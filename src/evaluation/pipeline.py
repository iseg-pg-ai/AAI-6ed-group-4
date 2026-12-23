"""End-to-end single-command orchestration across corpus, server, eval, diagnostics, tables, plots, and traces.

Ref: Docs/implementation_plan.md, section 5, pipeline.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from src.agent.contracts import GuardrailHook, LiveStepEvent
from src.agent.watch import SweepProgress
from src.core.io import ensure_unsandboxed_dir
from src.core.server_process import (
    EndpointHandle,
    ManagedLlamaServer,
    PopenFactory,
    ProbeFn,
    default_popen,
    probe_llm_endpoint,
)
from src.core.settings import Settings
from src.core.types import ConditionName, GameSpec
from src.env import WorldTopology
from src.evaluation.pipeline_artifacts import (
    DEFAULT_RUNNABLE_CONDITIONS,
    PipelineConfig,
    PipelineResult,
    discover_pipeline_shards,
    generate_tables_and_figures,
    resolve_output_dirs,
    run_code_checks,
    write_diagnostics_artifacts,
    write_trace_transcripts,
)
from src.evaluation.pipeline_suites import run_complete_secondary_suites
from src.evaluation.runner import EnvFactory, EpisodeRunnerFn, run_eval_sweep
from src.evaluation.shard_store import (
    EvalSweepConfig,
    EvalSweepSummary,
    ensure_single_backend,
    load_episode_traces,
)
from src.evaluation.validate_eval import EvalManifestError, load_manifest, validate_manifest
from src.guardrails import GuardrailPipeline
from src.llm.client import LLMClient

__all__ = [
    "DEFAULT_RUNNABLE_CONDITIONS",
    "PipelineConfig",
    "PipelineResult",
    "SweepRunnerFn",
    "discover_pipeline_shards",
    "run_code_checks",
    "run_pipeline",
]

logger = logging.getLogger(__name__)


class SweepRunnerFn(Protocol):
    """Callable matching src.evaluation.runner.run_eval_sweep."""

    def __call__(
        self,
        settings: Settings,
        config: EvalSweepConfig,
        /,
        *,
        shard_path: Path | None = None,
        manifest_path: Path | None = None,
        games_root: Path | None = None,
        llm_client: LLMClient | None = None,
        guardrail_hook: GuardrailHook | None = None,
        env_factory: EnvFactory | None = None,
        episode_runner: EpisodeRunnerFn | None = None,
        dry_run: bool = False,
        on_step: Callable[[LiveStepEvent], None] | None = None,
        on_episode_start: Callable[[GameSpec, int, WorldTopology | None, SweepProgress], None] | None = None,
        resolve_topology: bool = False,
    ) -> EvalSweepSummary: ...


def _build_sweep_config(config: PipelineConfig, condition: ConditionName) -> EvalSweepConfig:
    return EvalSweepConfig(
        condition=condition,
        harness_kind=config.harness_kind,
        trials=config.trials,
        pilot=config.pilot,
        split=config.split,
        tier=config.tier,
        game_ids=config.game_ids,
        budget=config.budget,
        temperature=config.temperature,
        overwrite=config.overwrite,
    )


def _resolve_condition_hook(condition: ConditionName, override: GuardrailHook | None) -> GuardrailHook | None:
    """Apply GuardrailPipeline (or caller override) strictly to agent_guarded; keep other conditions unguarded."""
    if condition != "agent_guarded":
        return None
    return override if override is not None else GuardrailPipeline()


def run_pipeline(
    settings: Settings,
    config: PipelineConfig,
    *,
    llm_client: LLMClient | None = None,
    env_factory: EnvFactory | None = None,
    guardrail_hook: GuardrailHook | None = None,
    episode_runner: EpisodeRunnerFn | None = None,
    sweep_runner: SweepRunnerFn = run_eval_sweep,
    probe_fn: ProbeFn = probe_llm_endpoint,
    popen_fn: PopenFactory = default_popen,
    code_check_fn: Callable[[Settings], None] = run_code_checks,
    manage_server: bool | None = None,
    on_step: Callable[[LiveStepEvent], None] | None = None,
    on_episode_start: Callable[[GameSpec, int, WorldTopology | None, SweepProgress], None] | None = None,
    resolve_topology: bool = False,
) -> PipelineResult:
    """Execute corpus validation, optional code checks, auto-served eval sweeps, and all report artifacts."""
    if config.with_checks and not config.dry_run:
        code_check_fn(settings)

    manifest_errors = validate_manifest(settings.eval_manifest_path, settings.eval_games_dir)
    if manifest_errors:
        raise EvalManifestError(manifest_errors)
    specs = load_manifest(settings.eval_manifest_path)

    tables_dir, figures_dir, diag_dir, traces_dir = resolve_output_dirs(settings, config.out_dir)
    if config.out_dir is not None and not config.dry_run:
        ensure_unsandboxed_dir(config.out_dir, label="out_dir")
    sweep_summaries: list[EvalSweepSummary] = []
    shard_paths: list[Path] = []
    endpoint_handle: EndpointHandle | None = None

    if config.dry_run:
        if not config.skip_eval:
            for condition in config.conditions:
                summary = sweep_runner(
                    settings,
                    _build_sweep_config(config, condition),
                    llm_client=llm_client,
                    guardrail_hook=_resolve_condition_hook(condition, guardrail_hook),
                    env_factory=env_factory,
                    episode_runner=episode_runner,
                    dry_run=True,
                )
                sweep_summaries.append(summary)
                shard_paths.append(Path(summary.shard_path))
        if config.complete:
            sweep_summaries.extend(
                run_complete_secondary_suites(
                    settings,
                    config,
                    sweep_runner=sweep_runner,
                    llm_client=llm_client,
                    env_factory=env_factory,
                    episode_runner=episode_runner,
                )
            )
        return PipelineResult(
            dry_run=True,
            skip_eval=config.skip_eval,
            with_checks=config.with_checks,
            corpus_total_games=len(specs),
            sweep_summaries=tuple(sweep_summaries),
            tables_dir=tables_dir,
        )

    if config.skip_eval:
        shard_paths = (
            list(config.runs)
            if config.runs
            else discover_pipeline_shards(settings.results_runs_dir, pilot=config.pilot, full=config.explicit_full)
        )
        if not shard_paths:
            raise FileNotFoundError(f"No matching JSONL run shards found under {settings.results_runs_dir}.")
    else:
        should_manage = (llm_client is None) if manage_server is None else manage_server
        server_ctx = (
            ManagedLlamaServer(settings, config.server, probe_fn=probe_fn, popen_fn=popen_fn)
            if should_manage
            else contextlib.nullcontext(None)
        )
        with server_ctx as endpoint_handle:
            for condition in config.conditions:
                logger.info("=== Running sweep: condition=%s harness=%s ===", condition, config.harness_kind)
                summary = sweep_runner(
                    settings,
                    _build_sweep_config(config, condition),
                    llm_client=llm_client,
                    guardrail_hook=_resolve_condition_hook(condition, guardrail_hook),
                    env_factory=env_factory,
                    episode_runner=episode_runner,
                    dry_run=False,
                    on_step=on_step,
                    on_episode_start=on_episode_start,
                    resolve_topology=resolve_topology,
                )
                sweep_summaries.append(summary)
                shard_paths.append(Path(summary.shard_path))
            if config.complete:
                sweep_summaries.extend(
                    run_complete_secondary_suites(
                        settings,
                        config,
                        sweep_runner=sweep_runner,
                        llm_client=llm_client,
                        env_factory=env_factory,
                        episode_runner=episode_runner,
                        on_step=on_step,
                        on_episode_start=on_episode_start,
                        resolve_topology=resolve_topology,
                    )
                )

    unique_shards = list(dict.fromkeys(shard_paths))
    all_traces = [trace for path in unique_shards if path.is_file() for trace in load_episode_traces(path)]
    if not all_traces:
        raise RuntimeError("Pipeline produced zero saved EpisodeTrace records (check server logs / llm_error count).")
    ensure_single_backend(all_traces)

    txt_path, json_path, cond_summaries = write_diagnostics_artifacts(all_traces, specs, diag_dir)
    figures_paths, warnings = generate_tables_and_figures(all_traces, tables_dir, figures_dir)
    trace_paths = write_trace_transcripts(all_traces, traces_dir, all_traces=config.all_traces)
    if config.skip_eval and config.complete:
        run_complete_secondary_suites(settings, config, sweep_runner=sweep_runner)

    return PipelineResult(
        dry_run=False,
        skip_eval=config.skip_eval,
        with_checks=config.with_checks,
        corpus_total_games=len(specs),
        endpoint=endpoint_handle,
        sweep_summaries=tuple(sweep_summaries),
        total_episodes=len(all_traces),
        tables_dir=tables_dir,
        figures_paths=figures_paths,
        diagnostics_txt_path=txt_path,
        diagnostics_json_path=json_path,
        trace_paths=trace_paths,
        warnings=warnings,
        condition_summaries=cond_summaries,
    )
