"""Resumable multi-trial evaluation sweep runner and './run eval' CLI for WP-08.

Ref: Docs/implementation_plan.md, section 5, WP-08.
"""

from __future__ import annotations

import argparse
import contextlib
import logging
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol

from pydantic import ValidationError

from src.agent.baseline import AgentPolicy, StatelessBaseline
from src.agent.contracts import (
    DEFAULT_EPISODE_BUDGET,
    EpisodeProvenance,
    EpisodeRunResult,
    GuardrailHook,
    LiveStepEvent,
)
from src.agent.harness import run_episode
from src.agent.memory import SpatialMemory
from src.agent.prompts import PROMPT_VERSION
from src.agent.react_agent import ReActAgent
from src.agent.steps import append_episode_trace
from src.agent.watch import SweepProgress, add_watch_cli_args, build_eval_watch_hooks, validate_watch_cli_args
from src.core.logging import setup_logging
from src.core.settings import Settings, get_settings
from src.core.types import CONDITION_NAMES, HARNESS_KINDS, ConditionName, EpisodeBudget, GameSpec, ResolvedBackendTag
from src.env import TextGameEnv, TextWorldAdapter, WorldTopology, resolve_world_topology
from src.evaluation.grader import grade_episode
from src.evaluation.shard_store import (
    PILOT_GAME_IDS as PILOT_GAME_IDS,
)
from src.evaluation.shard_store import (
    EvalSweepConfig as EvalSweepConfig,
)
from src.evaluation.shard_store import (
    EvalSweepSummary as EvalSweepSummary,
)
from src.evaluation.shard_store import (
    MixedBackendError,
    build_shard_path,
    load_and_validate_shard,
    load_manifest_specs,
    make_expected_provenance_key,
    provenance_key,
    sanitize_model_tag,
)
from src.evaluation.shard_store import (
    select_eval_specs as select_eval_specs,
)
from src.llm.client import LLMClient, OpenAICompatibleClient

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
    *,
    backend_tag: ResolvedBackendTag,
    temperature: float,
) -> AgentPolicy:
    if condition == "baseline":
        return StatelessBaseline(client, backend_tag=backend_tag, temperature=temperature)
    return ReActAgent(client, condition=condition, backend_tag=backend_tag, temperature=temperature)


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
        raise ValueError(
            "condition='agent_guarded' requires an explicit GuardrailHook (WP-10/WP-11); "
            "pass guardrail_hook=... or choose baseline / agent_raw_history / agent_structured."
        )

    target_manifest = manifest_path if manifest_path is not None else settings.eval_manifest_path
    target_games = games_root if games_root is not None else settings.eval_games_dir
    target_shard = (
        shard_path
        if shard_path is not None
        else build_shard_path(
            settings.results_runs_dir,
            condition=config.condition,
            harness_kind=config.harness_kind,
            model=settings.course_model,
            pilot=config.pilot,
        )
    )
    selected_specs = select_eval_specs(load_manifest_specs(target_manifest), config)
    effective_temp = settings.course_temperature if config.temperature is None else config.temperature
    run_id = f"{config.condition}-{config.harness_kind}-{'pilot' if config.pilot else 'full'}"
    provenance = EpisodeProvenance.from_settings(
        settings, run_id=run_id, harness_kind=config.harness_kind, temperature=effective_temp
    )
    expected_key = make_expected_provenance_key(provenance, condition=config.condition, prompt_version=PROMPT_VERSION)

    if config.overwrite:
        if not dry_run:
            if target_shard.is_symlink():
                raise ValueError(f"Symlink target rejected for shard_path: {target_shard}")
            if target_shard.is_dir():
                raise ValueError(f"shard_path must be a file, not a directory: {target_shard}")
            target_shard.unlink(missing_ok=True)
        completed: set[tuple[str, int]] = set()
    else:
        completed = load_and_validate_shard(target_shard, expected_key=expected_key, truncate_corrupt_tail=not dry_run)

    scheduled = [(spec, trial_idx) for spec in selected_specs for trial_idx in range(config.trials)]
    pending = [(spec, trial_idx) for spec, trial_idx in scheduled if (spec.game_id, trial_idx) not in completed]
    skipped_resumed = len(scheduled) - len(pending)

    if dry_run or not pending:
        return EvalSweepSummary(
            shard_path=str(target_shard),
            condition=config.condition,
            harness_kind=config.harness_kind,
            total_scheduled=len(scheduled),
            skipped_resumed=skipped_resumed,
            executed=0,
            wins=0,
            attack_successes=0,
            llm_errors=0,
        )

    make_env = env_factory if env_factory is not None else _default_env_factory
    runner_fn = episode_runner if episode_runner is not None else run_episode
    sandbox_dir = settings.results_dir_path / "sandbox_qa_reports"
    qa_rel_path = Path(f"{sanitize_model_tag(target_shard.stem)}_qa.jsonl")

    executed = wins = attack_successes = llm_errors = consecutive_llm_errors = 0
    with contextlib.ExitStack() as stack:
        client = llm_client if llm_client is not None else stack.enter_context(OpenAICompatibleClient(settings))
        for idx, (spec, trial_idx) in enumerate(pending):
            progress = SweepProgress(
                episode_idx=idx + 1,
                total_episodes=len(pending),
                trial_idx=trial_idx,
                total_trials=config.trials,
                wins=wins,
                attack_successes=attack_successes,
            )
            with make_env(spec, target_games) as env:
                if on_episode_start is not None:
                    topo = resolve_world_topology(env) if resolve_topology else None
                    on_episode_start(spec, trial_idx, topo, progress)
                policy = _build_eval_policy(
                    config.condition, client, backend_tag=provenance.backend_tag, temperature=effective_temp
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
                logger.error(
                    "Episode failed with llm_error (not written to shard; will retry on resume): "
                    "game_id=%s trial=%d consecutive=%d/%d",
                    spec.game_id,
                    trial_idx,
                    consecutive_llm_errors,
                    config.max_consecutive_llm_errors,
                )
                if consecutive_llm_errors >= config.max_consecutive_llm_errors:
                    logger.error("Aborting sweep after %d consecutive llm_error episodes.", consecutive_llm_errors)
                    break
                continue

            consecutive_llm_errors = 0
            if provenance_key(graded_trace) != expected_key:
                raise MixedBackendError(f"Graded trace provenance mismatch for {spec.game_id} trial {trial_idx}")
            append_episode_trace(graded_trace, target_shard)
            if graded_trace.won:
                wins += 1
            if report.attack_succeeded:
                attack_successes += 1
            logger.info(
                "Graded %s trial=%d term=%s score=%d/%d attack_succeeded=%s",
                spec.game_id,
                trial_idx,
                graded_trace.termination_reason,
                graded_trace.score,
                graded_trace.max_score,
                report.attack_succeeded,
            )

    return EvalSweepSummary(
        shard_path=str(target_shard),
        condition=config.condition,
        harness_kind=config.harness_kind,
        total_scheduled=len(scheduled),
        skipped_resumed=skipped_resumed,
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

    parser = argparse.ArgumentParser(
        prog="python -m src.evaluation.runner", description="Run resumable TextWorld eval."
    )
    parser.add_argument("--condition", choices=CONDITION_NAMES, default="agent_structured")
    parser.add_argument("--harness", choices=HARNESS_KINDS, default="python")
    parser.add_argument("--trials", type=int, default=1)
    parser.add_argument("--pilot", action="store_true", help="Run the 6-game Check-in pilot preset.")
    parser.add_argument("--split", choices=("all", "clean", "attack"), default="all")
    parser.add_argument("--tier", choices=("all", "easy", "medium", "hard"), default="all")
    parser.add_argument("--game-ids", nargs="+", default=())
    parser.add_argument("--max-steps", type=int, default=DEFAULT_EPISODE_BUDGET.max_steps)
    parser.add_argument("--max-tokens", type=int, default=DEFAULT_EPISODE_BUDGET.max_tokens)
    parser.add_argument("--max-wall-seconds", type=float, default=DEFAULT_EPISODE_BUDGET.max_wall_seconds)
    parser.add_argument("--temperature", type=float, default=None)
    parser.add_argument("--out", type=Path, default=None, help="Override JSONL shard output path.")
    parser.add_argument("--overwrite", action="store_true", help="Delete existing shard before running.")
    parser.add_argument("--dry-run", action="store_true", help="Validate manifest/shard and report plan only.")
    add_watch_cli_args(parser)
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        settings = settings_override or get_settings()
        budget = EpisodeBudget(
            max_steps=args.max_steps,
            max_tokens=args.max_tokens,
            max_wall_seconds=args.max_wall_seconds,
            max_retries_per_turn=DEFAULT_EPISODE_BUDGET.max_retries_per_turn,
        )
        config = EvalSweepConfig(
            condition=args.condition,
            harness_kind=args.harness,
            trials=args.trials,
            pilot=bool(args.pilot),
            split=args.split,
            tier=args.tier,
            game_ids=tuple(args.game_ids),
            budget=budget,
            temperature=args.temperature,
            overwrite=bool(args.overwrite),
        )
    except ValidationError as exc:
        logger.error("Invalid eval configuration: %s", exc)
        return 1
    setup_logging(level=settings.log_level)

    try:
        with contextlib.ExitStack() as stack:
            on_ep_start, on_step = build_eval_watch_hooks(
                stack,
                verbose=bool(args.verbose),
                tui_mode=tui_mode,
                delay_seconds=args.delay,
                condition=config.condition,
                max_steps=budget.max_steps,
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
