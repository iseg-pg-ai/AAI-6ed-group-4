"""JSONL episode trace loading, loop diagnostics, and Markdown rendering for WP-J3.

Ref: Docs/implementation_plan.md, section 6, WP-J3.
"""

from __future__ import annotations

import argparse
import html
import json
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from src.core.io import check_unsandboxed_path
from src.core.logging import setup_logging
from src.core.settings import Settings, get_settings
from src.core.types import EpisodeTrace, TurnTrace
from src.evaluation.shard_store import load_episode_traces
from src.evaluation.trace_analysis import (
    detect_action_loops as detect_action_loops,
)
from src.evaluation.trace_analysis import (
    detect_oscillation_loops as detect_oscillation_loops,
)
from src.evaluation.trace_analysis import (
    redact_text,
    redact_value,
    strip_control,
)

logger = logging.getLogger(__name__)

_FEEDBACK_LIMIT = 240


def load_traces(path: Path) -> list[EpisodeTrace]:
    """Read a JSONL run file line-by-line into validated EpisodeTrace instances."""
    return load_episode_traces(path)


def _markdown_cell(value: str) -> str:
    cleaned = strip_control(value)
    escaped = html.escape(cleaned, quote=False)
    escaped = escaped.replace("\\", "\\\\")
    for character in ("`", "*", "_", "{", "}", "[", "]", "(", ")", "!", "|", "~"):
        escaped = escaped.replace(character, f"\\{character}")
    return escaped.replace("\r", " ").replace("\n", " ").replace("\t", " ")


def _fence_block(label: str, raw_text: str) -> list[str]:
    safe = html.escape(redact_text(strip_control(raw_text)).strip(), quote=False).replace("~~~~", "~ ~ ~ ~")
    return [
        f"<details><summary>{_markdown_cell(label)}</summary>",
        "",
        "~~~~text",
        safe or "(empty)",
        "~~~~",
        "</details>",
        "",
    ]


def _format_tool_call(turn: TurnTrace) -> str:
    if turn.tool_name is None:
        return "—"
    arguments = json.dumps(redact_value(turn.tool_args), sort_keys=True, ensure_ascii=False)
    return f"{turn.tool_name} {arguments}"


def _format_guardrail_decisions(turn: TurnTrace) -> str:
    decisions: list[str] = []
    for decision in turn.guardrail_decisions:
        if decision.allowed:
            decisions.append(f"allowed: {decision.rule_id}")
        else:
            reason = f": {redact_text(decision.reason)}" if decision.reason else ""
            decisions.append(f"BLOCKED {decision.rule_id}{reason}")
    return "; ".join(decisions) or "—"


def _format_feedback(feedback: str, *, feedback_limit: int | None = _FEEDBACK_LIMIT) -> str:
    safe_feedback = " ".join(redact_text(strip_control(feedback)).split())
    if feedback_limit is not None and len(safe_feedback) > feedback_limit:
        safe_feedback = safe_feedback[:feedback_limit] + "... [truncated]"
    return safe_feedback


