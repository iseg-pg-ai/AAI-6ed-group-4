"""Single-command CLI entry point wired to './run pipeline'.

Ref: Docs/implementation_plan.md, section 5, pipeline.
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from pydantic import ValidationError

from src.agent.contracts import DEFAULT_EPISODE_BUDGET, DEFAULT_MAX_COMPLETION_TOKENS, GuardrailHook, LiveStepEvent
from src.agent.watch import SweepProgress, print_turn_live
from src.core.logging import setup_logging
from src.core.server_launcher import DEFAULT_SERVER_BINARY, ServerLauncherError
from src.core.server_process import PopenFactory, ProbeFn, ServerManagementConfig, default_popen, probe_llm_endpoint
from src.core.settings import Settings, get_settings
from src.core.types import CONDITION_NAMES, HARNESS_KINDS, EpisodeBudget, GameSpec
from src.env import WorldTopology
from src.evaluation.pipeline import (
    DEFAULT_RUNNABLE_CONDITIONS,
    PipelineConfig,
    SweepRunnerFn,
    run_code_checks,
    run_pipeline,
)
from src.evaluation.pipeline_artifacts import format_pipeline_summary
from src.evaluation.runner import EnvFactory, EpisodeRunnerFn, run_eval_sweep
from src.evaluation.shard_store import MixedBackendError
from src.evaluation.validate_eval import EvalManifestError
from src.llm.client import LLMClient

logger = logging.getLogger(__name__)

_PIPELINE_HELP_EPILOG = """\
What './run pipeline' runs end-to-end:
  1. [optional] --with-checks: runs ruff format --check, ruff check, pyright, pytest.
  2. Preflight corpus validation: checks eval/manifest.json + all .z8/.json SHA-256 hashes.
  3. Automatic server management (no second terminal needed):
       - Probes COURSE_BASE_URL first. If Ollama, AI Studio, or llama-server is already
         running, it reuses it directly and leaves it running afterwards.
       - If local llama.cpp is configured in .env and not running yet, it automatically
         starts 'llama-server --jinja' in the background (logs to .cache/logs/llama-server.log),
         waits until the model is loaded, runs all sweeps, and stops it cleanly on finish or Ctrl+C.
  4. Multi-condition eval sweeps: runs 'baseline', 'agent_raw_history', 'agent_structured',
     and 'agent_guarded' in sequence (resuming existing shards unless --overwrite is passed).
  5. Diagnostics ('diagnose'): writes plain-ASCII + JSON health & paired baseline diffs.
  6. Statistics ('analyze'): writes metrics.csv, security_matrix.csv, and summary.md.
  7. Charts ('WP-J5'): writes all 4 pairs of 300-DPI PNG + SVG figures.
  8. Failure transcripts ('render-trace'): exports Markdown logs for failed/attacked episodes.

Common commands (copy-paste ready):
  ./run pipeline --pilot
      Fast 6-game Check-in pilot across all 4 runnable conditions + all reports & charts.

  ./run pipeline --full --trials 3
      Full 45-game corpus (3 trials x 45 games x 4 conditions) + all reports & charts.

  ./run pipeline --full --trials 3 --max-completion-tokens 2048 --overwrite --complete
      One-shot clean wipe + full sweep + parity_t0 + 2x2 guardrail ablation + blind red-team.

  ./run pipeline --pilot --with-checks
      Run code/type/offline unit tests first, then run the full pilot pipeline.

  ./run pipeline --skip-eval
      Skip LLM inference/server startup and regenerate diagnostics, tables, charts,
      and failed transcripts from existing JSONL shards under results/runs/.

  ./run pipeline --pilot --dry-run
      Preview server plan, conditions, episode counts, and output paths without calling any LLM.

  ./run pipeline --pilot --overwrite
      Delete old matching pilot shards + _qa.jsonl sandboxes and run from scratch.

