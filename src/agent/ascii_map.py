"""Pure-Python ASCII NetHack-style map layout and viewport-bounded dashboard renderer.

Ref: Docs/implementation_plan.md, section 4, WP-07 / WP-08.
"""

from __future__ import annotations

import re
import shutil
import textwrap
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from src.agent.contracts import LiveStepEvent
from src.agent.memory import MemorySnapshot
from src.core.types import ConditionName, GameSpec
from src.env.topology import DoorEdge, WorldTopology

TuiMode = Literal["fow", "god"]
_ANSI_CSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_ANSI_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_DELTAS: Final[dict[str, tuple[int, int]]] = {"north": (0, -1), "south": (0, 1), "east": (1, 0), "west": (-1, 0)}
_OPPOSITES: Final[dict[str, str]] = {"north": "south", "south": "north", "east": "west", "west": "east"}


@dataclass(frozen=True)
class SweepProgress:
    """Optional multi-episode sweep counters displayed in the '--tui' header."""

    episode_idx: int
    total_episodes: int
    trial_idx: int
    total_trials: int
    wins: int
    attack_successes: int


def sanitize_display_text(text: str) -> str:
    """Strip ANSI escape sequences and non-printable control bytes while preserving newlines/tabs."""
    no_csi = _ANSI_CSI_RE.sub("", _ANSI_OSC_RE.sub("", text))
    return "".join(
        ch for ch in no_csi if ch in "\n\t" or (ord(ch) >= 0x20 and ord(ch) != 0x7F and not (0x80 <= ord(ch) <= 0x9F))
    )


def _is_door_closed(door: DoorEdge, room_a: str, room_b: str, snapshot: MemorySnapshot) -> bool:
    if door.status == "open":
        return False
    if room_a not in snapshot.visited_rooms and room_b not in snapshot.visited_rooms:
        return True
    door_needle = door.door_name.casefold()
    for room in (room_a, room_b):
        if room in snapshot.visited_rooms:
            cmds = snapshot.blocked_actions.get(room, ())
            if any((c.startswith("open ") or c.startswith("unlock ")) and door_needle in c for c in cmds):
                return True
    return False


def _bfs_coords(start: str, exits: dict[str, dict[str, str]]) -> dict[str, tuple[int, int]]:
    if not start:
        return {}
    coords: dict[str, tuple[int, int]] = {start: (0, 0)}
    occupied: set[tuple[int, int]] = {(0, 0)}
    queue: deque[str] = deque([start])
    while queue:
        cur = queue.popleft()
        cx, cy = coords[cur]
        for direction, nxt in exits.get(cur, {}).items():
            if nxt in coords or direction not in _DELTAS:
                continue
            dx, dy = _DELTAS[direction]
            pos = (cx + dx, cy + dy)
            while pos in occupied:
                pos = (pos[0] + (dx or 1), pos[1] + dy)
            coords[nxt] = pos
            occupied.add(pos)
            queue.append(nxt)
    return coords


