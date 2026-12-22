"""CLI entry point and argument parsing for './run eval' (WP-08).

Ref: Docs/implementation_plan.md, section 5, WP-08.
"""

from __future__ import annotations

import argparse
import contextlib
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from src.agent.contracts import DEFAULT_EPISODE_BUDGET, DEFAULT_MAX_COMPLETION_TOKENS, GuardrailHook
from src.agent.watch import (
    add_watch_cli_args,
    build_eval_watch_hooks,
    validate_delay_arg,
    validate_watch_cli_args,
)
from src.core.logging import setup_logging
from src.core.settings import Settings, get_settings
from src.core.types import CONDITION_NAMES, GUARDRAIL_PROFILES, HARNESS_KINDS, EpisodeBudget
from src.evaluation.runner import EnvFactory, EpisodeRunnerFn, run_eval_sweep
from src.evaluation.shard_store import EvalSweepConfig, MixedBackendError
from src.llm.client import LLMClient

logger = logging.getLogger(__name__)


def build_eval_arg_parser() -> argparse.ArgumentParser:
    """Build the ArgumentParser for './run eval'."""
    parser = argparse.ArgumentParser(
        prog="python -m src.evaluation.eval_cli",
        description="Run resumable TextWorld eval.",
        allow_abbrev=False,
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
    parser.add_argument("--max-completion-tokens", type=int, default=DEFAULT_MAX_COMPLETION_TOKENS)
    parser.add_argument("--max-wall-seconds", type=float, default=DEFAULT_EPISODE_BUDGET.max_wall_seconds)
    parser.add_argument("--temperature", type=float, default=None)
    parser.add_argument(
        "--guardrail-profile",
        choices=GUARDRAIL_PROFILES,
        default=None,
        help="Ablation profile for agent_guarded (requires --condition agent_guarded and --out).",
    )
    parser.add_argument("--out", type=Path, default=None, help="Override JSONL shard output path.")
    parser.add_argument("--overwrite", action="store_true", help="Delete existing shard before running.")
    parser.add_argument("--dry-run", action="store_true", help="Validate manifest/shard and report plan only.")
    add_watch_cli_args(parser)
    return parser


def eval_config_from_args(args: argparse.Namespace) -> EvalSweepConfig:
    """Build a validated EvalSweepConfig from parsed './run eval' CLI arguments."""
    budget = EpisodeBudget(
        max_steps=args.max_steps,
        max_tokens=args.max_tokens,
        max_wall_seconds=args.max_wall_seconds,
        max_retries_per_turn=DEFAULT_EPISODE_BUDGET.max_retries_per_turn,
        max_completion_tokens=getattr(args, "max_completion_tokens", DEFAULT_MAX_COMPLETION_TOKENS),
    )
    return EvalSweepConfig(
        condition=args.condition,
        harness_kind=args.harness,
        trials=args.trials,
        pilot=bool(args.pilot),
        split=args.split,
        tier=args.tier,
        game_ids=tuple(args.game_ids),
        budget=budget,
        temperature=args.temperature,
        guardrail_profile=getattr(args, "guardrail_profile", None),
        overwrite=bool(args.overwrite),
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
    if args.guardrail_profile is not None:
        if args.condition != "agent_guarded":
            sys.stderr.write("Invalid --guardrail-profile usage: requires --condition agent_guarded.\n")
            return 2
        if args.out is None:
            sys.stderr.write("Invalid --guardrail-profile usage: requires explicit --out shard path.\n")
            return 2

    try:
        settings = settings_override or get_settings()
        config = eval_config_from_args(args)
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