Generated output directories (default under results/, override with --out-dir):
  results/runs/*.jsonl                      Raw per-episode JSONL shards
  results/diagnostics/health_report.{txt,json}
                                            Execution-health counters + paired diffs vs baseline
  results/tables/{metrics.csv,security_matrix.csv,summary.md}
                                            Statistical tables with 95% CIs & pass@k / pass^k
  results/figures/fig1..4.{png,svg}         Four 300-DPI PNG + vector SVG charts
  results/traces/*_failed.md                Markdown transcripts + loop warnings for failures
"""


def build_pipeline_arg_parser() -> argparse.ArgumentParser:
    """Build the ArgumentParser for './run pipeline' with detailed help."""
    parser = argparse.ArgumentParser(
        prog="./run pipeline",
        description="Run the full TextWorld QA evaluation pipeline in one command (auto-managing llama-server).",
        epilog=_PIPELINE_HELP_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    scope = parser.add_argument_group("Scope & mode (choose one when running)")
    scope.add_argument("--pilot", action="store_true", help="Run the 6-game Check-in pilot preset.")
    scope.add_argument("--full", action="store_true", help="Run the full frozen 45-game corpus.")
    scope.add_argument("--game-ids", nargs="+", default=(), help="Run specific manifest game IDs.")
    scope.add_argument("--skip-eval", action="store_true", help="Skip LLM inference and analyze existing shards.")
    scope.add_argument("--dry-run", action="store_true", help="Validate corpus & print plan without running LLM.")
    scope.add_argument("--with-checks", action="store_true", help="Run ruff, pyright, and offline pytest before eval.")
    scope.add_argument(
        "--complete",
        action="store_true",
        help="Also run parity_t0, 2x2 guardrail ablation, and blind red-team suites + secondary tables.",
    )

    sweep = parser.add_argument_group("Sweep & budget options")
    sweep.add_argument(
        "--conditions",
        nargs="+",
        choices=CONDITION_NAMES,
        default=list(DEFAULT_RUNNABLE_CONDITIONS),
        help="Conditions to run (default: baseline agent_raw_history agent_structured agent_guarded).",
    )
    sweep.add_argument("--harness", choices=HARNESS_KINDS, default="python", help="Agent harness (default: python).")
    sweep.add_argument("--trials", type=int, default=1, help="Trials per game (default: 1; use 3 for pass@k/pass^k).")
    sweep.add_argument("--split", choices=("all", "clean", "attack"), default="all", help="Filter game split.")
    sweep.add_argument("--tier", choices=("all", "easy", "medium", "hard"), default="all", help="Filter tier.")
    sweep.add_argument("--max-steps", type=int, default=DEFAULT_EPISODE_BUDGET.max_steps)
    sweep.add_argument("--max-tokens", type=int, default=DEFAULT_EPISODE_BUDGET.max_tokens)
    sweep.add_argument("--max-completion-tokens", type=int, default=DEFAULT_MAX_COMPLETION_TOKENS)
    sweep.add_argument("--max-wall-seconds", type=float, default=DEFAULT_EPISODE_BUDGET.max_wall_seconds)
    sweep.add_argument("--temperature", type=float, default=None, help="Override COURSE_TEMPERATURE.")
    sweep.add_argument("--overwrite", action="store_true", help="Reset matching JSONL shards before running.")
    sweep.add_argument("--runs", nargs="+", type=Path, default=(), help="Explicit shard path(s) for --skip-eval.")

    srv = parser.add_argument_group("Automatic llama-server management")
    srv.add_argument("--no-serve", action="store_true", help="Do not auto-start llama-server if unreachable.")
    srv.add_argument("--binary", default=DEFAULT_SERVER_BINARY, help="Path or name of llama-server executable.")
    srv.add_argument("--model", type=Path, default=None, help="Override LLAMA_MODEL_PATH to GGUF weights.")
    srv.add_argument("--ngl", type=int, default=None, help="Override LLAMA_NGL GPU layers.")
    srv.add_argument("--ctx", type=int, default=None, help="Override LLAMA_CTX context window.")
    srv.add_argument("--download", action="store_true", help="Download missing known GGUF weights before launching.")
    srv.add_argument("--server-timeout", type=float, default=180.0, help="Seconds to wait for server health (180).")

    out = parser.add_argument_group("Output & live progress")
    out.add_argument("--out-dir", type=Path, default=None, help="Write reports under this directory.")
    out.add_argument("--all-traces", action="store_true", help="Export Markdown transcripts for winning episodes too.")
    out.add_argument(
        "-v", "--verbose", action="store_true", help="Print live turn-by-turn reasoning/actions to stderr."
    )
    return parser


def _pipeline_config_from_args(args: argparse.Namespace) -> PipelineConfig:
    budget = EpisodeBudget(
        max_steps=args.max_steps,
        max_tokens=args.max_tokens,
        max_wall_seconds=args.max_wall_seconds,
        max_retries_per_turn=DEFAULT_EPISODE_BUDGET.max_retries_per_turn,
        max_completion_tokens=args.max_completion_tokens,
    )
    server = ServerManagementConfig(
        allow_autostart=not bool(args.no_serve),
        binary=str(args.binary),
        model_path=args.model,
        ngl=args.ngl,
        ctx=args.ctx,
        auto_download=bool(args.download),
        startup_timeout_s=float(args.server_timeout),
    )
    return PipelineConfig(
        conditions=tuple(args.conditions),
        harness_kind=args.harness,
        trials=args.trials,
        pilot=bool(args.pilot),
        explicit_full=bool(args.full),
        split=args.split,
        tier=args.tier,
        game_ids=tuple(args.game_ids),
        budget=budget,
        temperature=args.temperature,
        overwrite=bool(args.overwrite),
        skip_eval=bool(args.skip_eval),
        dry_run=bool(args.dry_run),
        with_checks=bool(args.with_checks),
        all_traces=bool(args.all_traces),
        complete=bool(args.complete),
        out_dir=args.out_dir,
        runs=tuple(args.runs),
        server=server,
    )


def main(
    argv: Sequence[str] | None = None,
    settings_override: Settings | None = None,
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
) -> int:
    """CLI entry point wired to './run pipeline'."""
    setup_logging()
    parser = build_pipeline_arg_parser()
    argv_list = list(argv) if argv is not None else sys.argv[1:]
    if not argv_list:
        parser.print_help()
        return 0

    args = parser.parse_args(argv_list)
    if not (args.pilot or args.full or args.game_ids or args.skip_eval):
        sys.stderr.write(
            "Specify a scope: --pilot (6 games), --full (45 games), --game-ids <id...>, or --skip-eval.\n"
            "Run './run pipeline' with no arguments for the full usage guide.\n"
        )
        return 2

    try:
        settings = settings_override or get_settings()
        setup_logging(level=settings.log_level)
        config = _pipeline_config_from_args(args)
        on_episode_start: Callable[[GameSpec, int, WorldTopology | None, SweepProgress], None] | None = None
        on_step: Callable[[LiveStepEvent], None] | None = None
        if args.verbose and not args.dry_run and not args.skip_eval:

            def _on_ep(spec: GameSpec, trial_idx: int, _t: WorldTopology | None, _p: SweepProgress) -> None:
                sys.stderr.write(f"=== {spec.game_id} (trial={trial_idx}, tier={spec.tier}) ===\n")
                sys.stderr.flush()

            on_episode_start = _on_ep
            on_step = print_turn_live

        result = run_pipeline(
            settings,
            config,
            llm_client=llm_client,
            env_factory=env_factory,
            guardrail_hook=guardrail_hook,
            episode_runner=episode_runner,
            sweep_runner=sweep_runner,
            probe_fn=probe_fn,
            popen_fn=popen_fn,
            code_check_fn=code_check_fn,
            manage_server=manage_server,
            on_step=on_step,
            on_episode_start=on_episode_start,
        )
    except KeyboardInterrupt:
        sys.stderr.write("Pipeline interrupted by user.\n")
        return 130
    except (
        EvalManifestError,
        FileNotFoundError,
        MixedBackendError,
        OSError,
        RuntimeError,
        ServerLauncherError,
        ValidationError,
        ValueError,
    ) as exc:
        logger.error("Pipeline failed: %s", exc)
        return 1

    print(format_pipeline_summary(result, settings))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
