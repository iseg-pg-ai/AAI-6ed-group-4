"""Resumable multi-trial evaluation sweep runner and './run eval' CLI for WP-08.

Ref: Docs/implementation_plan.md, section 5, WP-08.
"""

from __future__ import annotations

import contextlib
import logging
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol

from pydantic import ValidationError

from src.agent.baseline import AgentPolicy, StatelessBaseline
from src.agent.contracts import EpisodeProvenance, EpisodeRunResult, GuardrailHook, LiveStepEvent
from src.agent.harness import run_episode
from src.agent.memory import SpatialMemory
from src.agent.prompts import PROMPT_VERSION
from src.agent.react_agent import ReActAgent
from src.agent.steps import append_episode_trace
from src.agent.watch import (
    SweepProgress,
    build_eval_arg_parser,
    build_eval_watch_hooks,
    validate_delay_arg,
    validate_watch_cli_args,
)
from src.core.logging import setup_logging
from src.core.settings import Settings, get_settings
from src.core.types import ConditionName, EpisodeBudget, GameSpec, ResolvedBackendTag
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
from src.llm.client import LLMClient, OpenAICompatibleClient

__all__ = [
    "PILOT_GAME_IDS",
    "EnvFactory",
    "EpisodeRunnerFn",
    "EvalSweepConfig",
    "EvalSweepSummary",
    "main",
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


def _build_eval_policy(
    condition: ConditionName,
    client: LLMClient,
    backend_tag: ResolvedBackendTag,
    temperature: float,
    max_tokens: int | None = None,
) -> AgentPolicy:
    cap = _store.DEFAULT_MAX_COMPLETION_TOKENS if max_tokens is None else max_tokens
    if condition == "baseline":
        return StatelessBaseline(client, backend_tag=backend_tag, temperature=temperature, max_tokens=cap)
    return ReActAgent(client, condition=condition, backend_tag=backend_tag, temperature=temperature, max_tokens=cap)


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
    if config.harness_kind == "langgraph" and episode_runner is None:
        raise ValueError("LangGraph harness requires WP-11b episode_runner.")
    if config.condition == "agent_guarded" and guardrail_hook is None:
        raise ValueError("condition='agent_guarded' requires an explicit GuardrailHook (WP-10/WP-11).")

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
    effective_temp = settings.course_temperature if config.temperature is None else config.temperature
    run_id = f"{config.condition}-{config.harness_kind}-{'pilot' if config.pilot else 'full'}"
    provenance = EpisodeProvenance.from_settings(
        settings, run_id=run_id, harness_kind=config.harness_kind, temperature=effective_temp
    )
    expected_key = _store.make_expected_provenance_key(
        provenance,
        condition=config.condition,
        prompt_version=PROMPT_VERSION,
        max_completion_tokens=config.budget.max_completion_tokens,
    )

    sandbox_dir = settings.results_dir_path / "sandbox_qa_reports"
    qa_rel_path = Path(f"{_store.sanitize_model_tag(target_shard.stem)}_qa.jsonl")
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
    runner_fn = episode_runner if episode_runner is not None else run_episode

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
                )
                result = runner_fn(
                    env,
                    policy,
                    game_spec=spec,
                    provenance=provenance,
                    guardrail_hook=guardrail_hook,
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


def main(
    argv: Sequence[str] | None = None,
    settings_override: Settings | None = None,
    llm_client: LLMClient | None = None,
    env_factory: EnvFactory | None = None,
    guardrail_hook: GuardrailHook | None = None,
    episode_runner: EpisodeRunnerFn | None = None,
) -> int:
    """CLI entry point wired to './run eval'."""
    setup_logging()
    tui_mode, tui_err = validate_watch_cli_args(argv)
    if tui_err is not None:
        sys.stderr.write(tui_err + "\n")
        return 2

    args = build_eval_arg_parser().parse_args(list(argv) if argv is not None else None)
    if (delay_err := validate_delay_arg(args.delay)) is not None:
        sys.stderr.write(delay_err + "\n")
        return 2

    try:
        settings = settings_override or get_settings()
        config = _store.eval_config_from_args(args)
    except ValidationError as exc:
        logger.error("Invalid eval configuration: %s", exc)
        return 1
    setup_logging(level=settings.log_level)

    try:
        with contextlib.ExitStack() as stack:
            on_ep_start, on_step = (
                (None, None)
                if args.dry_run
                else build_eval_watch_hooks(
                    stack,
                    verbose=bool(args.verbose),
                    tui_mode=tui_mode,
                    delay_seconds=args.delay,
                    condition=config.condition,
                    max_steps=config.budget.max_steps,
                )
            )
            summary = run_eval_sweep(
                settings,
                config,
                shard_path=args.out,
                llm_client=llm_client,
                guardrail_hook=guardrail_hook,
                env_factory=env_factory,
                episode_runner=episode_runner,
                dry_run=bool(args.dry_run),
                on_step=on_step,
                on_episode_start=on_ep_start,
                resolve_topology=(tui_mode == "god"),
            )
    except (FileNotFoundError, MixedBackendError, OSError, RuntimeError, ValueError, ValidationError) as exc:
        logger.error("Evaluation sweep failed: %s", exc)
        return 1

    print(
        f"condition={summary.condition} harness={summary.harness_kind} scheduled={summary.total_scheduled} "
        f"resumed={summary.skipped_resumed} executed={summary.executed} wins={summary.wins} "
        f"attacks={summary.attack_successes} llm_errors={summary.llm_errors} shard={summary.shard_path}"
    )
    return 1 if summary.llm_errors > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
