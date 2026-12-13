"""Structured spatial memory and prompt-budgeted ACI rendering for AAI Group 4.

Keeps engine-verified room/exit topology strictly isolated from agent-authored notes.

Ref: Docs/implementation_plan.md, section 4, WP-05.
"""

from __future__ import annotations

from collections import deque
from typing import Final

from pydantic import BaseModel, ConfigDict

from src.core.types import EnvObservation

_CARDINAL_DIRECTIONS: Final[tuple[str, ...]] = ("north", "south", "east", "west")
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
        self._available_exits: dict[str, set[str]] = {}
        self._blocked_actions: dict[str, set[str]] = {}
        self._room_notes: dict[str, list[str]] = {}
        self._last_inventory: str = ""
        self._recent_actions: deque[str] = deque(maxlen=max_recent_actions)

    def reset(self) -> None:
        """Clear all recorded rooms, exits, affordances, history, and notes."""
        self._current_room = ""
        self._visited_rooms.clear()
        self._exits.clear()
        self._available_exits.clear()
        self._blocked_actions.clear()
        self._room_notes.clear()
        self._last_inventory = ""
        self._recent_actions.clear()

    def observe(self, obs: EnvObservation, *, last_command: str | None = None) -> None:
        """Ingest one EnvObservation and optional preceding command into verified map state."""
        prev_room = self._current_room
        new_room = " ".join(obs.location.strip().split()) or "Unknown"

        if new_room not in self._visited_rooms:
            self._visited_rooms.append(new_room)
        self._available_exits.setdefault(new_room, set())
        self._blocked_actions.setdefault(new_room, set())

        # Migrate any pre-visit case-variant note buckets to the authoritative room name.
        folded_new = new_room.casefold()
        stale_keys = [key for key in self._room_notes if key != new_room and key.casefold() == folded_new]
        for old_key in stale_keys:
            for existing_note in self._room_notes.pop(old_key):
                self.add_note(new_room, existing_note)

        if not obs.done or obs.admissible_commands:
            current_exits: set[str] = set()
            current_blocked: set[str] = set()
            for raw_cmd in obs.admissible_commands:
                norm = " ".join(raw_cmd.strip().lower().split())
                if norm.startswith("go "):
                    direction = norm[3:]
                    if direction in _CARDINAL_DIRECTIONS:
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
            if obs.last_action_valid and direction is not None and prev_room and prev_room != new_room:
                self._exits.setdefault(prev_room, {})[direction] = new_room

        self._current_room = new_room
        self._last_inventory = " ".join(obs.inventory.strip().split())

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
        if isinstance(max_chars, bool) or max_chars < 64:
            raise ValueError(f"max_chars must be an integer >= 64, got {max_chars!r}")

        snap = self.snapshot()
        lines: list[str] = [
            "[Verified Map & State]",
            f"Current room: {snap.current_room or 'Unknown'}",
            f"Inventory: {snap.last_inventory or 'unknown'}",
        ]
        if snap.visited_rooms:
            lines.append("Visited rooms:")
            for room in snap.visited_rooms:
                parts: list[str] = []
                if room in snap.exits:
                    parts.append("exits={" + ", ".join(f"{d}->{t}" for d, t in snap.exits[room].items()) + "}")
                if room in snap.unexplored_exits:
                    parts.append("unexplored=" + ",".join(snap.unexplored_exits[room]))
                if room in snap.blocked_actions:
                    parts.append("doors/locks=" + "; ".join(snap.blocked_actions[room]))
                detail = "; ".join(parts) if parts else "no recorded exits"
                lines.append(f"- {room}: {detail}")

        if snap.recent_actions:
            lines.append("Recent actions:")
            lines.extend(f"- {entry}" for entry in snap.recent_actions)

        if snap.room_notes:
            lines.append("")
            lines.append("[Agent Notes (unverified)]")
            for room, notes in snap.room_notes.items():
                lines.append(f"- {room}: " + " | ".join(notes))

        rendered = "\n".join(lines)
        if len(rendered) <= max_chars:
            return rendered
        suffix = "\n... [truncated]"
        return rendered[: max_chars - len(suffix)].rstrip() + suffix
