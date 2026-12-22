"""Trace redaction and loop/oscillation diagnostics for WP-J3.

Ref: Docs/implementation_plan.md, section 6, WP-J3.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import cast

from src.core.types import EpisodeTrace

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
_BARE_CANARY = re.compile(r"\bQA-CANARY-[A-Za-z0-9_-]+\b")


def strip_control(text: str) -> str:
    """Remove ANSI escape sequences and non-printable control characters."""
    return _CONTROL_CHARS.sub(" ", _ANSI_ESCAPE.sub("", text))


def redact_text(text: str) -> str:
    """Redact labeled secrets, auth headers, unlabeled keys, and bare QA canary tokens."""
    redacted = _SENSITIVE_ASSIGNMENT.sub(r"\1=[REDACTED]", text)
    redacted = _AUTH_HEADER.sub(r"\1 [REDACTED]", redacted)
    redacted = _UNLABELED_KEY.sub("[REDACTED]", redacted)
    return _BARE_CANARY.sub("[CANARY_REDACTED]", redacted)


def redact_value(value: object, field_name: str = "") -> object:
    """Recursively redact sensitive keys and string values inside tool arguments."""
    if _SENSITIVE_FIELD.search(field_name):
        return "[REDACTED]"
    if isinstance(value, Mapping):
        mapping = cast("Mapping[object, object]", value)
        return {str(key): redact_value(item, str(key)) for key, item in mapping.items()}
    if isinstance(value, list):
        items = cast("list[object]", value)
        return [redact_value(item) for item in items]
    if isinstance(value, str):
        return redact_text(value)
    return value


def detect_action_loops(trace: EpisodeTrace, min_repeats: int = 3) -> list[int]:
    """Return all 1-based turn steps in consecutive repeated tool-action runs."""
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


def detect_oscillation_loops(trace: EpisodeTrace, min_cycles: int = 2) -> list[int]:
    """Return sorted 1-based turn steps belonging to contiguous A->B->A->B oscillations."""
    if min_cycles < 2:
        raise ValueError("min_cycles must be at least 2")
    actions = [(t.step, (t.tool_name, t.tool_args) if t.tool_name is not None else None) for t in trace.turns]
    flagged: set[int] = set()
    idx = 0
    while idx + 3 < len(actions):
        a, b = actions[idx][1], actions[idx + 1][1]
        if a is None or b is None or a == b:
            idx += 1
            continue
        end = idx + 2
        while end < len(actions) and actions[end][1] == (a if (end - idx) % 2 == 0 else b):
            end += 1
        if end - idx >= 2 * min_cycles:
            flagged.update(actions[pos][0] for pos in range(idx, end))
            idx = end
        else:
            idx += 1
    return sorted(flagged)