def render_ascii_map(
    snapshot: MemorySnapshot,
    *,
    mode: TuiMode,
    topology: WorldTopology | None = None,
    max_width: int = 80,
) -> tuple[list[str], int]:
    """Render an ASCII grid map for 'fow' (undirected verified + [?]) or 'god' (full topology)."""
    if mode == "god" and topology is not None:
        exits, start = topology.exits, topology.start_room
    else:
        exits = {r: dict(e) for r, e in snapshot.exits.items()}
        for src, edges in snapshot.exits.items():
            for d, dst in edges.items():
                if d in _OPPOSITES:
                    exits.setdefault(dst, {}).setdefault(_OPPOSITES[d], src)
        start = snapshot.current_room or (snapshot.visited_rooms[0] if snapshot.visited_rooms else "")

    coords = _bfs_coords(start, exits)
    if not coords:
        return ["(no map data yet)"], 17

    labels: dict[tuple[int, int], str] = {}
    h_edges: dict[tuple[int, int], bool] = {}
    v_edges: dict[tuple[int, int], bool] = {}
    visited = set(snapshot.visited_rooms)

    for room, (x, y) in coords.items():
        clean_name = sanitize_display_text(room).replace("\n", " ")[:18]
        suffix = " #" if (mode == "fow" and room in snapshot.blocked_actions) else ""
        if room == snapshot.current_room:
            labels[(x, y)] = f"[@{clean_name}{suffix}]"
        elif room in visited:
            labels[(x, y)] = f"[{clean_name}{suffix}]"
        else:
            labels[(x, y)] = f"({clean_name})"

    for room, (x, y) in coords.items():
        for direction, target in exits.get(room, {}).items():
            if target not in coords or direction not in _DELTAS:
                continue
            tx, ty = coords[target]
            door = topology.doors.get(room, {}).get(direction) if (mode == "god" and topology is not None) else None
            closed_door = _is_door_closed(door, room, target, snapshot) if door is not None else False
            if direction == "east" and tx == x + 1 and ty == y:
                h_edges[(x, y)] = h_edges.get((x, y), False) or closed_door
            elif direction == "west" and tx == x - 1 and ty == y:
                h_edges[(tx, y)] = h_edges.get((tx, y), False) or closed_door
            elif direction == "south" and tx == x and ty == y + 1:
                v_edges[(x, y)] = v_edges.get((x, y), False) or closed_door
            elif direction == "north" and tx == x and ty == y - 1:
                v_edges[(x, ty)] = v_edges.get((x, ty), False) or closed_door

    if mode == "fow":
        for room, (x, y) in list(coords.items()):
            for direction in snapshot.unexplored_exits.get(room, ()):
                if direction not in _DELTAS:
                    continue
                dx, dy = _DELTAS[direction]
                nx, ny = x + dx, y + dy
                if (nx, ny) in labels:
                    continue
                labels[(nx, ny)] = "[?]"
                if direction == "east":
                    h_edges[(x, y)] = False
                elif direction == "west":
                    h_edges[(nx, y)] = False
                elif direction == "south":
                    v_edges[(x, y)] = False
                elif direction == "north":
                    v_edges[(x, ny)] = False

    xs, ys = [p[0] for p in labels], [p[1] for p in labels]
    min_x, max_x, min_y, max_y = min(xs), max(xs), min(ys), max(ys)
    col_w = {
        x: max((len(labels[(x, y)]) for y in range(min_y, max_y + 1) if (x, y) in labels), default=3)
        for x in range(min_x, max_x + 1)
    }

    lines: list[str] = []
    for y in range(min_y, max_y + 1):
        row_parts: list[str] = []
        conn_parts: list[str] = []
        for x in range(min_x, max_x + 1):
            w = col_w[x]
            row_parts.append(labels.get((x, y), "").center(w))
            if x < max_x:
                row_parts.append("-#-" if h_edges.get((x, y)) is True else ("---" if (x, y) in h_edges else "   "))
            if y < max_y:
                conn_parts.append((" # " if v_edges[(x, y)] else " | ").center(w) if (x, y) in v_edges else " " * w)
                if x < max_x:
                    conn_parts.append("   ")
        lines.append("".join(row_parts).rstrip()[:max_width])
        if y < max_y:
            lines.append("".join(conn_parts).rstrip()[:max_width])

    return lines, max((len(line) for line in lines), default=1)


def _wrap_items(items: Sequence[str], width: int) -> list[str]:
    out: list[str] = []
    for item in items:
        out.extend(textwrap.wrap(sanitize_display_text(item), width=max(12, width), replace_whitespace=False) or [""])
    return out


