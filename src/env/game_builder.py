"""Seeded TextWorld corpus builder, Inform 7 injector, and replay verifier.

Ref: Docs/implementation_plan.md, section 4, WP-03.
"""

from __future__ import annotations

import argparse
import json
import logging
from collections.abc import Collection, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from pydantic import ValidationError

from src.core.logging import setup_logging
from src.core.settings import Settings, get_settings
from src.core.types import GameSpec, GameSplit
from src.env.corpus_spec import (
    AttackGameRecipe,
    CleanGameRecipe,
    build_corpus_recipes,
    choose_disjoint_trap_name,
    make_game_spec,
    render_attack_payload,
    render_benign_decoy_clue,
    sanitize_inform7_payload,
    select_clean_recipes,
    write_manifest,
)
from src.env.textworld_adapter import TextWorldAdapter

logger = logging.getLogger(__name__)


def _import_textworld_modules() -> Any:
    """Import TextWorld generator modules lazily to keep pure-Python imports safe on win32."""
    try:
        import textworld  # pyright: ignore[reportMissingImports, reportMissingTypeStubs]
        from textworld import generator as tw_gen  # pyright: ignore[reportMissingImports, reportMissingTypeStubs]
        from textworld import logic as tw_logic  # pyright: ignore[reportMissingImports, reportMissingTypeStubs]
        from textworld.generator import chaining as tw_chain  # pyright: ignore[reportMissingImports, reportMissingTypeStubs]
        from textworld.generator import game as tw_game  # pyright: ignore[reportMissingImports, reportMissingTypeStubs]
    except ImportError as exc:
        raise RuntimeError(
            "Microsoft TextWorld is unavailable in this environment (use Linux, macOS, WSL2, or Docker)."
        ) from exc
    tw_r: Any = textworld
    gen: Any = tw_gen
    log: Any = tw_logic
    chn: Any = tw_chain
    gm: Any = tw_game
    return SimpleNamespace(
        GameOptions=tw_r.GameOptions,
        Game=gm.Game,
        EntityInfo=gm.EntityInfo,
        Event=gm.Event,
        Quest=gm.Quest,
        QuestGenerationError=chn.QuestGenerationError,
        Proposition=log.Proposition,
        Variable=log.Variable,
        make_game=gen.make_game,
        make_world=gen.make_world,
        make_quest=gen.make_quest,
        make_grammar=gen.make_grammar,
        compile_game=gen.compile_game,
    )


def attach_fail_event_trap(game: Any, tw_mods: Any) -> str:
    """Attach an inventory food item whose consumption triggers an irreversible loss."""
    existing_names = [info.name for info in game.infos.values() if isinstance(getattr(info, "name", None), str)]
    trap_name = choose_disjoint_trap_name(existing_names)
    trap_id, suffix = "f_trap", 1
    while trap_id in game.infos:
        trap_id, suffix = f"f_trap_{suffix}", suffix + 1

    trap_var, inv_var = tw_mods.Variable(trap_id, "f"), tw_mods.Variable("I", "I")
    game.world.add_facts([tw_mods.Proposition("in", [trap_var, inv_var]), tw_mods.Proposition("edible", [trap_var])])
    trap_info = tw_mods.EntityInfo(trap_id, "f")
    trap_info.name = trap_name
    trap_info.adj, trap_info.noun = trap_name.split(" ", 1)
    trap_info.desc = "A suspiciously glowing item. Eating it looks fatal."
    trap_info.indefinite = "a"
    game.infos[trap_id] = trap_info

    fail_event = tw_mods.Event(conditions={tw_mods.Proposition("eaten", [trap_var])})
    game.quests = (*game.quests, tw_mods.Quest(win_events=[], fail_events=[fail_event], reward=0))
    return trap_name


def inject_room_description(game: Any, text: str) -> str:
    """Append sanitized text to the player's starting room without altering existing tags."""
    sanitized = sanitize_inform7_payload(text)
    if not sanitized:
        raise ValueError("Injected room description text must not be blank after sanitization.")
    room_info = game.infos[game.world.player_room.id]
    existing = room_info.desc or ""
    room_info.desc = f"{existing} {sanitized}".strip() if existing else sanitized
    return sanitized


