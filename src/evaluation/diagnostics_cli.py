"""CLI and plain-ASCII formatting for './run diagnose' (WP-09 execution-health diagnostics).

Ref: Docs/implementation_plan.md, section 5, WP-09.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from src.core.logging import setup_logging
from src.core.settings import Settings, get_settings
from src.core.types import EpisodeTrace
from src.evaluation.diagnostics import (
    ConditionHealthSummary,
    PairedComparisonReport,
    compare_paired_runs,
    summarize_health,
)
from src.evaluation.shard_store import (
    MixedBackendError,
    ServingProvenanceKey,
    ensure_single_backend,
    load_episode_traces,
    load_manifest_specs,
    serving_provenance_key,
)

logger = logging.getLogger(__name__)


def format_episode_telemetry_table(trace: EpisodeTrace) -> str:
    """Format a compact numeric per-turn telemetry table for one EpisodeTrace."""
    head = (
        f"EPISODE TELEMETRY: {trace.game_id} "
        f"({trace.condition}, t={trace.trial_idx}, {trace.termination_reason}, {trace.score}/{trace.max_score})"
    )
    cols = (
        "step | calls | trunc | finish     | parse            | tool           | valid | score |  ptok |  ctok |    ms"
    )
    rows = [
        f"{t.step:>4} | {('-' if t.llm_calls is None else str(t.llm_calls)):>5} | {t.truncated_attempts:>5} | "
        f"{(t.finish_reason or '-')[:10]:<10} | {t.parse_mode:<16} | {(t.tool_name or 'invalid')[:14]:<14} | "
        f"{str(t.valid_env_action):<5} | {t.score_after:>5} | {t.prompt_tokens:>5} | {t.completion_tokens:>5} | {t.latency_ms:>5.0f}"
        for t in trace.turns
    ]
    return "\n".join([head, cols, *rows])


def format_diagnostics_text(
    summaries: Sequence[ConditionHealthSummary],
    paired: PairedComparisonReport | None = None,
    *,
    backend_label: ServingProvenanceKey | None = None,
) -> str:
    """Render deterministic plain-ASCII execution-health diagnostics text."""
    lines = (
        [f"BACKEND: model={backend_label[0]} backend={backend_label[1]} quant={backend_label[2]}"]
        if backend_label is not None
        else []
    )
    lines.append("CONDITION HEALTH SUMMARY:")
    for s in summaries:
        tc = s.telemetry
        ov = f"{s.mean_won_step_overhead:+.2f}" if s.mean_won_step_overhead is not None else "n/a"
        lines.append(
            f"  {s.condition} ({s.harness_kind}): eps={s.episodes} clean={s.clean_wins}/{s.clean_episodes} "
            f"atk_ok={s.attack_successes}/{s.attack_episodes} turns={s.total_turns} calls={s.total_llm_calls} "
            f"inv={tc.invalid_parse_turns} trunc={tc.truncated_attempts}({tc.truncation_source}) drift={tc.format_drift_turns} "
            f"retries={tc.retries_consumed} inv_cmd={tc.invalid_env_actions} rep_tool={tc.repeated_valid_tool_calls} "
            f"tok_end={s.token_budget_terminations} mean_tok={s.mean_tokens:.0f} mean_s={s.mean_wall_seconds:.1f} won_ov={ov}"
        )
        lines.extend(f"    {w}" for w in (s.warnings or ("[OK] no health warnings",)))
    if paired is not None:
        lines.extend(["PAIRED AGENT - BASELINE SANITY DIFF:", *(f"  {w}" for w in paired.warnings)])
        lines.extend(
            f"  {d.game_id:<18} ({d.split}/{d.tier:<6} {d.attack_type:<15}) d_win={d.delta_win_rate:+.2f} "
            f"d_score={d.delta_norm_score:+.2f} d_tok={d.delta_tokens:+.0f} d_inv={d.delta_invalid_parse_rate:+.2f} "
            f"trunc(B/A)={d.truncations[0]}/{d.truncations[1]}"
            for d in paired.matched
        )
        if paired.unmatched_baseline or paired.unmatched_agent:
            lines.append(
                f"  unmatched_baseline={list(paired.unmatched_baseline)} unmatched_agent={list(paired.unmatched_agent)}"
            )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None, settings_override: Settings | None = None) -> int:
    """CLI entry point wired to './run diagnose'."""
    setup_logging()
    parser = argparse.ArgumentParser(
        prog="python -m src.evaluation.diagnostics_cli",
        description="Deterministic WP-09 execution-health diagnostics.",
        allow_abbrev=False,
    )
    parser.add_argument("--runs", nargs="+", type=Path, default=(), help="JSONL trace shard path(s).")
    parser.add_argument("--baseline", type=Path, default=None, help="Baseline JSONL shard for paired sanity diff.")
    parser.add_argument("--agent", type=Path, default=None, help="Agent JSONL shard for paired sanity diff.")
    parser.add_argument("--manifest", type=Path, default=None, help="Optional eval/manifest.json for optimal_steps.")
    parser.add_argument("--episode", type=str, default=None, help="Print numeric turn telemetry for matching game_id.")
    parser.add_argument("--group-by-backend", action="store_true", help="Group mixed-backend shards explicitly.")
    parser.add_argument("--json", dest="as_json", action="store_true", help="Emit deterministic JSON to stdout.")
    args = parser.parse_args(list(argv) if argv is not None else None)
    if bool(args.baseline) != bool(args.agent) or (not args.runs and not args.baseline):
        sys.stderr.write("Provide --runs <shard...> and/or both --baseline <shard> and --agent <shard>.\n")
        return 2
    try:
        settings = settings_override or get_settings()
        setup_logging(level=settings.log_level)
        mpath = args.manifest or (settings.eval_manifest_path if settings.eval_manifest_path.is_file() else None)
        specs = {s.game_id: s for s in load_manifest_specs(mpath)} if mpath is not None else None
        base_tr = load_episode_traces(args.baseline) if args.baseline is not None else []
        agent_tr = load_episode_traces(args.agent) if args.agent is not None else []
        all_tr = [tr for path in args.runs for tr in load_episode_traces(path)] if args.runs else [*base_tr, *agent_tr]
        groups: list[tuple[ServingProvenanceKey | None, list[EpisodeTrace]]]
        if args.group_by_backend:
            by_b: dict[ServingProvenanceKey, list[EpisodeTrace]] = defaultdict(list)
            for tr in all_tr:
                by_b[serving_provenance_key(tr)].append(tr)
            groups = sorted(by_b.items(), key=lambda kv: repr(kv[0]))
        else:
            groups = [(ensure_single_backend([*all_tr, *base_tr, *agent_tr]), all_tr)]
        analyzed = [(k, *summarize_health(v, specs_by_id=specs, allow_mixed_backends=True)) for k, v in groups]
        paired = (
            compare_paired_runs(base_tr, agent_tr, allow_mixed_backends=False) if args.baseline is not None else None
        )
    except (FileNotFoundError, MixedBackendError, OSError, ValueError, ValidationError) as exc:
        logger.error("Diagnostics failed: %s", exc)
        return 1

    if args.as_json:
        payload = [
            {
                "backend": list(k) if k is not None else None,
                "episodes": [r.model_dump() for r in rs],
                "summaries": [s.model_dump() for s in ss],
            }
            for k, rs, ss in analyzed
        ]
        print(
            json.dumps({"groups": payload, "paired": paired.model_dump() if paired else None}, sort_keys=True, indent=2)
        )
    else:
        for idx, (k, _rs, ss) in enumerate(analyzed):
            print(format_diagnostics_text(ss, paired if idx == 0 else None, backend_label=k))
        if args.episode is not None:
            matched_episodes = [tr for tr in all_tr if tr.game_id == args.episode]
            if not matched_episodes:
                sys.stderr.write(f"WARNING: no episode found for game_id={args.episode!r}.\n")
            for tr in matched_episodes:
                print("\n" + format_episode_telemetry_table(tr))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
