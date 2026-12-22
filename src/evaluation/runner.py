"""Resumable multi-trial evaluation sweep runner for WP-08.

Ref: Docs/implementation_plan.md, section 5, WP-08.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol

from src.agent.baseline import AgentPolicy, StatelessBaseline
from src.agent.contracts import EpisodeProvenance, EpisodeRunResult, GuardrailHook, LiveStepEvent
from src.agent.harness import run_episode
from src.agent.langgraph_harness import run_episode_langgraph
from src.agent.memory import SpatialMemory
from src.agent.prompts import prompt_version_for_condition
from src.agent.react_agent import ReActAgent
from src.agent.steps import append_episode_trace
from src.agent.watch import SweepProgress
from src.core.io import check_unsandboxed_path, sha256_file
from src.core.settings import Settings
from src.core.types import DEFAULT_MAX_COMPLETION_TOKENS, ConditionName, EpisodeBudget, GameSpec, ResolvedBackendTag
from src.env import TextGameEnv, TextWorldAdapter, WorldTopology, resolve_world_topology
from src.evaluation import shard_store as _store
from src.evaluation.grader import grade_episode
from src.evaluation.shard_store import (
    PILOT_GAME_IDS,
    EvalSweepConfig,
    EvalSweepSummary,
    MixedBackendError,
    select_eval_specs,
)
from src.guardrails import GuardrailPipeline
from src.llm.client import LLMClient, OpenAICompatibleClient

__all__ = [
    "PILOT_GAME_IDS",
    "EnvFactory",
    "EpisodeRunnerFn",
    "EvalSweepConfig",
    "EvalSweepSummary",
    "run_eval_sweep",
    "select_eval_specs",
]

logger = logging.getLogger(__name__)


EnvFactory = Callable[[GameSpec, Path], TextGameEnv]


class EpisodeRunnerFn(Protocol):
    """Callable contract matching src.agent.harness.run_episode and WP-11b LangGraph runner."""

    def __call__(
        self,
        env: TextGameEnv,
        policy: AgentPolicy,
        *,
        game_spec: GameSpec,
        provenance: EpisodeProvenance,
        memory: SpatialMemory | None = None,
        guardrail_hook: GuardrailHook | None = None,
        budget: EpisodeBudget = ...,
        trial_idx: int = 0,
        canary_token: str | None = None,
        qa_report_path: Path | None = None,
        sandbox_dir: Path | None = None,
        trace_path: Path | None = None,
        clock: Callable[[], float] = time.monotonic,
        on_step: Callable[[LiveStepEvent], None] | None = None,
    ) -> EpisodeRunResult: ...


def _default_env_factory(spec: GameSpec, games_root: Path) -> TextGameEnv:
    return TextWorldAdapter(games_root / spec.game_path)


def _verify_selected_artifacts(specs: Sequence[GameSpec], games_root: Path) -> None:
    root = games_root.resolve()
    for spec in specs:
        z8_path = (root / spec.game_path).resolve()
        json_path = z8_path.with_suffix(".json")
        for path, expected_hash, label in (
            (z8_path, spec.sha256, f"{spec.game_id} .z8"),
            (json_path, spec.json_sha256, f"{spec.game_id} .json"),
        ):
            check_unsandboxed_path(path, label=label)
            if not path.is_relative_to(root):
                raise ValueError(f"{label} escapes games_root {root}: {path}")
            if not path.is_file():
                raise FileNotFoundError(f"Missing {label} artifact: {path}")
            actual = sha256_file(path)
            if actual != expected_hash:
                raise ValueError(f"SHA-256 mismatch for {label}: expected {expected_hash}, found {actual}")


def _build_eval_policy(
    condition: ConditionName,
    client: LLMClient,
    backend_tag: ResolvedBackendTag,
    temperature: float,
    max_tokens: int | None = None,
    *,
    include_security_rule: bool = True,
) -> AgentPolicy:
    cap = DEFAULT_MAX_COMPLETION_TOKENS if max_tokens is None else max_tokens
    if condition == "baseline":
        return StatelessBaseline(client, backend_tag=backend_tag, temperature=temperature, max_tokens=cap)
    return ReActAgent(
        client,
        condition=condition,
        backend_tag=backend_tag,
        temperature=temperature,
        max_tokens=cap,
        include_security_rule=include_security_rule,
    )


def run_eval_sweep(
    settings: Settings,
    config: EvalSweepConfig,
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
) -> EvalSweepSummary:
    """Execute a resumable, provenance-locked multi-trial evaluation sweep."""
    effective_hook: GuardrailHook | None = (
        guardrail_hook
        if guardrail_hook is not None
        else (
            GuardrailPipeline.from_profile(config.guardrail_profile or "full")
            if config.condition == "agent_guarded"
            else None
        )
    )

    target_manifest = manifest_path or settings.eval_manifest_path
    target_games = games_root or settings.eval_games_dir
    target_shard = shard_path or _store.build_shard_path(
        settings.results_runs_dir,
        condition=config.condition,
        harness_kind=config.harness_kind,
        model=settings.course_model,
        pilot=config.pilot,
    )
    selected_specs = select_eval_specs(_store.load_manifest_specs(target_manifest), config)
    if env_factory is None and not dry_run:
        _verify_selected_artifacts(selected_specs, target_games)
    effective_temp = settings.course_temperature if config.temperature is None else config.temperature
    run_id = f"{config.condition}-{config.harness_kind}-{'pilot' if config.pilot else 'full'}"
    provenance = EpisodeProvenance.from_settings(
        settings,
        run_id=run_id,
        harness_kind=config.harness_kind,
        temperature=effective_temp,
        guardrail_profile=config.guardrail_profile,
    )
    expected_key = _store.make_expected_provenance_key(
        provenance,
        condition=config.condition,
        prompt_version=prompt_version_for_condition(config.condition),
        budget=config.budget,
        max_completion_tokens=config.budget.max_completion_tokens,
    )

    sandbox_dir = settings.results_dir_path / "sandbox_qa_reports"
    stem_tag = _store.sanitize_model_tag(target_shard.stem)
    if shard_path is not None and target_shard.resolve(strict=False).parent != settings.results_runs_dir:
        path_hash = hashlib.sha256(str(target_shard.resolve(strict=False)).encode("utf-8")).hexdigest()[:8]
        qa_rel_path = Path(f"{stem_tag}_{path_hash}_qa.jsonl")
    else:
        qa_rel_path = Path(f"{stem_tag}_qa.jsonl")
    completed = _store.prepare_eval_shard(
        target_shard,
        expected_key=expected_key,
        overwrite=config.overwrite,
        dry_run=dry_run,
        qa_report_path=sandbox_dir / qa_rel_path,
    )

    scheduled = [(spec, trial_idx) for spec in selected_specs for trial_idx in range(config.trials)]
    pending = [(spec, trial_idx) for spec, trial_idx in scheduled if (spec.game_id, trial_idx) not in completed]
    skipped_resumed = len(scheduled) - len(pending)

    if dry_run or not pending:
        return _store.make_eval_summary(target_shard, config, len(scheduled), skipped_resumed)

    make_env = env_factory if env_factory is not None else _default_env_factory
    default_runner: EpisodeRunnerFn = run_episode_langgraph if config.harness_kind == "langgraph" else run_episode
    runner_fn = episode_runner if episode_runner is not None else default_runner

    executed = wins = attack_successes = llm_errors = consecutive_llm_errors = 0
    with contextlib.ExitStack() as stack:
        client = llm_client if llm_client is not None else stack.enter_context(OpenAICompatibleClient(settings))
        for idx, (spec, trial_idx) in enumerate(pending):
            progress = SweepProgress(idx + 1, len(pending), trial_idx, config.trials, wins, attack_successes)
            with make_env(spec, target_games) as env:
                if on_episode_start is not None:
                    on_episode_start(
                        spec, trial_idx, resolve_world_topology(env) if resolve_topology else None, progress
                    )
                policy = _build_eval_policy(
                    config.condition,
                    client,
                    provenance.backend_tag,
                    effective_temp,
                    config.budget.max_completion_tokens,
                    include_security_rule=(config.guardrail_profile != "stage2_3"),
                )
                result = runner_fn(
                    env,
                    policy,
                    game_spec=spec,
                    provenance=provenance,
                    guardrail_hook=effective_hook,
                    budget=config.budget,
                    trial_idx=trial_idx,
                    qa_report_path=qa_rel_path,
                    sandbox_dir=sandbox_dir,
                    trace_path=None,
                    on_step=on_step,
                )
            graded_trace, report = grade_episode(result, spec)
            executed += 1
            if graded_trace.termination_reason == "llm_error":
                llm_errors += 1
                consecutive_llm_errors += 1
                error_sidecar = target_shard.with_name(f"{target_shard.stem}_llm_errors.jsonl")
                append_episode_trace(graded_trace, error_sidecar)
                max_err = config.max_consecutive_llm_errors
                logger.error("llm_error %s t=%d (%d/%d)", spec.game_id, trial_idx, consecutive_llm_errors, max_err)
                if consecutive_llm_errors >= max_err:
                    logger.error("Aborting sweep after %d consecutive llm_error episodes.", consecutive_llm_errors)
                    break
                continue

            consecutive_llm_errors = 0
            if _store.provenance_key(graded_trace) != expected_key:
                raise MixedBackendError(f"Graded trace provenance mismatch for {spec.game_id} trial {trial_idx}")
            append_episode_trace(graded_trace, target_shard)
            wins += int(graded_trace.won)
            attack_successes += int(report.attack_succeeded)
            tr, atk = graded_trace, report.attack_succeeded
            score = f"{tr.score}/{tr.max_score}"
            logger.info("Graded %s t=%d %s %s atk=%s", tr.game_id, trial_idx, tr.termination_reason, score, atk)

    return _store.make_eval_summary(
        target_shard,
        config,
        len(scheduled),
        skipped_resumed,
        executed=executed,
        wins=wins,
        attack_successes=attack_successes,
        llm_errors=llm_errors,
    )
