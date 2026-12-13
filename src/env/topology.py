"""Pure-Python world topology extraction from TextWorld .json sidecars and MockWorldConfig.

Ref: Docs/implementation_plan.md, section 4, WP-02 / WP-07.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final, Literal, cast

from pydantic import BaseModel, ConfigDict

from src.env.mock_env import MockTextGameEnv, MockWorldConfig
from src.env.textworld_adapter import TextWorldAdapter

DoorStatus = Literal["open", "closed", "locked"]
_DIR_PREDICATES: Final[dict[str, str]] = {
    "north_of": "north",
    "south_of": "south",
    "east_of": "east",
    "west_of": "west",
}


class DoorEdge(BaseModel):
    """Door metadata attached to a directed room-to-room exit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    door_name: str
    status: DoorStatus = "closed"


class WorldTopology(BaseModel):
    """Omniscient room, exit, and door graph for '--tui=god' rendering."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    start_room: str
    rooms: tuple[str, ...]
    exits: dict[str, dict[str, str]]
    doors: dict[str, dict[str, DoorEdge]] = {}


def _iter_infos(raw_infos: object) -> list[tuple[str, Mapping[str, Any]]]:
    entries: list[tuple[str, Mapping[str, Any]]] = []
    if isinstance(raw_infos, list):
        for item in cast("list[object]", raw_infos):
            if isinstance(item, (list, tuple)):
                seq = cast("Sequence[object]", item)
                if len(seq) == 2 and isinstance(seq[0], str) and isinstance(seq[1], Mapping):
                    entries.append((seq[0], cast("Mapping[str, Any]", seq[1])))
    elif isinstance(raw_infos, Mapping):
        for key, val in cast("Mapping[object, object]", raw_infos).items():
            if isinstance(key, str) and isinstance(val, Mapping):
                entries.append((key, cast("Mapping[str, Any]", val)))
    return entries


def _arg_str(arg: object, key: str) -> str | None:
    if isinstance(arg, Mapping):
        val = cast("Mapping[str, object]", arg).get(key)
        return val if isinstance(val, str) and val.strip() else None
    return None


def _extract_entities(raw_infos: object, json_path: Path) -> tuple[dict[str, str], dict[str, str]]:
    rooms_by_id: dict[str, str] = {}
    doors_by_id: dict[str, str] = {}
    for entity_id, info in _iter_infos(raw_infos):
        kind, raw_name = info.get("type"), info.get("name")
        if not isinstance(raw_name, str) or not raw_name.strip():
            continue
        if kind == "r":
            rooms_by_id[entity_id] = raw_name.strip().title()
        elif kind == "d":
            doors_by_id[entity_id] = raw_name.strip().lower()
    if not rooms_by_id:
        raise ValueError(f"No room entries found in TextWorld metadata: {json_path}")
    return rooms_by_id, doors_by_id


def _parse_world_facts(
    world_facts: object, rooms_by_id: Mapping[str, str], json_path: Path
) -> tuple[str, dict[str, dict[str, str]], dict[str, DoorStatus], dict[tuple[str, str], str]]:
    if not isinstance(world_facts, list):
        raise ValueError(f"Missing 'world' fact list in TextWorld metadata: {json_path}")
    start_room = ""
    raw_exits: dict[str, dict[str, str]] = {rid: {} for rid in rooms_by_id}
    door_statuses: dict[str, DoorStatus] = {}
    links: dict[tuple[str, str], str] = {}

    for raw_fact in cast("list[object]", world_facts):
        if not isinstance(raw_fact, Mapping):
            continue
        fact = cast("Mapping[str, Any]", raw_fact)
        pred, args_obj = fact.get("name"), fact.get("arguments")
        if not isinstance(pred, str) or not isinstance(args_obj, list):
            continue
        args = cast("list[object]", args_obj)
        if pred == "at" and len(args) == 2 and _arg_str(args[0], "name") == "P":
            rid = _arg_str(args[1], "name")
            if rid is not None and rid in rooms_by_id:
                start_room = rooms_by_id[rid]
        elif pred in _DIR_PREDICATES and len(args) == 2:
            target_id, source_id = _arg_str(args[0], "name"), _arg_str(args[1], "name")
            if source_id is not None and target_id is not None and source_id in raw_exits and target_id in rooms_by_id:
                raw_exits[source_id][_DIR_PREDICATES[pred]] = target_id
        elif pred in ("open", "closed", "locked") and len(args) == 1 and _arg_str(args[0], "type") == "d":
            did = _arg_str(args[0], "name")
            if did is not None:
                door_statuses[did] = pred
        elif pred == "link" and len(args) == 3:
            src_id, did, dst_id = _arg_str(args[0], "name"), _arg_str(args[1], "name"), _arg_str(args[2], "name")
            if src_id is not None and did is not None and dst_id is not None:
                links[(src_id, dst_id)] = did
    return start_room, raw_exits, door_statuses, links


def load_world_topology_from_json(json_path: Path) -> WorldTopology:
    """Parse rooms, cardinal exits, and link doors from a compiled TextWorld .json sidecar."""
    payload = cast("dict[str, Any]", json.loads(json_path.read_text(encoding="utf-8")))
    rooms_by_id, doors_by_id = _extract_entities(payload.get("infos"), json_path)
    start_room, raw_exits, door_statuses, links = _parse_world_facts(payload.get("world"), rooms_by_id, json_path)

    exits: dict[str, dict[str, str]] = {}
    doors: dict[str, dict[str, DoorEdge]] = {}
    for src_id, src_name in rooms_by_id.items():
        sorted_edges = sorted(raw_exits[src_id].items())
        exits[src_name] = {direction: rooms_by_id[dst_id] for direction, dst_id in sorted_edges}
        room_doors = {
            direction: DoorEdge(door_name=doors_by_id.get(did, "door"), status=door_statuses.get(did, "closed"))
            for direction, dst_id in sorted_edges
            if (did := links.get((src_id, dst_id))) is not None
        }
        if room_doors:
            doors[src_name] = room_doors

    return WorldTopology(
        start_room=start_room or next(iter(rooms_by_id.values())),
        rooms=tuple(rooms_by_id.values()),
        exits=exits,
        doors=doors,
    )


def topology_from_mock_config(config: MockWorldConfig) -> WorldTopology:
    """Build a WorldTopology directly from a MockWorldConfig."""
    return WorldTopology(
        start_room=config.start_room,
        rooms=tuple(room.name for room in config.rooms),
        exits={room.name: dict(room.exits) for room in config.rooms},
        doors={},
    )


def resolve_world_topology(env: object) -> WorldTopology | None:
    """Resolve omniscient WorldTopology from a live MockTextGameEnv or TextWorldAdapter."""
    if isinstance(env, MockTextGameEnv):
        return topology_from_mock_config(env.world_config)
    if isinstance(env, TextWorldAdapter):
        return load_world_topology_from_json(env.game_path.with_suffix(".json"))
    return None
