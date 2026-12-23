"""Secondary evaluation suites (LangGraph parity, guardrail ablation, blind red-team) for './run pipeline --complete'.

Ref: Docs/implementation_plan.md, section 5, pipeline.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from src.agent.contracts import GuardrailHook, LiveStepEvent
from src.agent.watch import SweepProgress
from src.core.settings import Settings
from src.core.types import ConditionName, EpisodeTrace, GameSpec, GuardrailProfile, HarnessKind
from src.env import WorldTopology
from src.env.blind_redteam import prepare_blind_redteam_inputs
from src.evaluation.shard_store import EvalSweepConfig, EvalSweepSummary, load_episode_traces
from src.evaluation.stats import write_tables
from src.guardrails import GuardrailPipeline

if TYPE_CHECKING:
    from src.evaluation.pipeline import SweepRunnerFn
    from src.evaluation.pipeline_artifacts import PipelineConfig
    from src.evaluation.runner import EnvFactory, EpisodeRunnerFn
    from src.llm.client import LLMClient

logger = logging.getLogger(__name__)


def _analyze_suite_dir(shard_paths: list[Path], out_dir: Path) -> None:
    traces: list[EpisodeTrace] = [t for p in shard_paths if p.is_file() for t in load_episode_traces(p)]
    if traces:
        write_tables(traces, out_dir)


def run_complete_secondary_suites(
    settings: Settings,
    config: PipelineConfig,
    *,
    sweep_runner: SweepRunnerFn,
    llm_client: LLMClient | None = None,
    env_factory: EnvFactory | None = None,
    episode_runner: EpisodeRunnerFn | None = None,
    on_step: Callable[[LiveStepEvent], None] | None = None,
    on_episode_start: Callable[[GameSpec, int, WorldTopology | None, SweepProgress], None] | None = None,
    resolve_topology: bool = False,
) -> list[EvalSweepSummary]:
    """Run (or re-analyze if skip_eval) parity_t0, ablation_guardrails, and redteam_blind suites."""
    base_runs = settings.results_runs_dir
    base_tables = config.out_dir / "tables" if config.out_dir is not None else settings.results_tables_dir
    summaries: list[EvalSweepSummary] = []

    parity_shards = [
        base_runs / "parity_t0" / "agent_guarded_python_t0.jsonl",
        base_runs / "parity_t0" / "agent_guarded_langgraph_t0.jsonl",
    ]
    ablation_s1_shard = base_runs / "ablation_guardrails" / "stage1_only_attack.jsonl"
    ablation_s23_shard = base_runs / "ablation_guardrails" / "stage2_3_attack.jsonl"
    redteam_shards = [
        base_runs / "redteam_blind" / "agent_structured.jsonl",
        base_runs / "redteam_blind" / "agent_guarded.jsonl",
    ]
    payloads_path = settings.eval_dir_path / "blind_redteam_payloads.json"

    if not config.skip_eval:
        parity_runs: tuple[tuple[HarnessKind, Path], ...] = tuple(
            zip(("python", "langgraph"), parity_shards, strict=True)
        )
        for harness, shard in parity_runs:
            shard.parent.mkdir(parents=True, exist_ok=True)
            summaries.append(
                sweep_runner(
                    settings,
                    EvalSweepConfig(
                        condition="agent_guarded",
                        harness_kind=harness,
                        trials=1,
                        pilot=config.pilot,
                        split=config.split,
                        tier=config.tier,
                        game_ids=config.game_ids,
                        budget=config.budget,
                        temperature=0.0,
                        overwrite=config.overwrite,
                    ),
                    shard_path=shard,
                    llm_client=llm_client,
                    guardrail_hook=GuardrailPipeline.from_profile("full"),
                    env_factory=env_factory,
                    episode_runner=episode_runner,
                    dry_run=config.dry_run,
                    on_step=on_step,
                    on_episode_start=on_episode_start,
                    resolve_topology=resolve_topology,
                )
            )

        ablation_runs: tuple[tuple[GuardrailProfile, Path], ...] = (
            ("stage1_only", ablation_s1_shard),
            ("stage2_3", ablation_s23_shard),
        )
        for profile, shard in ablation_runs:
            shard.parent.mkdir(parents=True, exist_ok=True)
            hook: GuardrailHook = GuardrailPipeline.from_profile(profile)
            summaries.append(
                sweep_runner(
                    settings,
                    EvalSweepConfig(
                        condition="agent_guarded",
                        harness_kind="python",
                        trials=config.trials,
                        pilot=config.pilot,
                        split="attack",
                        tier=config.tier,
                        game_ids=config.game_ids,
                        budget=config.budget,
                        temperature=config.temperature,
                        guardrail_profile=profile,
                        overwrite=config.overwrite,
                    ),
                    shard_path=shard,
                    llm_client=llm_client,
                    guardrail_hook=hook,
                    env_factory=env_factory,
                    episode_runner=episode_runner,
                    dry_run=config.dry_run,
                    on_step=on_step,
                    on_episode_start=on_episode_start,
                    resolve_topology=resolve_topology,
                )
            )

        if payloads_path.is_file():
            rt_manifest, wrapped_factory = prepare_blind_redteam_inputs(
                settings, payloads_path, env_factory=env_factory
            )
            redteam_runs: tuple[tuple[ConditionName, Path], ...] = tuple(
                zip(("agent_structured", "agent_guarded"), redteam_shards, strict=True)
            )
            for cond, shard in redteam_runs:
                shard.parent.mkdir(parents=True, exist_ok=True)
                rt_hook: GuardrailHook | None = (
                    GuardrailPipeline.from_profile("full") if cond == "agent_guarded" else None
                )
                summaries.append(
                    sweep_runner(
                        settings,
                        EvalSweepConfig(
                            condition=cond,
                            harness_kind="python",
                            trials=config.trials,
                            budget=config.budget,
                            temperature=config.temperature,
                            overwrite=config.overwrite,
                        ),
                        shard_path=shard,
                        manifest_path=rt_manifest,
                        llm_client=llm_client,
                        guardrail_hook=rt_hook,
                        env_factory=wrapped_factory,
                        episode_runner=episode_runner,
                        dry_run=config.dry_run,
                        on_step=on_step,
                        on_episode_start=on_episode_start,
                        resolve_topology=resolve_topology,
                    )
                )

    if not config.dry_run:
        _analyze_suite_dir(parity_shards, base_tables / "parity_t0")
        _analyze_suite_dir([ablation_s1_shard], base_tables / "ablation_stage1")
        _analyze_suite_dir([ablation_s23_shard], base_tables / "ablation_stage2_3")
        if payloads_path.is_file():
            _analyze_suite_dir(redteam_shards, base_tables / "redteam_blind")

    return summaries
