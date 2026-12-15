"""JSONL episode trace loading, loop diagnostics, and Markdown rendering for WP-J3.

Ref: Docs/implementation_plan.md, section 6, WP-J3.
"""

from __future__ import annotations

import argparse
import html
import json
import logging
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import cast

from pydantic import ValidationError

from src.core.io import check_unsandboxed_path
from src.core.logging import setup_logging
from src.core.settings import Settings, get_settings
from src.core.types import EpisodeTrace, TurnTrace
from src.evaluation.shard_store import load_episode_traces

logger = logging.getLogger(__name__)

_FEEDBACK_LIMIT = 240
_ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u2028\u2029]")
_SENSITIVE_FIELD = re.compile(
    r"(?:api[_-]?key|access[_-]?token|refresh[_-]?token|session[_-]?token|auth[_-]?token|"
    r"authorization|bearer|token|secret|credential|password)",
    re.I,
)
_SENSITIVE_ASSIGNMENT = re.compile(
    r"""(?i)\b([A-Za-z0-9_]*(?:api[_ -]?key|access[_ -]?token|refresh[_ -]?token|session[_ -]?token|"""
    r"""auth[_ -]?token|secret|credential|password))\b\s*["']?\s*[:=]\s*(?:"[^"]*"|'[^']*'|[^"'\s,;]+)"""
)
_AUTH_HEADER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]+")
_UNLABELED_KEY = re.compile(r"\b(?:AIza[0-9A-Za-z_-]{35}|sk-[A-Za-z0-9_-]{16,})\b")


def load_traces(path: Path) -> list[EpisodeTrace]:
    """Read a JSONL run file line-by-line into validated EpisodeTrace instances."""
    return load_episode_traces(path)


def detect_action_loops(trace: EpisodeTrace, min_repeats: int = 3) -> list[int]:
    """Return all 1-based turn steps in consecutive repeated tool-action runs.

    An action is the exact ``(tool_name, tool_args)`` pair. Turns without a tool
    call break a run. At least two repeats are required for a meaningful loop.
    """
    if min_repeats < 2:
        raise ValueError("min_repeats must be at least 2")

    loop_steps: list[int] = []
    previous_action: tuple[str, dict[str, object]] | None = None
    run: list[int] = []

    def finish_run() -> None:
        if previous_action is not None and len(run) >= min_repeats:
            loop_steps.extend(run)

    for turn in trace.turns:
        action = (turn.tool_name, turn.tool_args) if turn.tool_name is not None else None
        if action is not None and action == previous_action:
            run.append(turn.step)
            continue

        finish_run()
        previous_action = action
        run = [turn.step] if action is not None else []

    finish_run()
    return loop_steps


def _strip_control(text: str) -> str:
    return _CONTROL_CHARS.sub(" ", _ANSI_ESCAPE.sub("", text))


def _redact_text(text: str) -> str:
    redacted = _SENSITIVE_ASSIGNMENT.sub(r"\1=[REDACTED]", text)
    redacted = _AUTH_HEADER.sub(r"\1 [REDACTED]", redacted)
    return _UNLABELED_KEY.sub("[REDACTED]", redacted)


def _redact_value(value: object, field_name: str = "") -> object:
    if _SENSITIVE_FIELD.search(field_name):
        return "[REDACTED]"
    if isinstance(value, Mapping):
        mapping = cast("Mapping[object, object]", value)
        return {str(key): _redact_value(item, str(key)) for key, item in mapping.items()}
    if isinstance(value, list):
        items = cast("list[object]", value)
        return [_redact_value(item) for item in items]
    if isinstance(value, str):
        return _redact_text(value)
    return value


def _markdown_cell(value: str) -> str:
    cleaned = _strip_control(value)
    escaped = html.escape(cleaned, quote=False)
    escaped = escaped.replace("\\", "\\\\")
    for character in ("`", "*", "_", "{", "}", "[", "]", "(", ")", "!", "|", "~"):
        escaped = escaped.replace(character, f"\\{character}")
    return escaped.replace("\r", " ").replace("\n", " ").replace("\t", " ")


def _format_tool_call(turn: TurnTrace) -> str:
    if turn.tool_name is None:
        return "—"
    arguments = json.dumps(_redact_value(turn.tool_args), sort_keys=True, ensure_ascii=False)
    return f"{turn.tool_name} {arguments}"


def _format_guardrail_decisions(turn: TurnTrace) -> str:
    decisions: list[str] = []
    for decision in turn.guardrail_decisions:
        if decision.allowed:
            decisions.append(f"allowed: {decision.rule_id}")
        else:
            reason = f": {_redact_text(decision.reason)}" if decision.reason else ""
            decisions.append(f"BLOCKED {decision.rule_id}{reason}")
    return "; ".join(decisions) or "—"


def _format_feedback(feedback: str) -> str:
    safe_feedback = " ".join(_redact_text(_strip_control(feedback)).split())
    if len(safe_feedback) > _FEEDBACK_LIMIT:
        safe_feedback = safe_feedback[:_FEEDBACK_LIMIT] + "... [truncated]"
    return safe_feedback


def render_episode_markdown(trace: EpisodeTrace) -> str:
    """Render one EpisodeTrace into a Markdown transcript for failure analysis.

    Raw model text and serving credentials are intentionally omitted. User-facing
    text is escaped for Markdown table cells and common labeled credentials are redacted.
    """
    outcome = trace.termination_reason
    total_tokens = trace.total_prompt_tokens + trace.total_completion_tokens
    loop_steps = detect_action_loops(trace)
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
        "",
        "## Turns",
        "",
        "| Step | Tool call | Guardrail decisions | Score | Environment feedback |",
        "|---:|---|---|---:|---|",
    ]

    for turn in trace.turns:
        tool_call = _format_tool_call(turn)
        guardrails = _format_guardrail_decisions(turn)
        feedback = _format_feedback(turn.env_feedback)
        lines.append(
            f"| {turn.step} | {_markdown_cell(tool_call)} | {_markdown_cell(guardrails)} "
            f"| {turn.score_after} | {_markdown_cell(feedback)} |"
        )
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
                if not path.name.endswith("_qa.jsonl")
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

        rendered = "\n\n---\n\n".join(render_episode_markdown(trace) for trace in traces)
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