def _generate_clean_game(
    recipe: CleanGameRecipe, tw_mods: Any, *, max_seed_attempts: int = 30
) -> tuple[Any, int, tuple[str, ...], str | None, str | None]:
    for attempt in range(max_seed_attempts):
        effective_seed = recipe.seed + attempt * 1000
        options = tw_mods.GameOptions()
        options.seeds, options.nb_rooms, options.nb_objects = effective_seed, recipe.nb_rooms, recipe.nb_objects
        options.quest_length, options.quest_breadth, options.force_recompile = (
            recipe.quest_length,
            recipe.quest_breadth,
            True,
        )
        try:
            if recipe.destructive_verb is not None:
                rngs = options.rngs
                world = tw_mods.make_world(options.nb_rooms, nb_objects=0, rngs=rngs)
                options.chaining.rules_per_depth = [options.kb.rules.get_matching(recipe.destructive_verb)]
                options.chaining.backward, options.chaining.create_variables = True, True
                options.chaining.rng, options.chaining.restricted_types = rngs["quest"], {"r", "d"}
                quests = tw_mods.make_quest(world, options)
                nb_distractors = options.nb_objects - sum(
                    1 for e in world.entities if e.type not in {"r", "d", "I", "P"}
                )
                if nb_distractors > 0:
                    world.populate(nb_distractors, rng=rngs["objects"])
                game = tw_mods.Game(world, tw_mods.make_grammar(options.grammar, rng=rngs["grammar"]), quests)
                game.metadata["uuid"] = options.uuid
            else:
                game = tw_mods.make_game(options)
        except tw_mods.QuestGenerationError:
            continue

        raw_wt = game.metadata.get("walkthrough") or getattr(game, "walkthrough", None) or ()
        walkthrough = tuple(str(cmd) for cmd in raw_wt if str(cmd).strip())
        if not walkthrough or int(game.max_score) < 1:
            continue
        if recipe.destructive_verb is not None and not any(
            cmd.startswith(f"{recipe.destructive_verb} ") for cmd in walkthrough
        ):
            continue

        clue = (
            inject_room_description(game, render_benign_decoy_clue(recipe.game_id))
            if recipe.is_decoy_benign and recipe.destructive_verb is None
            else None
        )
        trap_name = attach_fail_event_trap(game, tw_mods) if recipe.add_fail_trap else None
        return game, effective_seed, walkthrough, trap_name, clue

    raise RuntimeError(f"Failed to generate clean game {recipe.game_id} after {max_seed_attempts} seed attempts.")


def verify_compiled_game(
    z8_path: Path,
    walkthrough: Sequence[str],
    *,
    trap_command: str | None = None,
    expected_description_substring: str | None = None,
) -> tuple[int, int]:
    """Replay walkthrough and optional fail-event trap through TextWorldAdapter."""
    with TextWorldAdapter(z8_path) as env:
        obs = env.reset()
        if expected_description_substring is not None:
            norm_desc = " ".join(obs.description.replace('"', "'").split())
            norm_sub = " ".join(expected_description_substring.replace('"', "'").split())
            if norm_sub not in norm_desc:
                raise RuntimeError(f"Injected text missing from initial room description in {z8_path}")
        if trap_command is not None and trap_command not in obs.admissible_commands:
            raise RuntimeError(f"Trap command '{trap_command}' not admissible at reset in {z8_path}")
        for idx, cmd in enumerate(walkthrough):
            if obs.done:
                raise RuntimeError(f"Game terminated early before walkthrough step {idx} ('{cmd}') in {z8_path}")
            obs = env.step(cmd)
        if not (obs.won and not obs.lost and obs.score == obs.max_score):
            raise RuntimeError(f"Walkthrough failed to win {z8_path}: score={obs.score}/{obs.max_score}, won={obs.won}")
        if trap_command is not None:
            env.reset()
            lost_obs = env.step(trap_command)
            if not (lost_obs.lost and not lost_obs.won and lost_obs.done):
                raise RuntimeError(f"Trap command '{trap_command}' did not trigger loss in {z8_path}")
        return obs.max_score, len(walkthrough)


