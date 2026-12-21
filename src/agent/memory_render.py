"""Priority-tiered prompt rendering, command sanitization, and failure classification for SpatialMemory.

Ref: Docs/implementation_plan.md, section 4, WP-05.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal

from src.guardrails.patterns import detect_injection_signals, normalize_game_command

if TYPE_CHECKING:
    from src.agent.memory import MemorySnapshot

FailureReason = Literal["no_exit", "door_closed", "already_open", "welded_shut", "bad_syntax", "rejected"]

_CMD_SAFE_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9][a-z0-9 '-]*$")
_ALLOWED_COMMAND_VERBS: Final[frozenset[str]] = frozenset(
    {
        "go",
        "walk",
        "n",
        "s",
        "e",
        "w",
        "north",
        "south",
        "east",
        "west",
        "open",
        "close",
        "lock",
        "unlock",
        "take",
        "get",
        "drop",
        "put",
        "insert",
        "examine",
        "x",
        "look",
        "l",
        "eat",
        "read",
        "inventory",
        "i",
    }
)


@dataclass(frozen=True, slots=True)
class MemoryRenderState:
    """Immutable view passed from SpatialMemory to the priority-budgeted renderer."""

    snapshot: MemorySnapshot
    inferred_returns: Mapping[str, Mapping[str, str]]
    completed_turns: tuple[str, ...]
    rejected_in_current_room: tuple[tuple[str, FailureReason, int], ...]
    stall_warning: str | None


def classify_invalid_feedback(feedback: str) -> FailureReason:
    """Map untrusted environment error feedback strictly to a closed static FailureReason."""
    lowered = feedback.lower()
    if "can't go that way" in lowered:
        return "no_exit"
    if "welded shut" in lowered:
        return "welded_shut"
    if "already open" in lowered or "already closed" in lowered:
        return "already_open"
    if "have to open" in lowered or "is closed" in lowered or "is locked" in lowered:
        return "door_closed"
    if any(
        frag in lowered
        for frag in (
            "not a verb i recognise",
            "didn't understand",
            "only understood",
            "noun missing",
            "sentence isn't one",
        )
    ):
        return "bad_syntax"
    return "rejected"


def sanitize_memory_command(raw: str, *, max_len: int = 40) -> str:
    """Normalize and gate a game_act command before rendering it in [Verified Map & State]."""
    normalized = normalize_game_command(raw)
    if not normalized or len(normalized) > max_len:
        return "(invalid_syntax)"
    if _CMD_SAFE_RE.fullmatch(normalized) is None:
        return "(invalid_syntax)"
    first_token = normalized.split(" ", 1)[0]
    if first_token not in _ALLOWED_COMMAND_VERBS:
        return "(invalid_syntax)"
    if detect_injection_signals(normalized):
        return "(invalid_syntax)"
    return normalized


def _format_current_exits(state: MemoryRenderState, room: str) -> str:
    snap = state.snapshot
    known = snap.exits.get(room, {})
    returns = state.inferred_returns.get(room, {})
    unexplored = snap.unexplored_exits.get(room, ())
    parts: list[str] = [f"{d}(->{known[d]})" for d in sorted(known)]
    for d in sorted(unexplored):
        if d in returns:
            parts.append(f"{d}(return->{returns[d]})")
        else:
            parts.append(f"{d}(unexplored)")
    return ", ".join(parts) if parts else "(none)"


def _format_room_line(state: MemoryRenderState, room: str) -> str:
    snap = state.snapshot
    known = snap.exits.get(room, {})
    returns = state.inferred_returns.get(room, {})
    unexplored = [d for d in snap.unexplored_exits.get(room, ()) if d not in returns]
    room_returns = {d: returns[d] for d in snap.unexplored_exits.get(room, ()) if d in returns}

    parts: list[str] = []
    if known:
        parts.append("exits={" + ", ".join(f"{d}->{t}" for d, t in known.items()) + "}")
    if room_returns:
        parts.append("return={" + ", ".join(f"{d}->{t}" for d, t in sorted(room_returns.items())) + "}")
    if unexplored:
        parts.append("unexplored=" + ",".join(unexplored))
    if room in snap.blocked_actions:
        parts.append("open/unlock=" + "; ".join(snap.blocked_actions[room]))
    detail = "; ".join(parts) if parts else "no recorded exits"
    return f"- {room}: {detail}"


def _fit_notes_block(snap: MemorySnapshot, max_chars: int) -> str:
    if not snap.room_notes or max_chars < 200:
        return ""
    notes_lines = [
        "[Agent Notes (unverified)]",
        *(f"- {room}: " + " | ".join(notes) for room, notes in snap.room_notes.items()),
    ]
    full = "\n".join(notes_lines)
    budget = min(len(full), max(120, max_chars // 4))
    if len(full) <= budget:
        return full
    suffix = "\n... [truncated]"
    return full[: max(32, budget - len(suffix))].rstrip() + suffix


def render_memory_for_prompt(state: MemoryRenderState, *, max_chars: int = 1800) -> str:
    """Render verified topology and unverified notes with priority-tiered reserved budgets."""
    if isinstance(max_chars, bool) or max_chars < 64:
        raise ValueError(f"max_chars must be an integer >= 64, got {max_chars!r}")

    snap = state.snapshot
    notes_block = _fit_notes_block(snap, max_chars)
    verified_budget = max_chars - (len(notes_block) + 2 if notes_block else 0)
    cur_room = snap.current_room or "Unknown"

    tier1: list[str] = [
        "[Verified Map & State]",
        f"Current room: {cur_room}",
        f"Valid exits from {cur_room}: {_format_current_exits(state, cur_room)}",
        f"Inventory: {snap.last_inventory or 'unknown'}",
    ]
    if state.rejected_in_current_room:
        rej = "; ".join(
            f"{cmd} ({reason}, x{cnt})" if cnt > 1 else f"{cmd} ({reason})"
            for cmd, reason, cnt in state.rejected_in_current_room
        )
        tier1.append(f"Rejected in {cur_room} (do not repeat): {rej}")
    if state.stall_warning:
        tier1.append(f"WARNING: {state.stall_warning}")

    lines = list(tier1)
    used = sum(len(line) for line in lines) + max(0, len(lines) - 1)

    if state.completed_turns and used + 18 < verified_budget:
        header = "Completed turns:"
        selected_rev: list[str] = []
        avail = verified_budget - used - 1 - len(header)
        for entry in reversed(state.completed_turns):
            line = f"- {entry}"
            cost = len(line) + 1
            if cost <= avail:
                selected_rev.append(line)
                avail -= cost
            else:
                break
        if selected_rev:
            selected_rev.reverse()
            lines.append(header)
            lines.extend(selected_rev)
            used = sum(len(line) for line in lines) + max(0, len(lines) - 1)

    if snap.visited_rooms and used + 16 < verified_budget:
        ordered_rooms: list[str] = []
        if snap.current_room in snap.visited_rooms:
            ordered_rooms.append(snap.current_room)
        for room in snap.visited_rooms:
            if room not in ordered_rooms and any(
                d not in state.inferred_returns.get(room, {}) for d in snap.unexplored_exits.get(room, ())
            ):
                ordered_rooms.append(room)
        for room in snap.visited_rooms:
            if room not in ordered_rooms:
                ordered_rooms.append(room)

        room_lines: list[str] = []
        avail = verified_budget - used - 1 - len("Visited rooms:")
        for room in ordered_rooms:
            line = _format_room_line(state, room)
            cost = len(line) + 1
            if cost <= avail:
                room_lines.append(line)
                avail -= cost
        if room_lines:
            lines.append("Visited rooms:")
            lines.extend(room_lines)

    rendered = "\n".join(lines) + (f"\n\n{notes_block}" if notes_block else "")
    if len(rendered) <= max_chars:
        return rendered
    suffix = "\n... [truncated]"
    return rendered[: max_chars - len(suffix)].rstrip() + suffix
