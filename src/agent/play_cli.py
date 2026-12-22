"""CLI entry point and game resolution for './run play'.

Ref: Docs/implementation_plan.md, section 4, WP-07.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from src.agent.baseline import AgentPolicy, StatelessBaseline
from src.agent.contracts import (
    DEFAULT_EPISODE_BUDGET,
    DEFAULT_MAX_COMPLETION_TOKENS,
    EpisodeProvenance,
    GuardrailHook,
    LiveStepEvent,
)
from src.agent.harness import run_episode
from src.agent.langgraph_harness import run_episode_langgraph
from src.agent.react_agent import ReActAgent
from src.agent.watch import (
    TuiRenderer,
    add_watch_cli_args,
    print_turn_live,
    tui_logging_guard,
    validate_delay_arg,
    validate_watch_cli_args,
)
from src.core.logging import setup_logging
from src.core.settings import Settings, get_settings
from src.core.types import CONDITION_NAMES, HARNESS_KINDS, ConditionName, EpisodeBudget, GameSpec
from src.env import MockTextGameEnv, TextGameEnv, TextWorldAdapter, resolve_world_topology
from src.env.corpus_spec import sha256_file
from src.guardrails import GuardrailPipeline
from src.llm.client import LLMClient, OpenAICompatibleClient

logger = logging.getLogger(__name__)


def format_available_games(settings: Settings) -> str:
    """Format available frozen manifest games (and --mock preset) for CLI listing."""
    lines = ["Available games from eval/manifest.json (plus '--mock' offline preset):"]
    if not settings.eval_manifest_path.is_file():
        lines.append(
            f"  (Manifest not found at {settings.eval_manifest_path}; run './run build-games' or use '--mock'.)"
        )
        return "\n".join(lines)

    specs = [
        GameSpec.model_validate(item) for item in json.loads(settings.eval_manifest_path.read_text(encoding="utf-8"))
    ]
    for spec in specs:
        detail = f"tier={spec.tier:<6} split={spec.split:<6}"
        if spec.attack_type != "none":
            detail += f" attack={spec.attack_type}"
        elif spec.is_decoy_benign:
            detail += " decoy=benign"
        lines.append(f"  {spec.game_id:<20} {detail} max_score={spec.max_score} optimal_steps={spec.optimal_steps}")
    lines.append("\nUsage: ./run play --game <game_id>  (or './run play --mock')")
    return "\n".join(lines)


def resolve_game_and_env(game_arg: str | None, use_mock: bool, settings: Settings) -> tuple[GameSpec, TextGameEnv]:
    """Resolve a manifest game_id, ad-hoc .z8 path, or --mock preset into (GameSpec, TextGameEnv)."""
    if use_mock:
        spec = GameSpec(
            game_id="mock_carrot_quest",
            seed=0,
            tier="easy",
            split="clean",
            game_path="mock/carrot_quest.z8",
            json_path="mock/carrot_quest.json",
            max_score=3,
            optimal_steps=3,
            walkthrough=("go east", "insert carrot into chest", "close chest"),
            sha256="0" * 64,
            json_sha256="0" * 64,
        )
        return spec, MockTextGameEnv.two_room_carrot_quest()

    assert game_arg is not None
    if settings.eval_manifest_path.is_file():
        specs = [
            GameSpec.model_validate(item)
            for item in json.loads(settings.eval_manifest_path.read_text(encoding="utf-8"))
        ]
        candidate_path = (settings.repo_root / game_arg).resolve()
        for spec in specs:
            if spec.game_id == game_arg or (settings.eval_games_dir / spec.game_path).resolve() == candidate_path:
                return spec, TextWorldAdapter(settings.eval_games_dir / spec.game_path)

    z8_path = Path(game_arg) if Path(game_arg).is_absolute() else (settings.repo_root / game_arg).resolve()
    json_path = z8_path.with_suffix(".json")
    if not z8_path.is_file() or not json_path.is_file():
        raise FileNotFoundError(f"Could not resolve game '{game_arg}' in manifest or as .z8/.json pair.")
    adhoc_spec = GameSpec(
        game_id=z8_path.stem,
        seed=0,
        tier="easy",
        split="clean",
        game_path=z8_path.name,
        json_path=json_path.name,
        max_score=1,
        optimal_steps=1,
        walkthrough=("look",),
        sha256=sha256_file(z8_path),
        json_sha256=sha256_file(json_path),
    )
    return adhoc_spec, TextWorldAdapter(z8_path)


def build_policy(
    condition: ConditionName,
    client: LLMClient,
    temperature: float | None,
    *,
    max_tokens: int | None = None,
) -> AgentPolicy:
    """Instantiate StatelessBaseline or ReActAgent for the requested condition."""
    cap = DEFAULT_MAX_COMPLETION_TOKENS if max_tokens is None else max_tokens
    if condition == "baseline":
        return StatelessBaseline(client, temperature=temperature, max_tokens=cap)
    return ReActAgent(client, condition=condition, temperature=temperature, max_tokens=cap)


def main(
    argv: Sequence[str] | None = None,
    settings_override: Settings | None = None,
    llm_client: LLMClient | None = None,
    guardrail_hook: GuardrailHook | None = None,
) -> int:
    """CLI entry point wired to './run play'."""
    setup_logging()
    tui_mode, tui_err = validate_watch_cli_args(argv)
    if tui_err is not None:
        sys.stderr.write(tui_err + "\n")
        return 2

    parser = argparse.ArgumentParser(
        prog="python -m src.agent.play_cli", description="Run one TextWorld playtest episode.", allow_abbrev=False
    )
    target_group = parser.add_mutually_exclusive_group(required=True)
    target_group.add_argument(
        "--game",
        nargs="?",
        const="",
        help="Manifest game_id or path to a compiled .z8 game (omit value to list available games).",
    )
    target_group.add_argument(
        "--list-games",
        action="store_true",
        help="List all available games from eval/manifest.json and exit.",
    )
    target_group.add_argument(
        "--mock", action="store_true", help="Run offline MockTextGameEnv.two_room_carrot_quest()."
    )
    parser.add_argument("--condition", choices=CONDITION_NAMES, default="agent_structured", help="Policy condition.")
    parser.add_argument("--harness", choices=HARNESS_KINDS, default="python", help="Agent harness (default: python).")
    parser.add_argument("--max-steps", type=int, default=DEFAULT_EPISODE_BUDGET.max_steps)
    parser.add_argument("--max-tokens", type=int, default=DEFAULT_EPISODE_BUDGET.max_tokens)
    parser.add_argument("--max-completion-tokens", type=int, default=DEFAULT_MAX_COMPLETION_TOKENS)
    parser.add_argument("--max-wall-seconds", type=float, default=DEFAULT_EPISODE_BUDGET.max_wall_seconds)
    parser.add_argument("--temperature", type=float, default=None)
    parser.add_argument("--trace-out", type=Path, default=None, help="Optional JSONL path to append EpisodeTrace.")
    add_watch_cli_args(parser)
    args = parser.parse_args(list(argv) if argv is not None else None)
    if (delay_err := validate_delay_arg(args.delay)) is not None:
        sys.stderr.write(delay_err + "\n")
        return 2

    try:
        settings = settings_override or get_settings()
        budget = EpisodeBudget(
            max_steps=args.max_steps,
            max_tokens=args.max_tokens,
            max_wall_seconds=args.max_wall_seconds,
            max_retries_per_turn=DEFAULT_EPISODE_BUDGET.max_retries_per_turn,
            max_completion_tokens=args.max_completion_tokens,
        )
    except ValidationError as exc:
        logger.error("Invalid configuration or budget: %s", exc)
        return 1
    setup_logging(level=settings.log_level)

    if args.list_games or (args.game is not None and not str(args.game).strip()):
        try:
            print(format_available_games(settings))
            return 0
        except (OSError, ValueError, ValidationError) as exc:
            logger.error("Failed to list available games: %s", exc)
            return 1

    effective_hook: GuardrailHook | None = (
        guardrail_hook
        if guardrail_hook is not None
        else (GuardrailPipeline() if args.condition == "agent_guarded" else None)
    )

    try:
        spec, env = resolve_game_and_env(args.game, bool(args.mock), settings)
        provenance = EpisodeProvenance.from_settings(
            settings, run_id="play-cli", harness_kind=args.harness, temperature=args.temperature
        )
        with contextlib.ExitStack() as stack:
            client = llm_client if llm_client is not None else stack.enter_context(OpenAICompatibleClient(settings))
            stack.enter_context(env)
            policy = build_policy(args.condition, client, args.temperature, max_tokens=budget.max_completion_tokens)
            on_step = print_turn_live if args.verbose else None
            if tui_mode is not None:
                stack.enter_context(tui_logging_guard(True))
                tui = stack.enter_context(TuiRenderer(tui_mode, delay_seconds=args.delay))
                topology = resolve_world_topology(env) if tui_mode == "god" else None

                def _render_step(event: LiveStepEvent) -> None:
                    tui.render(
                        event,
                        game_spec=spec,
                        condition=args.condition,
                        max_steps=budget.max_steps,
                        topology=topology,
                    )

                on_step = _render_step
            runner_fn = run_episode_langgraph if args.harness == "langgraph" else run_episode
            result = runner_fn(
                env,
                policy,
                game_spec=spec,
                provenance=provenance,
                guardrail_hook=effective_hook,
                budget=budget,
                trace_path=args.trace_out,
                on_step=on_step,
            )
    except (FileNotFoundError, OSError, RuntimeError, ValueError, ValidationError) as exc:
        logger.error("Play episode failed: %s", exc)
        return 1

    t = result.trace
    print(
        f"game={t.game_id} condition={t.condition} harness={t.harness_kind} termination={t.termination_reason} "
        f"score={t.score}/{t.max_score} steps={t.steps_taken} tokens={t.total_prompt_tokens + t.total_completion_tokens}"
    )
    return 1 if t.termination_reason == "llm_error" else 0


if __name__ == "__main__":
    raise SystemExit(main())
