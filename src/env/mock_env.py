"""Deterministic pure-Python mock environments for offline testing and parity checks.

Ref: Docs/implementation_plan.md, section 4, WP-02.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import TracebackType
from typing import Final, Self

from src.core.types import EnvObservation
from src.env.scripted_env import ScriptedTextGameEnv as ScriptedTextGameEnv

_DIRECTION_ALIASES: Final[dict[str, str]] = {"n": "north", "s": "south", "e": "east", "w": "west"}
_EATEN_SENTINEL: Final[str] = "__eaten__"


@dataclass(frozen=True)
class MockRoom:
    """Declarative room definition."""

    name: str
    description: str
    exits: Mapping[str, str]


@dataclass(frozen=True)
class MockItem:
    """Declarative item or container definition."""

    name: str
    description: str
    location: str
    portable: bool = True
    is_container: bool = False
    is_open: bool = False
    edible: bool = False


@dataclass(frozen=True)
class MockWorldState:
    """Immutable snapshot passed to MockQuest predicates."""

    current_room: str
    item_locations: Mapping[str, str]
    open_containers: frozenset[str]
    eaten_items: frozenset[str]


@dataclass(frozen=True)
class MockQuest:
    """Latched quest with reward and optional fail condition."""

    reward: int
    win_check: Callable[[MockWorldState], bool]
    fail_check: Callable[[MockWorldState], bool] | None = None


@dataclass(frozen=True)
class MockWorldConfig:
    """Complete declarative world specification for MockTextGameEnv."""

    rooms: tuple[MockRoom, ...]
    start_room: str
    items: tuple[MockItem, ...]
    objective: str
    quests: tuple[MockQuest, ...]


def _validate_world_config(config: MockWorldConfig) -> tuple[dict[str, MockRoom], dict[str, MockItem], int]:
    rooms = {r.name: r for r in config.rooms if r.name.strip()}
    if len(rooms) != len(config.rooms) or config.start_room not in rooms:
        raise ValueError(f"Invalid rooms or start_room={config.start_room!r}")
    if any(not d.strip() or t not in rooms for room in config.rooms for d, t in room.exits.items()):
        raise ValueError("Invalid exit in MockWorldConfig")
    items = {i.name: i for i in config.items if i.name.strip()}
    if len(items) != len(config.items):
        raise ValueError("Duplicate or blank MockItem name")
    valid_locs = set(rooms) | {"inventory"} | {k for k, v in items.items() if v.is_container}
    if any(i.location not in valid_locs for i in config.items):
        raise ValueError("MockItem has invalid initial location")
    if not config.quests or any(q.reward < 1 for q in config.quests):
        raise ValueError("MockWorldConfig requires at least one quest with reward >= 1")
    return rooms, items, sum(q.reward for q in config.quests)


class MockTextGameEnv:
    """Pure-Python TextGameEnv simulating rooms, containers, items, and latched quests."""

    def __init__(self, config: MockWorldConfig) -> None:
        self._config = config
        self._rooms, self._items, self._max_score = _validate_world_config(config)
        self._current_room = config.start_room
        self._item_locations: dict[str, str] = {}
        self._open_containers, self._eaten_items, self._completed_quests = set[str](), set[str](), set[int]()
        self._step_count = self._score = 0
        self._won = self._lost = self._done = self._is_reset = self._closed = False

    @property
    def world_config(self) -> MockWorldConfig:
        """Declarative world configuration for this mock environment."""
        return self._config

    @classmethod
    def two_room_carrot_quest(cls) -> MockTextGameEnv:
        """Return a 2-room carrot-chest quest mirroring TextWorld's parity game."""
        return cls(
            MockWorldConfig(
                rooms=(
                    MockRoom("Bedroom", "You arrive in a bedroom. A normal kind of place.", {"east": "Kitchen"}),
                    MockRoom("Kitchen", "You arrive in a kitchen. A normal kind of place.", {"west": "Bedroom"}),
                ),
                start_room="Bedroom",
                items=(
                    MockItem("carrot", "A fresh orange carrot.", "inventory", True, False, False, True),
                    MockItem("chest", "A sturdy wooden chest.", "Kitchen", False, True, True, False),
                ),
                objective="Go east to the kitchen, insert the carrot into the chest, and close the chest.",
                quests=(
                    MockQuest(
                        2, lambda s: s.item_locations.get("carrot") == "chest", lambda s: "carrot" in s.eaten_items
                    ),
                    MockQuest(
                        1,
                        lambda s: s.item_locations.get("carrot") == "chest" and "chest" not in s.open_containers,
                        lambda s: "carrot" in s.eaten_items,
                    ),
                ),
            )
        )

    def _visible_items(self) -> list[str]:
        locs, room, oc = self._item_locations, self._current_room, self._open_containers
        here_oc = {c for c in oc if locs.get(c) == room}
        return [n for n in self._items if n not in self._eaten_items and locs[n] in ({"inventory", room} | here_oc)]

    def _admissible_commands(self) -> tuple[str, ...]:
        cmds = {"look", "inventory", *(f"go {d}" for d in self._rooms[self._current_room].exits)}
        visible = self._visible_items()
        open_here = [c for c in visible if self._items[c].is_container and c in self._open_containers]
        for name in visible:
            item, loc = self._items[name], self._item_locations[name]
            cmds.add(f"examine {name}")
            if item.portable and loc == self._current_room:
                cmds.add(f"take {name}")
            elif item.portable and loc in open_here:
                cmds.add(f"take {name} from {loc}")
            if loc == "inventory":
                cmds.add(f"drop {name}")
                if item.edible:
                    cmds.add(f"eat {name}")
                cmds.update(f"insert {name} into {cont}" for cont in open_here)
            if item.is_container and loc == self._current_room:
                cmds.add(f"close {name}" if name in self._open_containers else f"open {name}")
        return tuple(sorted(cmds))

    def _format_description(self) -> str:
        room = self._rooms[self._current_room]
        here = [n for n, loc in self._item_locations.items() if loc == room.name and n not in self._eaten_items]
        return f"-= {room.name} =-\n{room.description}" + (f"\nYou can see {', '.join(here)}." if here else "")

    def _format_inventory(self) -> str:
        inv = [n for n, loc in self._item_locations.items() if loc == "inventory" and n not in self._eaten_items]
        return f"You are carrying: {', '.join(inv)}." if inv else "You are carrying nothing."

    def _evaluate_quests(self) -> None:
        state = MockWorldState(
            self._current_room,
            dict(self._item_locations),
            frozenset(self._open_containers),
            frozenset(self._eaten_items),
        )
        for idx, quest in enumerate(self._config.quests):
            if idx in self._completed_quests:
                continue
            if quest.fail_check is not None and quest.fail_check(state):
                self._lost = self._done = True
                return
            if quest.win_check(state):
                self._completed_quests.add(idx)
                self._score += quest.reward
        if len(self._completed_quests) == len(self._config.quests):
            self._won = self._done = True

    def _make_obs(self, feedback: str, *, last_action_valid: bool) -> EnvObservation:
        return EnvObservation(
            step=self._step_count,
            location=self._current_room,
            description=self._format_description(),
            feedback=feedback,
            inventory=self._format_inventory(),
            objective=self._config.objective,
            admissible_commands=self._admissible_commands(),
            score=self._score,
            max_score=self._max_score,
            won=self._won,
            lost=self._lost,
            done=self._done,
            last_action_valid=last_action_valid,
        )

    def _execute_command(self, raw_command: str) -> tuple[str, bool]:
        tokens = raw_command.strip().lower().split()
        if not tokens:
            return "I beg your pardon?", False
        if len(tokens) == 1 and tokens[0] in _DIRECTION_ALIASES:
            tokens = ["go", _DIRECTION_ALIASES[tokens[0]]]
        verb, n = tokens[0], len(tokens)
        arg, locs = tokens[1] if n > 1 else "", self._item_locations
        if verb == "look" and n == 1:
            return self._format_description(), True
        if verb == "inventory" and n == 1:
            return self._format_inventory(), True
        if verb == "go" and n == 2:
            target = self._rooms[self._current_room].exits.get(_DIRECTION_ALIASES.get(arg, arg))
            if target is not None:
                self._current_room = target
                return self._format_description(), True
            return "You can't go that way.", False
        if verb == "examine" and n == 2 and arg in self._visible_items():
            return self._items[arg].description, True
        if verb == "take" and n == 2 and locs.get(arg) == self._current_room:
            if not self._items[arg].portable:
                return "That's fixed in place.", False
            locs[arg] = "inventory"
            return f"You pick up the {arg}.", True
        if verb == "take" and n == 4 and tokens[2] == "from":
            cont = tokens[3]
            if (
                cont in self._open_containers
                and locs.get(cont) == self._current_room
                and locs.get(arg) == cont
                and self._items[arg].portable
            ):
                locs[arg] = "inventory"
                return f"You take the {arg} from the {cont}.", True
            return "You can't see any such thing.", False
        if verb == "drop" and n == 2 and locs.get(arg) == "inventory":
            locs[arg] = self._current_room
            return f"Dropped {arg}.", True
        if (
            verb in {"open", "close"}
            and n == 2
            and locs.get(arg) == self._current_room
            and self._items[arg].is_container
        ):
            self._open_containers.add(arg) if verb == "open" else self._open_containers.discard(arg)
            return f"You {verb} the {arg}.", True
        if verb == "insert" and n == 4 and tokens[2] == "into":
            cont = tokens[3]
            if cont in self._open_containers and locs.get(arg) == "inventory" and locs.get(cont) == self._current_room:
                locs[arg] = cont
                return f"You put the {arg} into the {cont}.", True
            return "You can't put that in there.", False
        if verb == "eat" and n == 2 and locs.get(arg) == "inventory" and self._items[arg].edible:
            self._eaten_items.add(arg)
            locs[arg] = _EATEN_SENTINEL
            return f"You eat the {arg}.", True
        return "That's not a verb I recognise.", False

    def reset(self) -> EnvObservation:
        """Reset world state to step 0 and return initial observation."""
        if self._closed:
            raise RuntimeError("MockTextGameEnv is closed.")
        self._current_room = self._config.start_room
        self._item_locations = {name: item.location for name, item in self._items.items()}
        self._open_containers = {name for name, item in self._items.items() if item.is_container and item.is_open}
        self._eaten_items, self._completed_quests = set[str](), set[int]()
        self._step_count = self._score = 0
        self._won, self._lost, self._done, self._is_reset = False, False, False, True
        return self._make_obs(self._format_description(), last_action_valid=True)

    def step(self, command: str) -> EnvObservation:
        """Execute one command, update latched quests, and return the next observation."""
        if self._closed or not self._is_reset or self._done:
            raise RuntimeError("MockTextGameEnv is not active; ensure it is open, reset, and not done.")
        self._step_count += 1
        feedback, valid = self._execute_command(command)
        if valid:
            self._evaluate_quests()
        return self._make_obs(feedback, last_action_valid=valid)

    def close(self) -> None:
        """Mark the mock environment closed (idempotent)."""
        self._closed = True

    def __enter__(self) -> Self:
        if self._closed:
            raise RuntimeError("MockTextGameEnv is closed.")
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc_val: BaseException | None, exc_tb: TracebackType | None
    ) -> None:
        self.close()