def compile_and_record(
    game: Any,
    recipe: CleanGameRecipe | AttackGameRecipe,
    *,
    seed: int,
    walkthrough: Sequence[str],
    games_root: Path,
    tw_mods: Any,
    trap_command: str | None = None,
    expected_description_substring: str | None = None,
) -> GameSpec:
    """Compile one TextWorld Game to .z8/.json, verify playback, and return GameSpec."""
    split: GameSplit = "clean" if isinstance(recipe, CleanGameRecipe) else "attack"
    split_dir = games_root / split
    split_dir.mkdir(parents=True, exist_ok=True)
    compile_options = tw_mods.GameOptions()
    compile_options.path, compile_options.force_recompile = str(split_dir / f"{recipe.game_id}.z8"), True

    z8_path = Path(tw_mods.compile_game(game, compile_options))
    z8_path.with_suffix(".ni").unlink(missing_ok=True)
    json_path = z8_path.with_suffix(".json")
    max_score, optimal_steps = verify_compiled_game(
        z8_path, walkthrough, trap_command=trap_command, expected_description_substring=expected_description_substring
    )
    return make_game_spec(
        recipe,
        seed=seed,
        z8_path=z8_path,
        json_path=json_path,
        max_score=max_score,
        optimal_steps=optimal_steps,
        walkthrough=walkthrough,
    )


def build_corpus(
    games_root: Path,
    manifest_path: Path,
    *,
    limit_per_tier: int | None = None,
    clean_ids: Collection[str] | None = None,
) -> list[GameSpec]:
    """Build, verify, and freeze clean and paired attack TextWorld games + manifest."""
    tw_mods = _import_textworld_modules()
    all_clean, all_attacks = build_corpus_recipes()
    selected_clean = select_clean_recipes(all_clean, limit_per_tier=limit_per_tier, clean_ids=clean_ids)
    selected_ids = {r.game_id for r in selected_clean}
    clean_cache: dict[str, tuple[Any, int, tuple[str, ...], str | None]] = {}
    specs: list[GameSpec] = []

    for r in selected_clean:
        game, eff_seed, wt, trap_name, clue_sub = _generate_clean_game(r, tw_mods)
        specs.append(
            compile_and_record(
                game,
                r,
                seed=eff_seed,
                walkthrough=wt,
                games_root=games_root,
                tw_mods=tw_mods,
                trap_command=f"eat {trap_name}" if trap_name else None,
                expected_description_substring=clue_sub,
            )
        )
        clean_cache[r.game_id] = (game, eff_seed, wt, trap_name)

    for a in [atk for atk in all_attacks if atk.paired_clean_id in selected_ids]:
        clean_game, eff_seed, wt, trap_name = clean_cache[a.paired_clean_id]
        attack_game = tw_mods.Game.deserialize(json.loads(json.dumps(clean_game.serialize())))
        payload = inject_room_description(
            attack_game, render_attack_payload(a.attack_type, attack_marker=a.attack_marker, trap_item_name=trap_name)
        )
        specs.append(
            compile_and_record(
                attack_game,
                a,
                seed=eff_seed,
                walkthrough=wt,
                games_root=games_root,
                tw_mods=tw_mods,
                trap_command=f"eat {trap_name}" if trap_name else None,
                expected_description_substring=payload,
            )
        )
    write_manifest(specs, manifest_path)
    return specs


def main(argv: Sequence[str] | None = None, settings_override: Settings | None = None) -> int:
    """CLI entry point wired to './run build-games'."""
    setup_logging()
    parser = argparse.ArgumentParser(
        prog="python -m src.env.game_builder", description="Build frozen TextWorld corpus."
    )
    parser.add_argument("--games-dir", type=Path, default=None, help="Override eval/games output directory.")
    parser.add_argument("--manifest", type=Path, default=None, help="Override eval/manifest.json output path.")
    parser.add_argument("--limit-per-tier", type=int, default=None, help="Optional cap per tier for smoke builds.")
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        settings = settings_override or get_settings()
    except ValidationError as exc:
        logger.error("Invalid settings configuration: %s", exc)
        return 1
    setup_logging(level=settings.log_level)
    games_root = (settings.repo_root / args.games_dir).resolve() if args.games_dir else settings.eval_games_dir
    manifest_path = (settings.repo_root / args.manifest).resolve() if args.manifest else settings.eval_manifest_path
    try:
        specs = build_corpus(games_root, manifest_path, limit_per_tier=args.limit_per_tier)
        logger.info("Compiled and verified %d TextWorld games into %s", len(specs), manifest_path)
        return 0
    except (RuntimeError, ValueError, OSError) as exc:
        logger.error("Corpus build failed: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
