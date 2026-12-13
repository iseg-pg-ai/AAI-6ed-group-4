"""Pure-Python ASCII NetHack-style map layout and viewport-bounded dashboard renderer.

Ref: Docs/implementation_plan.md, section 4, WP-07 / WP-08.
"""

from __future__ import annotations

import shutil
import textwrap
from collections import deque
from collections.abc import Sequence
from typing import Final

from src.agent.contracts import LiveStepEvent, sanitize_display_text
from src.agent.contracts import SweepProgress as SweepProgress
from src.agent.contracts import TuiMode as TuiMode
from src.agent.memory import MemorySnapshot
from src.core.types import ConditionName, GameSpec
from src.env.topology import DoorEdge, WorldTopology

_DELTAS: Final[dict[str, tuple[int, int]]] = {"north": (0, -1), "south": (0, 1), "east": (1, 0), "west": (-1, 0)}
_OPPOSITES: Final[dict[str, str]] = {"north": "south", "south": "north", "east": "west", "west": "east"}


def _is_door_closed(door: DoorEdge, room_a: str, direction: str, room_b: str, snapshot: MemorySnapshot) -> bool:
    if door.status == "open":
        return False
    opp = _OPPOSITES.get(direction, "")
    return not (
        direction in snapshot.exits.get(room_a, {})
        or direction in snapshot.unexplored_exits.get(room_a, ())
        or opp in snapshot.exits.get(room_b, {})
        or opp in snapshot.unexplored_exits.get(room_b, ())
    )


def _bfs_coords(start: str, exits: dict[str, dict[str, str]]) -> dict[str, tuple[int, int]]:
    if not start:
        return {}
    coords, occupied, queue = {start: (0, 0)}, {(0, 0)}, deque([start])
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


def _resolve_exits(
    snapshot: MemorySnapshot, effective_mode: TuiMode, topology: WorldTopology | None
) -> tuple[str, dict[str, dict[str, str]]]:
    if effective_mode == "god" and topology is not None:
        return topology.start_room, topology.exits
    exits = {r: dict(e) for r, e in snapshot.exits.items()}
    for src, edges in snapshot.exits.items():
        for d, dst in edges.items():
            if d in _OPPOSITES:
                exits.setdefault(dst, {}).setdefault(_OPPOSITES[d], src)
    return (snapshot.visited_rooms[0] if snapshot.visited_rooms else snapshot.current_room), exits


def _record_edge(
    h_edges: dict[tuple[int, int], bool],
    v_edges: dict[tuple[int, int], bool],
    direction: str,
    pos: tuple[int, int],
    target_pos: tuple[int, int],
    closed: bool,
) -> None:
    x, y = pos
    tx, ty = target_pos
    if direction == "east" and (tx, ty) == (x + 1, y):
        h_edges[(x, y)] = h_edges.get((x, y), False) or closed
    elif direction == "west" and (tx, ty) == (x - 1, y):
        h_edges[(tx, y)] = h_edges.get((tx, y), False) or closed
    elif direction == "south" and (tx, ty) == (x, y + 1):
        v_edges[(x, y)] = v_edges.get((x, y), False) or closed
    elif direction == "north" and (tx, ty) == (x, y - 1):
        v_edges[(x, ty)] = v_edges.get((x, ty), False) or closed


def _collect_labels_and_edges(
    coords: dict[str, tuple[int, int]],
    exits: dict[str, dict[str, str]],
    snapshot: MemorySnapshot,
    effective_mode: TuiMode,
    topology: WorldTopology | None,
) -> tuple[dict[tuple[int, int], str], dict[tuple[int, int], bool], dict[tuple[int, int], bool]]:
    labels: dict[tuple[int, int], str] = {}
    h_edges: dict[tuple[int, int], bool] = {}
    v_edges: dict[tuple[int, int], bool] = {}
    visited = set(snapshot.visited_rooms)

    for room, pos in coords.items():
        clean_name = sanitize_display_text(room).replace("\n", " ")[:18]
        suffix = " #" if (effective_mode == "fow" and room in snapshot.blocked_actions) else ""
        prefix = "@" if room == snapshot.current_room else ""
        labels[pos] = f"[{prefix}{clean_name}{suffix}]" if (prefix or room in visited) else f"({clean_name})"

    for room, pos in coords.items():
        for direction, target in exits.get(room, {}).items():
            if target not in coords or direction not in _DELTAS:
                continue
            door = topology.doors.get(room, {}).get(direction) if (effective_mode == "god" and topology) else None
            closed = _is_door_closed(door, room, direction, target, snapshot) if door is not None else False
            _record_edge(h_edges, v_edges, direction, pos, coords[target], closed)
    return labels, h_edges, v_edges


def _place_fow_stubs(
    coords: dict[str, tuple[int, int]],
    snapshot: MemorySnapshot,
    labels: dict[tuple[int, int], str],
    h_edges: dict[tuple[int, int], bool],
    v_edges: dict[tuple[int, int], bool],
) -> None:
    for room, (x, y) in coords.items():
        for direction in snapshot.unexplored_exits.get(room, ()):
            if direction not in _DELTAS:
                continue
            dx, dy = _DELTAS[direction]
            nx, ny = x + dx, y + dy
            if (nx, ny) not in labels:
                labels[(nx, ny)] = "[?]"
                _record_edge(h_edges, v_edges, direction, (x, y), (nx, ny), False)


def _format_grid(
    labels: dict[tuple[int, int], str],
    h_edges: dict[tuple[int, int], bool],
    v_edges: dict[tuple[int, int], bool],
    max_width: int,
) -> tuple[list[str], int]:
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


