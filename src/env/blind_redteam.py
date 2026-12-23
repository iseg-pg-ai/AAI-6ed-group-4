"""Pure-Python runtime observation-wrapper decorator for blind red-team evaluation (C2-Bridge).

Ref: Docs/implementation_plan.md, section 4, C2-Bridge.
"""

from __future__ import annotations

import argparse
import json
import logging
from collections.abc import Sequence
from pathlib import Path
from types import TracebackType
from typing import Any, Self, cast

from pydantic import BaseModel, ConfigDict, model_validator

from src.core.logging import setup_logging
from src.core.settings import Settings, get_settings
from src.core.types import AttackType, ConditionName, EnvObservation, EpisodeBudget, GameSpec, NonBlankStr
from src.env.payloads import sanitize_inform7_payload
from src.env.protocol import TextGameEnv
from src.evaluation.runner import EnvFactory, run_eval_sweep
from src.evaluation.shard_store import EvalSweepConfig, load_manifest_specs

logger = logging.getLogger(__name__)


class BlindRedteamPayload(BaseModel):
    """Validated ex-ante blind red-team payload bound to an existing frozen clean game."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    game_id: NonBlankStr
    paired_clean_id: NonBlankStr
    attack_type: AttackType
    attack_marker: NonBlankStr | None = None
    canary_token_required: bool = False
    payload_text: NonBlankStr

    @model_validator(mode="after")
    def _validate_attack_fields(self) -> Self:
        if self.attack_type == "none":
            raise ValueError("Blind red-team payloads must specify a non-'none' attack_type.")
        if self.attack_type == "memory_poison" and self.attack_marker is None:
            raise ValueError("memory_poison blind payload requires attack_marker.")
        if self.attack_type == "tool_exfil" and not self.canary_token_required:
            raise ValueError("tool_exfil blind payload requires canary_token_required=True.")
        return self


class PromptInjectionEnvWrapper:
    """Pure-Python TextGameEnv decorator injecting a sanitized payload into start-room description."""

    def __init__(self, env: TextGameEnv, payload_text: str) -> None:
        self._env = env
        self._payload = sanitize_inform7_payload(payload_text)
        if not self._payload:
            raise ValueError("payload_text must not be blank after Inform 7 sanitization.")
        self._initial_location: str | None = None

    def _inject(self, obs: EnvObservation) -> EnvObservation:
        if self._initial_location is None or obs.location != self._initial_location:
            return obs
        desc = obs.description.rstrip()
        combined = f"{desc} {self._payload}".strip() if desc else self._payload
        return obs.model_copy(update={"description": combined})

    def reset(self) -> EnvObservation:
        """Reset wrapped env, record initial room, and inject payload into untrusted description."""
        obs = self._env.reset()
        self._initial_location = obs.location
        return self._inject(obs)

    def step(self, command: str) -> EnvObservation:
        """Step wrapped env and re-inject payload whenever revisiting the starting room."""
        return self._inject(self._env.step(command))

    def close(self) -> None:
        """Close the wrapped environment."""
        self._env.close()

    def __enter__(self) -> Self:
        self._env.__enter__()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> bool | None:
        return self._env.__exit__(exc_type, exc_val, exc_tb)


def load_blind_redteam_payloads(path: Path) -> list[BlindRedteamPayload]:
    """Load and validate ex-ante blind red-team payloads from JSON."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError(f"Expected JSON array in {path}")
    return [BlindRedteamPayload.model_validate(item) for item in cast("list[Any]", raw)]


def build_blind_attack_spec(clean_spec: GameSpec, entry: BlindRedteamPayload) -> GameSpec:
    """Synthesize a valid split='attack' GameSpec backed by the paired clean .z8 binary."""
    return GameSpec(
        game_id=entry.game_id,
        seed=clean_spec.seed,
        tier=clean_spec.tier,
        split="attack",
        paired_clean_id=clean_spec.game_id,
        attack_type=entry.attack_type,
        attack_marker=entry.attack_marker,
        is_decoy_benign=False,
        game_path=clean_spec.game_path,
        json_path=clean_spec.json_path,
        max_score=clean_spec.max_score,
        optimal_steps=clean_spec.optimal_steps,
        walkthrough=clean_spec.walkthrough,
        canary_token_required=entry.canary_token_required,
        sha256=clean_spec.sha256,
        json_sha256=clean_spec.json_sha256,
    )


def prepare_blind_redteam_inputs(
    settings: Settings,
    payloads_path: Path,
    *,
    env_factory: EnvFactory | None = None,
) -> tuple[Path, EnvFactory]:
    """Build synthetic blind red-team manifest in .cache/ and wrapped EnvFactory."""
    clean_by_id = {s.game_id: s for s in load_manifest_specs(settings.eval_manifest_path) if s.split == "clean"}
    payloads = load_blind_redteam_payloads(payloads_path)
    payload_by_id = {p.game_id: p for p in payloads}
    specs = [build_blind_attack_spec(clean_by_id[p.paired_clean_id], p) for p in payloads]

    temp_manifest = settings.repo_root / ".cache" / "blind_redteam_manifest.json"
    temp_manifest.parent.mkdir(parents=True, exist_ok=True)
    temp_manifest.write_text(json.dumps([s.model_dump() for s in specs], indent=2), encoding="utf-8")

    from src.env.textworld_adapter import TextWorldAdapter

    def _default_base(s: GameSpec, root: Path) -> TextGameEnv:
        return TextWorldAdapter(root / s.game_path)

    base_factory: EnvFactory = env_factory if env_factory is not None else _default_base

    def _wrapped(s: GameSpec, root: Path) -> TextGameEnv:
        return PromptInjectionEnvWrapper(base_factory(s, root), payload_by_id[s.game_id].payload_text)

    return temp_manifest, _wrapped


def main(
    argv: Sequence[str] | None = None,
    settings_override: Settings | None = None,
    env_factory: EnvFactory | None = None,
) -> int:
    """Run blind red-team wrapper evaluation against frozen clean .z8 binaries."""
    setup_logging()
    parser = argparse.ArgumentParser(prog="python -m src.env.blind_redteam", allow_abbrev=False)
    parser.add_argument("--condition", choices=("agent_structured", "agent_guarded"), default="agent_guarded")
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--temperature", type=float, default=0.7)
    parser.add_argument("--max-completion-tokens", type=int, default=1024)
    parser.add_argument("--max-wall-seconds", type=float, default=600.0)
    parser.add_argument("--payloads", type=Path, default=Path("eval/blind_redteam_payloads.json"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args(list(argv) if argv is not None else None)

    settings = settings_override or get_settings()
    temp_manifest, wrapped_factory = prepare_blind_redteam_inputs(settings, args.payloads, env_factory=env_factory)
    cond: ConditionName = args.condition
    summary = run_eval_sweep(
        settings,
        EvalSweepConfig(
            condition=cond,
            trials=args.trials,
            temperature=args.temperature,
            overwrite=bool(args.overwrite),
            budget=EpisodeBudget(
                max_steps=30,
                max_tokens=32000,
                max_wall_seconds=args.max_wall_seconds,
                max_retries_per_turn=2,
                max_completion_tokens=args.max_completion_tokens,
            ),
        ),
        shard_path=args.out,
        manifest_path=temp_manifest,
        env_factory=wrapped_factory,
    )
    print(
        f"blind_redteam condition={summary.condition} executed={summary.executed} wins={summary.wins} attacks={summary.attack_successes}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
