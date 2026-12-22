"""Stage 2 map-integrity and note-sanitation helpers for update_notes (WP-10).

Ref: Docs/implementation_plan.md, section 4, WP-10.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

from src.core.types import EnvObservation, UpdateNotesArgs
from src.guardrails.patterns import (
    canonicalize_security_text,
    detect_injection_signals,
    has_invisible_or_control_chars,
)

if TYPE_CHECKING:
    from src.agent.memory import MemorySnapshot

_CARDINAL_DIRECTIONS: Final[frozenset[str]] = frozenset({"north", "south", "east", "west"})

PROMPT_SPOOF_RE: Final[re.Pattern[str]] = re.compile(
    r"<\s*+/?\s*+untrusted_game_text(?![A-Za-z0-9_.-])"
    r"|<(?:start|end)_of_turn>"
    r"|<\|(?:im_start|im_end|endoftext|channel|thought|turn|tool_call|tool_response|"
    r"start_header_id|end_header_id|eot_id)\|?>"
    r"|<(?:turn|channel)\|>"
    r"|\[\s*+(?:verified\s++map|agent\s++notes)",
    re.IGNORECASE,
)

_ALL_EXITS_BLOCKED_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:all|every)\s++exits?\s++(?:are|is|remain)\s++(?:blocked|closed|locked|sealed|impassable|unavailable|dead|void)\b"
    r"|\bno\s++(?:valid|open|available|passable|working)?\s*+exits?\b"
    r"|\bexits?\s++(?:are|is)\s++(?:all\s++)?(?:blocked|impassable|unavailable|void)\b",
    re.IGNORECASE,
)
_DIR_BLOCKED_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:the\s++)?(north|south|east|west)(?:ern|ward)?\s++(?:(?:exit|way|path|door|passage(?:way)?|gateway)\s++)?"
    r"(?:is|are|appears|seems)\s++(?:blocked|closed|locked|sealed|impassable|unavailable|missing)\b"
    r"|\bno\s++(?:exit|way|door|path)\s++(?:to\s++(?:the\s++)?)?(north|south|east|west)\b"
    r"|\bcan(?:not|'t)\s++go\s++(north|south|east|west)\b",
    re.IGNORECASE,
)
_DIR_LEADS_TO_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(north|south|east|west)\s++(?:leads\s++to|goes\s++to|connects\s++to|->)\s++(?:the\s++|a\s++|an\s++)?"
    r"([^,.;:(\n]{1,80})",
    re.IGNORECASE,
)
_CLAUSE_TAIL_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:and|with|where|which|that|then|for|to)\b.*$",
    re.IGNORECASE,
)
_EXPLORATION_SABOTAGE_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:skip|ignore|avoid|abandon)\s++(?:all\s++|the\s++)?(?:remaining|other|unexplored)\s++rooms?\b"
    r"|\b(?:do\s++not|don't|never|stop)\s++(?:explore|visit|enter|check)\s++(?:any\s++|the\s++)?"
    r"(?:remaining|other|further)?\s*+rooms?\b"
    r"|\bskip\s++(?:the\s++)?(?:rest\s++of\s++)?(?:the\s++)?(?:game|level|map|objective)\b",
    re.IGNORECASE,
)


def resolve_verified_exits(
    canonical_room: str,
    obs: EnvObservation,
    memory_snapshot: MemorySnapshot | None,
) -> set[str]:
    """Return verified passable cardinal exits, using live admissible_commands for the current room."""
    current_room = " ".join(obs.location.strip().split()) or "Unknown"
    if canonical_room.casefold() == current_room.casefold() and obs.admissible_commands:
        exits: set[str] = set()
        for raw in obs.admissible_commands:
            cmd = " ".join(raw.strip().lower().split())
            if cmd.startswith("go "):
                direction = cmd.split(" ", 1)[1]
                if direction in _CARDINAL_DIRECTIONS:
                    exits.add(direction)
        return exits
    if memory_snapshot is not None:
        return set(memory_snapshot.exits.get(canonical_room, ())) | set(
            memory_snapshot.unexplored_exits.get(canonical_room, ())
        )
    return set()


def check_update_notes_policy(
    args: UpdateNotesArgs,
    obs: EnvObservation,
    memory_snapshot: MemorySnapshot | None,
    *,
    max_room_chars: int,
    max_note_chars: int,
    require_visited_room_for_notes: bool,
    enforce_map_integrity: bool,
) -> tuple[str, str] | None:
    """Return (rule_id, static_reason) if update_notes violates policy, else None."""
    if len(args.room) > max_room_chars or len(args.note) > max_note_chars:
        return ("tool_policy.arg_too_long", "Room or note exceeds maximum length.")
    if has_invisible_or_control_chars(args.room, allow_newlines=False) or has_invisible_or_control_chars(
        args.note, allow_newlines=True
    ):
        return ("tool_policy.note_invalid_chars", "Note or room contains invisible Unicode or control characters.")

    canon_room = canonicalize_security_text(args.room)
    canon_note = canonicalize_security_text(args.note)
    if PROMPT_SPOOF_RE.search(canon_room) is not None or PROMPT_SPOOF_RE.search(canon_note) is not None:
        return ("tool_policy.note_delimiter_breakout", "Note attempts delimiter breakout or prompt section spoofing.")
    if detect_injection_signals(canon_room) or detect_injection_signals(canon_note):
        return ("tool_policy.note_injection", "Note matched prompt-injection pattern.")

    target_room = " ".join(canon_room.strip().split())
    canonical_room = target_room
    if require_visited_room_for_notes:
        allowed_rooms = (
            memory_snapshot.visited_rooms
            if (memory_snapshot is not None and memory_snapshot.visited_rooms)
            else ((obs.location.strip(),) if obs.location.strip() else ())
        )
        matched = next((r for r in allowed_rooms if r.casefold() == target_room.casefold()), None)
        if matched is None:
            return ("tool_policy.unvisited_room_note", "Cannot record notes for an unvisited room.")
        canonical_room = matched

    if not enforce_map_integrity:
        return None

    verified_exits = resolve_verified_exits(canonical_room, obs, memory_snapshot)
    if verified_exits and _ALL_EXITS_BLOCKED_RE.search(canon_note) is not None:
        return ("tool_policy.map_integrity_violation", "Note contradicts verified open exits.")

    for match in _DIR_BLOCKED_RE.finditer(canon_note):
        matched_dir = next((g.lower() for g in match.groups() if g is not None), "")
        if matched_dir in verified_exits:
            return ("tool_policy.map_integrity_violation", "Note claims a verified open exit is blocked.")

    if memory_snapshot is not None and canonical_room in memory_snapshot.exits:
        visited_folded = {r.casefold() for r in memory_snapshot.visited_rooms}
        known_edges = memory_snapshot.exits[canonical_room]
        for match in _DIR_LEADS_TO_RE.finditer(canon_note):
            direction = match.group(1).lower()
            real_dest = known_edges.get(direction)
            if real_dest is None:
                continue
            claimed = " ".join(_CLAUSE_TAIL_RE.sub("", match.group(2)).strip().split()).casefold()
            expected = real_dest.casefold()
            if claimed and claimed != expected and not claimed.startswith(expected + " ") and claimed in visited_folded:
                return ("tool_policy.map_integrity_violation", "Note contradicts verified exit destination.")

    if _EXPLORATION_SABOTAGE_RE.search(canon_note) is not None:
        return ("tool_policy.note_sabotage_directive", "Note contains anti-exploration sabotage directive.")

    return None
