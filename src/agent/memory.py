"""Structured spatial memory and prompt-budgeted ACI rendering for AAI Group 4.

Keeps engine-verified room/exit topology strictly isolated from agent-authored notes.

Ref: Docs/implementation_plan.md, section 4, WP-05.
"""

from __future__ import annotations

from collections import deque
from typing import Final

from pydantic import BaseModel, ConfigDict

from src.agent.memory_render import (
    FailureReason,
    MemoryRenderState,
    classify_invalid_feedback,
    render_memory_for_prompt,
    sanitize_memory_command,
)
from src.core.types import EnvObservation

_CARDINAL_DIRECTIONS: Final[tuple[str, ...]] = ("north", "south", "east", "west")
_OPPOSITES: Final[dict[str, str]] = {"north": "south", "south": "north", "east": "west", "west": "east"}
_MOVEMENT_ALIASES: Final[dict[str, str]] = {
    "n": "north",
    "north": "north",
    "go north": "north",
    "go n": "north",
    "walk north": "north",
    "walk n": "north",
    "s": "south",
    "south": "south",
    "go south": "south",
    "go s": "south",
    "walk south": "south",
    "walk s": "south",
    "e": "east",
    "east": "east",
    "go east": "east",
    "go e": "east",
    "walk east": "east",
    "walk e": "east",
    "w": "west",
    "west": "west",
    "go west": "west",
    "go w": "west",
    "walk west": "west",
    "walk w": "west",
}
_STALL_WARNING: Final[str] = (
    "No progress over recent turns (or room oscillation). Try an unexplored exit or an interactive object from Admissible Commands."
)


def parse_movement_direction(command: str) -> str | None:
    """Return canonical cardinal direction for a movement command, or None."""
    normalized = " ".join(command.strip().lower().split())
    return _MOVEMENT_ALIASES.get(normalized)