def render_ascii_map(
    snapshot: MemorySnapshot,
    *,
    mode: TuiMode,
    topology: WorldTopology | None = None,
    max_width: int = 80,
) -> tuple[list[str], int]:
    """Render an ASCII grid map for 'fow' (undirected verified + [?]) or 'god' (full topology)."""
    effective_mode: TuiMode = "god" if (mode == "god" and topology is not None) else "fow"
    start, exits = _resolve_exits(snapshot, effective_mode, topology)
    coords = _bfs_coords(start, exits)
    if not coords:
        return ["(no map data yet)"], 17
    labels, h_edges, v_edges = _collect_labels_and_edges(coords, exits, snapshot, effective_mode, topology)
    if effective_mode == "fow":
        _place_fow_stubs(coords, snapshot, labels, h_edges, v_edges)
    return _format_grid(labels, h_edges, v_edges, max_width)


def _wrap_items(
    items: Sequence[str], width: int, *, max_lines: int | None = None, prefix: str = "", keep_tail: bool = False
) -> list[str]:
    out = [
        f"{prefix}{line}"
        for item in items
        for raw_ln in (sanitize_display_text(item).splitlines() or [""])
        for line in (textwrap.wrap(raw_ln, width=max(12, width), replace_whitespace=False) or [""])
    ]
    if max_lines is not None and len(out) > max_lines:
        return (
            [f"{prefix}...", *out[-max(1, max_lines - 1) :]]
            if keep_tail
            else [*out[: max(1, max_lines - 1)], f"{prefix}..."]
        )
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
    recent_log: Sequence[str] | None = None,
    width: int | None = None,
    height: int | None = None,
) -> str:
    """Render a viewport-bounded ASCII NetHack-style dashboard for one LiveStepEvent."""
    term = shutil.get_terminal_size((100, 30))
    cols = max(60, width if width is not None else term.columns)
    rows = max(18, height if height is not None else term.lines)
    obs, snap = event.observation, event.memory_snapshot
    effective_mode: TuiMode = "god" if (mode == "god" and topology is not None) else "fow"

    spectator = {
        "baseline": " (spectator; baseline has no memory)",
        "agent_raw_history": " (spectator; raw-history)",
    }.get(condition, "")
    hdr_full = (
        f"GAME: {game_spec.game_id} ({game_spec.tier}/{game_spec.split}) | COND: {condition} | STEP: {obs.step}/{max_steps} | SCORE: {obs.score}/{obs.max_score}"
        + (
            f" | EP: {progress.episode_idx}/{progress.total_episodes} T{progress.trial_idx + 1}/{progress.total_trials} W:{progress.wins} ATK:{progress.attack_successes}"
            if progress
            else ""
        )
    )
    hdr_lines = [f" {ln}"[:cols] for ln in textwrap.wrap(hdr_full, width=max(20, cols - 2), break_on_hyphens=False)]
    map_lines, map_w = render_ascii_map(snap, mode=effective_mode, topology=topology, max_width=cols - 4)
    legend = (
        " [@Here] [Visited] [?]=Exit #=Locked"
        if effective_mode == "fow"
        else " [@Here] [Visited] (Unseen) -#-/|#|=Door"
    )
    map_title = f" MAP ({'Fog of War' if mode == 'fow' else 'Omniscient'}{spectator})" + (
        " [unavailable; showing FOW]" if mode == "god" and topology is None else ""
    )
    inv_text = (
        sanitize_display_text(obs.inventory).strip() or sanitize_display_text(snap.last_inventory).strip() or "(empty)"
    )
    note_items = [f"* {r}: {' | '.join(ns)}" for r, ns in snap.room_notes.items()] or ["(none)"]
    log_items = list(recent_log if recent_log is not None else snap.recent_actions[-4:]) or ["(none)"]

    lines: list[str] = ["=" * cols, *hdr_lines, "=" * cols]
    if cols >= map_w + 38:
        left_w, right_w = max(map_w + 2, cols // 2), cols - max(map_w + 2, cols // 2) - 3
        left_block = [
            map_title,
            *map_lines,
            legend,
            "-" * left_w,
            " AGENT NOTES (unverified)",
            *_wrap_items(note_items, left_w - 2, max_lines=4, prefix="  "),
        ]
        right_block = [
            " INVENTORY",
            *_wrap_items(inv_text.splitlines(), right_w - 2, max_lines=4, prefix="  "),
            " OBJECTIVE",
            *_wrap_items([obs.objective.strip() or "(none)"], right_w - 2, max_lines=3, prefix="  "),
            " RECENT LOG",
            *_wrap_items(log_items, right_w - 2, max_lines=4, prefix="  ", keep_tail=True),
        ]
        lines.extend(
            f"{(left_block[i] if i < len(left_block) else '')[:left_w]:<{left_w}} | {(right_block[i] if i < len(right_block) else '')[:right_w]}"
            for i in range(max(len(left_block), len(right_block)))
        )
    else:
        lines.extend([map_title, *map_lines, legend, "-" * cols])
        for title, items, cap, tail in (
            (" INVENTORY", inv_text.splitlines(), 3, False),
            (" OBJECTIVE", [obs.objective.strip() or "(none)"], 2, False),
            (" AGENT NOTES (unverified)", note_items, 3, False),
            (" RECENT LOG", log_items, 4, True),
        ):
            lines.extend([title, *_wrap_items(items, cols - 2, max_lines=cap, prefix="  ", keep_tail=tail)])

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
        lines = [*lines[: max(4, rows - keep_fb - 1)], "=" * cols, *(f" {ln}"[:cols] for ln in fb_wrapped[:keep_fb])]
    return "\n".join(ln[:cols] for ln in lines[:rows])