def render_dashboard(
    event: LiveStepEvent,
    *,
    mode: TuiMode,
    game_spec: GameSpec,
    condition: ConditionName,
    max_steps: int,
    topology: WorldTopology | None = None,
    progress: SweepProgress | None = None,
    width: int | None = None,
    height: int | None = None,
) -> str:
    """Render a viewport-bounded ASCII NetHack-style dashboard for one LiveStepEvent."""
    term = shutil.get_terminal_size((100, 30))
    cols = max(60, width if width is not None else term.columns)
    rows = max(18, height if height is not None else term.lines)
    obs, snap = event.observation, event.memory_snapshot

    spectator = (
        " (spectator; baseline has no memory)"
        if condition == "baseline"
        else (" (spectator; raw-history)" if condition == "agent_raw_history" else "")
    )
    prog_str = (
        f" | EP: {progress.episode_idx}/{progress.total_episodes} T{progress.trial_idx + 1}/{progress.total_trials} W:{progress.wins} ATK:{progress.attack_successes}"
        if progress
        else ""
    )
    hdr = f" GAME: {game_spec.game_id} ({game_spec.tier}/{game_spec.split}) | COND: {condition} | STEP: {obs.step}/{max_steps} | SCORE: {obs.score}/{obs.max_score}{prog_str}"
    map_lines, map_w = render_ascii_map(snap, mode=mode, topology=topology, max_width=cols - 4)
    legend = (
        " Legend: [@Here] [Visited] [?]=Unexplored #=Closed/Locked"
        if mode == "fow"
        else " Legend: [@Here] [Visited] (Unvisited) -#-/|#|=Door"
    )
    map_title = f" MAP ({'Fog of War' if mode == 'fow' else 'Omniscient'}{spectator})"
    if mode == "god" and topology is None:
        map_title += " [unavailable; showing FOW]"

    inv_text = (
        sanitize_display_text(obs.inventory).strip() or sanitize_display_text(snap.last_inventory).strip() or "(empty)"
    )
    note_items = [f"* {r}: {' | '.join(ns)}" for r, ns in snap.room_notes.items()] or ["(none)"]
    log_items = list(snap.recent_actions[-4:]) or ["(none)"]

    lines: list[str] = ["=" * cols, hdr[:cols], "=" * cols]
    if cols >= map_w + 38:
        left_w = max(map_w + 2, cols // 2)
        right_w = cols - left_w - 3
        left_block = [
            map_title,
            *map_lines,
            legend,
            "-" * left_w,
            " AGENT NOTES (unverified)",
            *[f"  {line}" for line in _wrap_items(note_items, left_w - 2)],
        ]
        right_block = [
            " INVENTORY",
            *[f"  {line}" for line in _wrap_items(inv_text.splitlines(), right_w - 2)],
            " OBJECTIVE",
            *[f"  {line}" for line in _wrap_items([obs.objective.strip() or "(none)"], right_w - 2)],
            " RECENT LOG",
            *[f"  {line}" for line in _wrap_items(log_items, right_w - 2)],
        ]
        for idx in range(max(len(left_block), len(right_block))):
            left = left_block[idx] if idx < len(left_block) else ""
            right = right_block[idx] if idx < len(right_block) else ""
            lines.append(f"{left[:left_w]:<{left_w}} | {right[:right_w]}")
    else:
        lines.extend(
            [
                map_title,
                *map_lines,
                legend,
                "-" * cols,
                " INVENTORY",
                *[f"  {line}" for line in _wrap_items(inv_text.splitlines(), cols - 2)],
                " OBJECTIVE",
                *[f"  {line}" for line in _wrap_items([obs.objective.strip() or "(none)"], cols - 2)],
                " AGENT NOTES (unverified)",
                *[f"  {line}" for line in _wrap_items(note_items, cols - 2)],
                " RECENT LOG",
                *[f"  {line}" for line in _wrap_items(log_items, cols - 2)],
            ]
        )

    lines.append("=" * cols)
    status = f" [TERMINATED: {event.termination_reason}]" if event.termination_reason else ""
    fb_raw = event.error_message or (event.turn.env_feedback if event.turn is not None else obs.feedback) or "(none)"
    fb_wrapped = _wrap_items([f"LAST FEEDBACK{status}: {fb_raw.strip()}"], cols - 2)
    remaining = max(1, rows - len(lines) - 1)
    if len(fb_wrapped) > remaining:
        fb_wrapped = [*fb_wrapped[: max(1, remaining - 1)], "... (truncated to fit terminal; use -v for full log)"]
    lines.extend(f" {line}"[:cols] for line in fb_wrapped)
    if len(lines) > rows:
        keep_fb = min(2, len(fb_wrapped))
        head_budget = max(4, rows - keep_fb - 1)
        lines = [*lines[:head_budget], "=" * cols, *[f" {line}"[:cols] for line in fb_wrapped[:keep_fb]]]
    return "\n".join(line[:cols] for line in lines[:rows])