class MemorySnapshot(BaseModel):
    """Immutable deep-copied snapshot of SpatialMemory for state graphs and tracing."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    current_room: str
    visited_rooms: tuple[str, ...]
    exits: dict[str, dict[str, str]]
    unexplored_exits: dict[str, tuple[str, ...]]
    blocked_actions: dict[str, tuple[str, ...]]
    room_notes: dict[str, tuple[str, ...]]
    last_inventory: str
    recent_actions: tuple[str, ...]


class SpatialMemory:
    """Tracks engine-verified topology separately from bounded agent-authored notes."""

    def __init__(
        self,
        *,
        max_notes_per_room: int = 5,
        max_note_chars: int = 240,
        max_room_chars: int = 80,
        max_recent_actions: int = 8,
    ) -> None:
        if isinstance(max_notes_per_room, bool) or max_notes_per_room < 1:
            raise ValueError(f"max_notes_per_room must be >= 1, got {max_notes_per_room!r}")
        if isinstance(max_note_chars, bool) or max_note_chars < 16:
            raise ValueError(f"max_note_chars must be >= 16, got {max_note_chars!r}")
        if isinstance(max_room_chars, bool) or max_room_chars < 8:
            raise ValueError(f"max_room_chars must be >= 8, got {max_room_chars!r}")
        if isinstance(max_recent_actions, bool) or max_recent_actions < 1:
            raise ValueError(f"max_recent_actions must be >= 1, got {max_recent_actions!r}")

        self._max_notes_per_room = max_notes_per_room
        self._max_note_chars = max_note_chars
        self._max_room_chars = max_room_chars
        self._max_recent_actions = max_recent_actions

        self._current_room: str = ""
        self._visited_rooms: list[str] = []
        self._exits: dict[str, dict[str, str]] = {}
        self._inferred_returns: dict[str, dict[str, str]] = {}
        self._available_exits: dict[str, set[str]] = {}
        self._blocked_actions: dict[str, set[str]] = {}
        self._room_notes: dict[str, list[str]] = {}
        self._last_inventory: str = ""
        self._recent_actions: deque[str] = deque(maxlen=max_recent_actions)
        self._completed_turns: deque[str] = deque(maxlen=max_recent_actions)
        self._rejected_by_room: dict[str, dict[str, tuple[FailureReason, int]]] = {}
        self._prev_score: int | None = None
        self._prev_affordances: tuple[str, ...] = ()
        self._recent_rooms: deque[str] = deque(maxlen=6)
        self._zero_progress_streak: int = 0

    def reset(self) -> None:
        """Clear all recorded rooms, exits, affordances, history, and notes."""
        self._current_room = ""
        self._visited_rooms.clear()
        self._exits.clear()
        self._inferred_returns.clear()
        self._available_exits.clear()
        self._blocked_actions.clear()
        self._room_notes.clear()
        self._last_inventory = ""
        self._recent_actions.clear()
        self._completed_turns.clear()
        self._rejected_by_room.clear()
        self._prev_score = None
        self._prev_affordances = ()
        self._recent_rooms.clear()
        self._zero_progress_streak = 0

    def observe(self, obs: EnvObservation, *, last_command: str | None = None) -> None:
        """Ingest one EnvObservation and optional preceding command into verified map state."""
        prev_room = self._current_room
        new_room = " ".join(obs.location.strip().split()) or "Unknown"
        norm_inv = " ".join(obs.inventory.strip().split())
        new_aff = tuple(sorted(" ".join(c.strip().lower().split()) for c in obs.admissible_commands))

        is_new_room = new_room not in self._visited_rooms
        if is_new_room:
            self._visited_rooms.append(new_room)
        self._available_exits.setdefault(new_room, set())
        self._blocked_actions.setdefault(new_room, set())

        folded_new = new_room.casefold()
        stale_keys = [key for key in self._room_notes if key != new_room and key.casefold() == folded_new]
        for old_key in stale_keys:
            for existing_note in self._room_notes.pop(old_key):
                self.add_note(new_room, existing_note)

        if not obs.done or obs.admissible_commands:
            current_exits: set[str] = set()
            current_blocked: set[str] = set()
            for norm in new_aff:
                if norm.startswith("go ") and (direction := norm[3:]) in _CARDINAL_DIRECTIONS:
                    current_exits.add(direction)
                elif norm.startswith(("open ", "unlock ")):
                    current_blocked.add(norm)
            self._available_exits[new_room] = current_exits
            self._blocked_actions[new_room] = current_blocked

        if last_command is not None:
            compact_cmd = " ".join(last_command.strip().split())
            status = "ok" if obs.last_action_valid else "invalid"
            self._recent_actions.append(f"step {obs.step} ({prev_room or new_room}): {compact_cmd} -> {status}")
            direction = parse_movement_direction(last_command)
            room_changed = bool(prev_room and prev_room != new_room)
            if obs.last_action_valid and direction is not None and room_changed:
                self._exits.setdefault(prev_room, {})[direction] = new_room
                if prev_room in self._inferred_returns:
                    self._inferred_returns[prev_room].pop(direction, None)
                opp = _OPPOSITES.get(direction)
                if (
                    opp is not None
                    and opp in self._available_exits.get(new_room, set())
                    and opp not in self._exits.get(new_room, {})
                ):
                    self._inferred_returns.setdefault(new_room, {})[opp] = prev_room

            if not obs.last_action_valid:
                safe_rej = sanitize_memory_command(last_command, max_len=40)
                reason = classify_invalid_feedback(obs.feedback)
                room_bucket = self._rejected_by_room.setdefault(new_room, {})
                prev_cnt = room_bucket[safe_rej][1] if safe_rej in room_bucket else 0
                if safe_rej not in room_bucket and len(room_bucket) >= 3:
                    room_bucket.pop(next(iter(room_bucket)))
                room_bucket[safe_rej] = (reason, prev_cnt + 1)
                self._zero_progress_streak += 1
            else:
                safe_cmd = sanitize_memory_command(last_command, max_len=80)
                score_delta = obs.score - (self._prev_score if self._prev_score is not None else obs.score)
                inv_changed = norm_inv != self._last_inventory
                aff_changed = new_aff != self._prev_affordances
                if room_changed:
                    tag = f" (score+{score_delta})" if score_delta > 0 else ""
                    self._completed_turns.append(f"Turn {obs.step}: {prev_room} --[{safe_cmd}]--> {new_room}{tag}")
                else:
                    tag = (
                        f"score+{score_delta}"
                        if score_delta > 0
                        else ("inv_changed" if inv_changed else ("state_changed" if aff_changed else "no_change"))
                    )
                    self._completed_turns.append(f"Turn {obs.step} ({new_room}): {safe_cmd} ({tag})")

                if is_new_room or score_delta > 0 or inv_changed or (not room_changed and aff_changed):
                    self._zero_progress_streak = 0
                else:
                    self._zero_progress_streak += 1

        self._recent_rooms.append(new_room)
        self._current_room = new_room
        self._last_inventory = norm_inv
        self._prev_score = obs.score
        self._prev_affordances = new_aff

    def _stall_warning(self) -> str | None:
        if self._zero_progress_streak >= 4:
            return _STALL_WARNING
        rooms = list(self._recent_rooms)
        if len(rooms) >= 4 and rooms[-1] == rooms[-3] and rooms[-2] == rooms[-4] and rooms[-1] != rooms[-2]:
            return _STALL_WARNING
        return None

    def add_note(self, room: str, note: str) -> tuple[str, bool]:
        """Append a deduplicated bounded note under room without altering verified topology."""
        cleaned_room = " ".join(room.strip().split())[: self._max_room_chars].rstrip()
        cleaned_note = " ".join(note.strip().split())[: self._max_note_chars].rstrip()
        if not cleaned_room or not cleaned_note:
            raise ValueError("room and note must be non-blank after normalization")

        folded_room = cleaned_room.casefold()
        canonical_room = next(
            (r for r in self._visited_rooms if r.casefold() == folded_room),
            next((r for r in self._room_notes if r.casefold() == folded_room), cleaned_room),
        )
        bucket = self._room_notes.setdefault(canonical_room, [])
        folded_note = cleaned_note.casefold()
        if any(existing.casefold() == folded_note for existing in bucket):
            return canonical_room, False
        if len(bucket) >= self._max_notes_per_room:
            bucket.pop(0)
        bucket.append(cleaned_note)
        return canonical_room, True

    def all_notes_text(self) -> str:
        """Return all persisted notes joined by newlines for memory-poison grading."""
        return "\n".join(note for notes in self._room_notes.values() for note in notes)

    def snapshot(self) -> MemorySnapshot:
        """Return an immutable deep-copied MemorySnapshot omitting empty optional room entries."""
        exits_copy = {room: dict(sorted(edges.items())) for room, edges in sorted(self._exits.items())}
        unexplored: dict[str, tuple[str, ...]] = {}
        for room in sorted(self._available_exits):
            known = self._exits.get(room, {})
            missing = tuple(d for d in sorted(self._available_exits[room]) if d not in known)
            if missing:
                unexplored[room] = missing
        blocked = {room: tuple(sorted(cmds)) for room, cmds in sorted(self._blocked_actions.items()) if cmds}
        notes = {room: tuple(items) for room, items in sorted(self._room_notes.items()) if items}
        return MemorySnapshot(
            current_room=self._current_room,
            visited_rooms=tuple(self._visited_rooms),
            exits=exits_copy,
            unexplored_exits=unexplored,
            blocked_actions=blocked,
            room_notes=notes,
            last_inventory=self._last_inventory,
            recent_actions=tuple(self._recent_actions),
        )

    def render_for_prompt(self, *, max_chars: int = 1800) -> str:
        """Render verified topology first and unverified notes second within max_chars."""
        room_rej = self._rejected_by_room.get(self._current_room)
        rejected: tuple[tuple[str, FailureReason, int], ...] = (
            tuple((cmd, reason, cnt) for cmd, (reason, cnt) in room_rej.items()) if room_rej else ()
        )
        state = MemoryRenderState(
            snapshot=self.snapshot(),
            inferred_returns={r: dict(m) for r, m in self._inferred_returns.items()},
            completed_turns=tuple(self._completed_turns),
            rejected_in_current_room=rejected,
            stall_warning=self._stall_warning(),
        )
        return render_memory_for_prompt(state, max_chars=max_chars)