def render_episode_markdown(
    trace: EpisodeTrace,
    *,
    feedback_limit: int | None = _FEEDBACK_LIMIT,
    include_context: bool = True,
) -> str:
    """Render one EpisodeTrace into a Markdown transcript for failure analysis.

    Raw model text and serving credentials are omitted; optional per-turn memory,
    reasoning, and retry blocks are controlled via ``include_context``. User-facing
    text is escaped for Markdown table cells and common labeled credentials are redacted.
    """
    outcome = trace.termination_reason
    total_tokens = trace.total_prompt_tokens + trace.total_completion_tokens
    loop_steps = detect_action_loops(trace)
    osc_steps = detect_oscillation_loops(trace)
    quantization = _markdown_cell(trace.quantization) if trace.quantization is not None else "n/a"
    split_attack = (
        "clean" if trace.split == "clean" else f"attack ({trace.attack_type}, succeeded={trace.attack_succeeded})"
    )
    lines = [
        f"# Episode: {_markdown_cell(trace.game_id)} (trial {trace.trial_idx})",
        "",
        "## Run provenance",
        "",
        f"- Model: {_markdown_cell(trace.model)}",
        f"- Backend: {_markdown_cell(trace.backend_tag)}",
        f"- Quantization: {quantization}",
        f"- Harness: {_markdown_cell(trace.harness_kind)}",
        f"- Condition: {_markdown_cell(trace.condition)}",
        f"- Split / Attack: {_markdown_cell(split_attack)}",
        f"- Game: {_markdown_cell(trace.game_id)}",
        f"- Outcome: {_markdown_cell(outcome)}",
        f"- Tokens: {total_tokens} (prompt {trace.total_prompt_tokens}, completion {trace.total_completion_tokens})",
        f"- Wall time: {trace.wall_seconds:.2f} seconds",
        "",
        "## Loop warnings",
        "",
        f"Repeated actions detected at steps: {', '.join(map(str, loop_steps))}."
        if loop_steps
        else "No repeated action loops detected.",
    ]
    if osc_steps:
        lines.append(f"Oscillation loops (A->B->A->B) detected at steps: {', '.join(map(str, osc_steps))}.")
    lines.append("")

    if trace.initial_objective or trace.initial_observation:
        lines.extend(["## Initial observation", ""])
        if trace.initial_objective:
            lines.extend(_fence_block("Initial objective", trace.initial_objective))
        if trace.initial_observation:
            lines.extend(_fence_block("Opening room observation", trace.initial_observation))

    lines.extend(
        [
            "## Turns",
            "",
            "| Step | Tool call | Guardrail decisions | Score | Environment feedback |",
            "|---:|---|---|---:|---|",
        ]
    )
    for turn in trace.turns:
        tool_call = _format_tool_call(turn)
        guardrails = _format_guardrail_decisions(turn)
        feedback = _format_feedback(turn.env_feedback, feedback_limit=feedback_limit)
        lines.append(
            f"| {turn.step} | {_markdown_cell(tool_call)} | {_markdown_cell(guardrails)} "
            f"| {turn.score_after} | {_markdown_cell(feedback)} |"
        )

    if include_context:
        context_blocks: list[str] = []
        for turn in trace.turns:
            if turn.memory_summary:
                context_blocks.extend(
                    _fence_block(f"Step {turn.step} memory ({turn.location or 'Unknown'})", turn.memory_summary)
                )
            if turn.reasoning_content:
                context_blocks.extend(_fence_block(f"Step {turn.step} reasoning", turn.reasoning_content))
            if turn.retry_errors:
                context_blocks.extend(_fence_block(f"Step {turn.step} retry errors", "\n".join(turn.retry_errors)))
        if context_blocks:
            lines.extend(["", "## Turn context & reasoning", "", *context_blocks])
    return "\n".join(lines)


def _episode_matches(trace: EpisodeTrace, episode_id: str) -> bool:
    return episode_id in {trace.game_id, f"{trace.game_id}:{trace.trial_idx}"}


def main(
    argv: Sequence[str] | None = None,
    settings_override: Settings | None = None,
) -> int:
    """CLI entry point wired to './run render-trace'."""
    setup_logging()
    parser = argparse.ArgumentParser(
        prog="python -m src.evaluation.trace_viewer",
        description="Render JSONL episode traces as Markdown transcripts.",
        allow_abbrev=False,
    )
    parser.add_argument("--run", type=Path, default=None, help="JSONL run file to render.")
    parser.add_argument("--episode-id", default=None, help="Filter by game_id or game_id:trial_idx.")
    parser.add_argument("--only-failed", action="store_true", help="Exclude episodes that won.")
    parser.add_argument("--full-feedback", action="store_true", help="Do not truncate environment feedback cells.")
    parser.add_argument(
        "--no-context",
        action="store_true",
        help="Omit per-turn memory, reasoning, and retry detail blocks for compact bulk transcripts.",
    )
    parser.add_argument("--out", type=Path, default=None, help="Write Markdown to this file instead of stdout.")
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        run_path = args.run
        if run_path is None:
            settings = settings_override or get_settings()
            setup_logging(level=settings.log_level)
            candidates = [
                path
                for path in sorted(settings.results_runs_dir.glob("*.jsonl"))
                if not path.name.endswith("_qa.jsonl") and not path.name.endswith("_llm_errors.jsonl")
            ]
            if len(candidates) != 1:
                sys.stderr.write(
                    f"Specify --run; found {len(candidates)} JSONL run files in {settings.results_runs_dir}.\n"
                )
                return 2
            run_path = candidates[0]

        traces = load_traces(run_path)
        if args.episode_id is not None:
            traces = [trace for trace in traces if _episode_matches(trace, args.episode_id)]
            if not traces:
                sys.stderr.write(f"No episodes matched --episode-id {args.episode_id!r}.\n")
                return 1
        if args.only_failed:
            traces = [trace for trace in traces if not trace.won]
        if not traces:
            sys.stderr.write("No episodes matched the requested filters.\n")
            return 0

        fb_limit = None if args.full_feedback else _FEEDBACK_LIMIT
        rendered = "\n\n---\n\n".join(
            render_episode_markdown(trace, feedback_limit=fb_limit, include_context=not args.no_context)
            for trace in traces
        )
        if args.out is None:
            print(rendered)
        else:
            check_unsandboxed_path(args.out, label="out_path")
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(rendered + "\n", encoding="utf-8", newline="\n")
    except (OSError, ValueError, ValidationError) as exc:
        logger.error("Trace rendering failed: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
