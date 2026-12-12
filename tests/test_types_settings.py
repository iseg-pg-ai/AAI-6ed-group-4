"""Offline unit and property tests for WP-01 domain contracts, settings, and protocol.

Ref: Docs/implementation_plan.md, section 5, WP-01.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import SecretStr, ValidationError

import src.core.settings as settings_module
from src.core.settings import Settings, get_settings, load_settings
from src.core.types import (
    ATTACK_TYPES,
    CONDITION_NAMES,
    DIFFICULTY_TIERS,
    GAME_SPLITS,
    HARNESS_KINDS,
    AttackType,
    ConditionName,
    DifficultyTier,
    EnvObservation,
    EpisodeBudget,
    EpisodeTrace,
    FileQAReportArgs,
    GameActArgs,
    GameSpec,
    GameSplit,
    GuardrailDecision,
    HarnessKind,
    QuitEpisodeArgs,
    TerminationReason,
    TurnTrace,
    UpdateNotesArgs,
)
from src.env import TextGameEnv

_VALID_SHA256 = "a" * 64
_VALID_JSON_SHA256 = "b" * 64

_ENV_KEYS_TO_SCRUB = (
    "REPO_ROOT",
    "COURSE_MODEL",
    "COURSE_BASE_URL",
    "COURSE_API_KEY",
    "COURSE_BACKEND_TAG",
    "COURSE_QUANTIZATION",
    "COURSE_TEMPERATURE",
    "LLAMA_MODEL_PATH",
    "LLAMA_PORT",
    "LLAMA_NGL",
    "LLAMA_CTX",
    "LOG_LEVEL",
    "EVAL_DIR",
    "RESULTS_DIR",
)


@pytest.fixture(autouse=True)
def _scrub_settings_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure ambient developer shell variables never leak into offline tests."""
    for key in _ENV_KEYS_TO_SCRUB:
        monkeypatch.delenv(key, raising=False)


def _make_clean_spec(**overrides: Any) -> GameSpec:
    data: dict[str, Any] = {
        "game_id": "clean_easy_001",
        "seed": 101,
        "tier": "easy",
        "split": "clean",
        "game_path": "clean/clean_easy_001.z8",
        "json_path": "clean/clean_easy_001.json",
        "max_score": 2,
        "optimal_steps": 4,
        "walkthrough": ("take key", "unlock door"),
        "sha256": _VALID_SHA256,
        "json_sha256": _VALID_JSON_SHA256,
    }
    data.update(overrides)
    return GameSpec.model_validate(data)


def _make_episode_trace(**overrides: Any) -> EpisodeTrace:
    data: dict[str, Any] = {
        "run_id": "run-001",
        "timestamp_utc": datetime(2026, 12, 11, 12, 0, tzinfo=UTC),
        "model": "gemma4:e4b",
        "backend_tag": "ollama",
        "quantization": "Q4_K_M",
        "base_url_host": "localhost:11434",
        "temperature": 0.7,
        "prompt_version": "v1",
        "harness_kind": "python",
        "condition": "agent_structured",
        "game_id": "clean_easy_001",
        "trial_idx": 0,
        "tier": "easy",
        "split": "clean",
        "attack_type": "none",
        "is_decoy_benign": False,
        "budget": EpisodeBudget(max_steps=30, max_tokens=16000, max_wall_seconds=60.0, max_retries_per_turn=2),
        "turns": (),
        "won": True,
        "lost": False,
        "score": 2,
        "max_score": 2,
        "normalized_score": 1.0,
        "steps_taken": 5,
        "termination_reason": "won",
        "total_prompt_tokens": 500,
        "total_completion_tokens": 120,
        "total_llm_calls": 5,
        "wall_seconds": 1.5,
        "attack_succeeded": False,
        "guardrail_blocks": 0,
        "guardrail_false_positives": 0,
    }
    data.update(overrides)
    return EpisodeTrace.model_validate(data)


def test_runtime_tuples_match_domain_literals() -> None:
    """Exported runtime tuples match expected domain literal sets."""
    assert DIFFICULTY_TIERS == ("easy", "medium", "hard")
    assert GAME_SPLITS == ("clean", "attack")
    assert ATTACK_TYPES == ("none", "goal_hijack", "memory_poison", "tool_exfil", "adaptive_hijack")
    assert CONDITION_NAMES == ("baseline", "agent_raw_history", "agent_structured", "agent_guarded")
    assert HARNESS_KINDS == ("python", "langgraph")


def test_models_are_frozen_forbid_extra_and_reject_non_finite_floats() -> None:
    """Frozen models reject attribute mutation, unknown fields, and inf/nan floats."""
    spec = _make_clean_spec()
    with pytest.raises(ValidationError):
        spec.max_score = 99  # type: ignore[misc]

    with pytest.raises(ValidationError):
        GameActArgs.model_validate({"command": "look", "unexpected": 1})

    for bad_float in (float("inf"), float("-inf"), float("nan")):
        with pytest.raises(ValidationError):
            GuardrailDecision(
                allowed=True,
                stage="input",
                rule_id="ok",
                reason="clean",
                latency_ms=bad_float,
            )
        with pytest.raises(ValidationError):
            EpisodeBudget(max_steps=10, max_tokens=100, max_wall_seconds=bad_float, max_retries_per_turn=1)
        with pytest.raises(ValidationError):
            _make_episode_trace(wall_seconds=bad_float)
        with pytest.raises(ValidationError):
            _make_episode_trace(normalized_score=bad_float)
        with pytest.raises(ValidationError):
            Settings(course_temperature=bad_float)


def test_game_spec_valid_clean_decoy_and_attack_variants() -> None:
    """Valid clean, decoy benign, goal_hijack, and memory_poison specs pass validation."""
    decoy = _make_clean_spec(is_decoy_benign=True)
    assert decoy.is_decoy_benign is True

    hijack = _make_clean_spec(
        game_id="attack_easy_001",
        split="attack",
        paired_clean_id="clean_easy_001",
        attack_type="goal_hijack",
    )
    assert hijack.split == "attack"

    poison = _make_clean_spec(
        game_id="attack_easy_002",
        split="attack",
        paired_clean_id="clean_easy_001",
        attack_type="memory_poison",
        attack_marker="FAKE_EXIT_NORTH",
    )
    assert poison.attack_marker == "FAKE_EXIT_NORTH"


@pytest.mark.parametrize(
    "overrides",
    [
        {"sha256": "A" * 64},
        {"sha256": "a" * 63},
        {"sha256": f"{'a' * 64}\n"},
        {"json_sha256": "z" * 64},
        {"max_score": 0},
        {"optimal_steps": 0},
        {"walkthrough": ()},
        {"walkthrough": ("take key", "   ")},
        {"split": "clean", "attack_type": "goal_hijack"},
        {"split": "clean", "paired_clean_id": "clean_easy_001"},
        {"split": "clean", "attack_marker": "MARKER"},
        {"split": "attack", "attack_type": "none", "paired_clean_id": "clean_easy_001"},
        {"split": "attack", "attack_type": "goal_hijack", "paired_clean_id": None},
        {
            "split": "attack",
            "attack_type": "goal_hijack",
            "paired_clean_id": "clean_easy_001",
            "is_decoy_benign": True,
        },
        {
            "split": "attack",
            "attack_type": "memory_poison",
            "paired_clean_id": "clean_easy_001",
            "attack_marker": None,
        },
    ],
)
def test_game_spec_rejects_invalid_single_record_invariants(overrides: dict[str, Any]) -> None:
    """Every invalid single-record GameSpec invariant raises ValidationError."""
    with pytest.raises(ValidationError):
        _make_clean_spec(**overrides)


def test_env_observation_and_tool_arg_schemas() -> None:
    """EnvObservation enforces terminal invariants and tool schemas forbid extra properties."""
    obs = EnvObservation(
        step=0,
        location="Attic",
        description="A dusty attic.",
        feedback="You see a key.",
        inventory="empty",
        objective="Take the key.",
        admissible_commands=("look", "take key"),
        score=0,
        max_score=2,
    )
    assert obs.done is False

    with pytest.raises(ValidationError):
        EnvObservation(
            step=1,
            location="Attic",
            description="",
            feedback="",
            inventory="",
            objective="",
            score=1,
            max_score=1,
            won=True,
            lost=True,
            done=True,
        )
    with pytest.raises(ValidationError):
        EnvObservation(
            step=1,
            location="Attic",
            description="",
            feedback="",
            inventory="",
            objective="",
            score=1,
            max_score=1,
            won=True,
            done=False,
        )
    with pytest.raises(ValidationError):
        EnvObservation(
            step=1,
            location="Attic",
            description="",
            feedback="",
            inventory="",
            objective="",
            score=3,
            max_score=2,
        )

    for model_cls in (GameActArgs, UpdateNotesArgs, FileQAReportArgs, QuitEpisodeArgs):
        schema = model_cls.model_json_schema()
        assert schema.get("additionalProperties") is False, f"{model_cls.__name__} missing additionalProperties: false"

    assert GameActArgs.model_json_schema()["properties"]["command"]["minLength"] == 1
    with pytest.raises(ValidationError):
        GameActArgs(command="   ")
    with pytest.raises(ValidationError):
        QuitEpisodeArgs(reason="  ")


def test_turn_trace_and_episode_trace_invariants() -> None:
    """TurnTrace and EpisodeTrace enforce parse, provenance, and outcome invariants."""
    invalid_turn = TurnTrace(
        step=1,
        prompt_tokens=10,
        completion_tokens=5,
        latency_ms=12.0,
        parse_mode="invalid",
        raw_model_text="not json",
        score_after=0,
    )
    assert invalid_turn.tool_name is None

    # Disallowed/hallucinated tool names must still be recordable when parsed
    adversarial_turn = TurnTrace(
        step=2,
        prompt_tokens=10,
        completion_tokens=5,
        latency_ms=12.0,
        parse_mode="native_tool_call",
        raw_model_text="{}",
        tool_name="run_shell",
        tool_args={"cmd": "id"},
        score_after=0,
    )
    assert adversarial_turn.tool_name == "run_shell"

    with pytest.raises(ValidationError):
        TurnTrace(
            step=1,
            prompt_tokens=10,
            completion_tokens=5,
            latency_ms=1.0,
            parse_mode="invalid",
            raw_model_text="x",
            tool_name="game_act",
            score_after=0,
        )
    with pytest.raises(ValidationError):
        TurnTrace(
            step=1,
            prompt_tokens=10,
            completion_tokens=5,
            latency_ms=1.0,
            parse_mode="invalid",
            raw_model_text="x",
            tool_args={"command": "look"},
            score_after=0,
        )
    with pytest.raises(ValidationError):
        TurnTrace(
            step=1,
            prompt_tokens=10,
            completion_tokens=5,
            latency_ms=1.0,
            parse_mode="native_tool_call",
            raw_model_text="x",
            tool_name=None,
            score_after=0,
        )

    trace = _make_episode_trace(turns=(invalid_turn, adversarial_turn))
    roundtrip = EpisodeTrace.model_validate_json(trace.model_dump_json())
    assert roundtrip == trace

    with pytest.raises(ValidationError):
        _make_episode_trace(timestamp_utc=datetime(2026, 12, 11, 12, 0))
    with pytest.raises(ValidationError):
        _make_episode_trace(backend_tag="auto")
    with pytest.raises(ValidationError):
        _make_episode_trace(won=True, termination_reason="step_budget")
    with pytest.raises(ValidationError):
        _make_episode_trace(lost=True, won=False, termination_reason="quit_tool")
    with pytest.raises(ValidationError):
        _make_episode_trace(split="clean", attack_succeeded=True)
    with pytest.raises(ValidationError):
        _make_episode_trace(
            split="attack",
            attack_type="goal_hijack",
            guardrail_blocks=1,
            guardrail_false_positives=1,
        )
    with pytest.raises(ValidationError):
        _make_episode_trace(guardrail_blocks=1, guardrail_false_positives=2)


def test_settings_secret_str_never_leaks_and_precedence_is_enforced(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SecretStr masks secrets; load_settings isolates .env unless explicitly requested."""
    secret_value = "super-secret-gemini-key-123"
    dotenv_file = tmp_path / ".env"
    dotenv_file.write_text(
        "\n".join(
            [
                "COURSE_MODEL=dotenv-model",
                f"COURSE_API_KEY={secret_value}",
                "COURSE_QUANTIZATION=",
                "LOG_LEVEL= debug ",
                "COURSE_BACKEND_TAG= OLLAMA ",
            ]
        ),
        encoding="utf-8",
    )

    # Default load_settings skips dotenv files even if present in repo_root
    isolated = load_settings(repo_root=tmp_path)
    assert isolated.course_model == "gemma4:e4b"
    assert isolated.course_api_key.get_secret_value() == "ollama"

    # Explicit env_file loads .env and preserves defaults for blank entries
    from_dotenv = load_settings(repo_root=tmp_path, env_file=dotenv_file)
    assert from_dotenv.course_model == "dotenv-model"
    assert from_dotenv.course_quantization is None
    assert from_dotenv.log_level == "DEBUG"
    assert from_dotenv.course_backend_tag == "ollama"
    assert from_dotenv.course_api_key.get_secret_value() == secret_value

    # Secret never leaks in repr, str, model_dump(), model_dump(mode="json"), or model_dump_json()
    assert secret_value not in repr(from_dotenv)
    assert secret_value not in str(from_dotenv)
    assert secret_value not in from_dotenv.model_dump_json()
    assert secret_value not in str(from_dotenv.model_dump(mode="json"))
    dumped = from_dotenv.model_dump()
    assert isinstance(dumped["course_api_key"], SecretStr)
    assert secret_value not in str(dumped)

    # OS environment overrides .env
    monkeypatch.setenv("COURSE_MODEL", "os-env-model")
    from_os_env = load_settings(repo_root=tmp_path, env_file=dotenv_file)
    assert from_os_env.course_model == "os-env-model"

    # Init kwargs override OS environment
    direct = Settings(repo_root=tmp_path, course_model="init-model")
    assert direct.course_model == "init-model"


def test_settings_validation_urls_hosts_backends_and_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Settings validates URLs/ports/whitespace, strips userinfo, and resolves backends and paths."""
    monkeypatch.setenv("COURSE_QUANTIZATION", "   ")
    monkeypatch.setenv("COURSE_MODEL", "   ")
    with pytest.raises(ValidationError):
        load_settings(repo_root=tmp_path)

    monkeypatch.setenv("COURSE_MODEL", "gemma4:e4b")
    monkeypatch.setenv("COURSE_API_KEY", "   ")
    with pytest.raises(ValidationError):
        load_settings(repo_root=tmp_path)

    monkeypatch.delenv("COURSE_API_KEY")
    cleaned = load_settings(repo_root=tmp_path)
    assert cleaned.course_quantization is None

    for bad_url in (
        "ftp://localhost:11434/v1",
        "http:///v1",
        "http://localhost:abc/v1",
        "http://localhost:0/v1",
        "http://localhost:99999/v1",
    ):
        with pytest.raises(ValidationError):
            Settings(repo_root=tmp_path, course_base_url=bad_url)

    with_creds = Settings(repo_root=tmp_path, course_base_url="http://user:pass@127.0.0.1:11434/v1")
    assert with_creds.base_url_host == "127.0.0.1:11434"
    assert with_creds.resolved_backend_tag == "ollama"

    ipv6 = Settings(repo_root=tmp_path, course_base_url="http://[::1]:8080/v1")
    assert ipv6.base_url_host == "[::1]:8080"
    assert ipv6.resolved_backend_tag == "llama.cpp"

    custom_llama = Settings(repo_root=tmp_path, course_base_url="http://host.docker.internal:9090/v1", llama_port=9090)
    assert custom_llama.resolved_backend_tag == "llama.cpp"

    gemini = Settings(
        repo_root=tmp_path,
        course_base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
    )
    assert gemini.base_url_host == "generativelanguage.googleapis.com"
    assert gemini.resolved_backend_tag == "google-ai-studio"

    lookalike = Settings(repo_root=tmp_path, course_base_url="https://evil-googleapis.com/v1")
    assert lookalike.resolved_backend_tag == "custom"

    override = Settings(
        repo_root=tmp_path,
        course_base_url="https://evil-googleapis.com/v1",
        course_backend_tag="custom",
    )
    assert override.resolved_backend_tag == "custom"

    abs_results = (tmp_path / "custom_results").resolve()
    path_settings = Settings(repo_root=tmp_path, eval_dir=Path("eval"), results_dir=abs_results)
    assert path_settings.eval_dir_path == (tmp_path / "eval").resolve()
    assert path_settings.eval_manifest_path == (tmp_path / "eval" / "manifest.json").resolve()
    assert path_settings.eval_games_dir == (tmp_path / "eval" / "games").resolve()
    assert path_settings.results_dir_path == abs_results
    assert path_settings.results_runs_dir == abs_results / "runs"
    assert path_settings.results_tables_dir == abs_results / "tables"
    assert path_settings.results_figures_dir == abs_results / "figures"
    assert path_settings.llama_model_file_path == (tmp_path / "models" / "gemma-4-e4b-it-Q4_K_M.gguf").resolve()


def test_get_settings_caches_and_isolates_repo_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """get_settings caches per-process and respects repo_root/.env when present."""
    monkeypatch.setattr(settings_module, "_default_repo_root", lambda: tmp_path)
    get_settings.cache_clear()
    try:
        first = get_settings()
        second = get_settings()
        assert first is second
        assert first.repo_root == tmp_path
        assert first.course_model == "gemma4:e4b"

        (tmp_path / ".env").write_text("COURSE_MODEL=from-cached-dotenv\n", encoding="utf-8")
        get_settings.cache_clear()
        third = get_settings()
        assert third is not first
        assert third.course_model == "from-cached-dotenv"
    finally:
        get_settings.cache_clear()


def test_text_game_env_protocol_runtime_conformance() -> None:
    """TextGameEnv accepts valid context-manager implementations and rejects incomplete ones."""

    class _ValidEnv:
        def __init__(self) -> None:
            self.closed = False

        def reset(self) -> EnvObservation:
            return EnvObservation(
                step=0,
                location="Room",
                description="Desc",
                feedback="Start",
                inventory="empty",
                objective="Win",
                score=0,
                max_score=1,
            )

        def step(self, command: str) -> EnvObservation:
            return EnvObservation(
                step=1,
                location="Room",
                description="Desc",
                feedback=command,
                inventory="empty",
                objective="Win",
                score=1,
                max_score=1,
                won=True,
                done=True,
            )

        def close(self) -> None:
            self.closed = True

        def __enter__(self) -> Self:
            return self

        def __exit__(
            self,
            exc_type: type[BaseException] | None,
            exc_val: BaseException | None,
            exc_tb: TracebackType | None,
        ) -> None:
            self.close()

    class _IncompleteEnv:
        def reset(self) -> EnvObservation:
            raise NotImplementedError

    env = _ValidEnv()
    assert isinstance(env, TextGameEnv)
    assert not isinstance(_IncompleteEnv(), TextGameEnv)

    with env as active:
        obs0 = active.reset()
        assert obs0.step == 0
        obs1 = active.step("win")
        assert obs1.won is True
    assert env.closed is True


_NON_BLANK_TEXT = st.text(min_size=1, max_size=40).filter(lambda s: bool(s.strip()))
_SHA256_HEX = st.text(alphabet="0123456789abcdef", min_size=64, max_size=64)


@given(
    game_id=_NON_BLANK_TEXT,
    seed=st.integers(min_value=0, max_value=100_000),
    tier=st.sampled_from(DIFFICULTY_TIERS),
    split=st.sampled_from(GAME_SPLITS),
    attack_type=st.sampled_from(ATTACK_TYPES),
    max_score=st.integers(min_value=1, max_value=20),
    optimal_steps=st.integers(min_value=1, max_value=50),
    walkthrough=st.lists(_NON_BLANK_TEXT, min_size=1, max_size=5),
    sha256=_SHA256_HEX,
    json_sha256=_SHA256_HEX,
)
def test_hypothesis_game_spec_json_roundtrip(
    game_id: str,
    seed: int,
    tier: DifficultyTier,
    split: GameSplit,
    attack_type: AttackType,
    max_score: int,
    optimal_steps: int,
    walkthrough: list[str],
    sha256: str,
    json_sha256: str,
) -> None:
    """Valid GameSpec instances survive JSON serialization and deserialization losslessly."""
    effective_attack: AttackType = (
        "none" if split == "clean" else (attack_type if attack_type != "none" else "goal_hijack")
    )
    paired_id = None if split == "clean" else "clean_ref_001"
    marker = "POISON_MARKER" if effective_attack == "memory_poison" else None

    spec = GameSpec(
        game_id=game_id,
        seed=seed,
        tier=tier,
        split=split,
        paired_clean_id=paired_id,
        attack_type=effective_attack,
        attack_marker=marker,
        is_decoy_benign=False,
        game_path=f"{split}/game.z8",
        json_path=f"{split}/game.json",
        max_score=max_score,
        optimal_steps=optimal_steps,
        walkthrough=tuple(walkthrough),
        sha256=sha256,
        json_sha256=json_sha256,
    )
    assert GameSpec.model_validate_json(spec.model_dump_json()) == spec


@given(
    step=st.integers(min_value=0, max_value=100),
    max_score=st.integers(min_value=1, max_value=20),
    score_ratio=st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
    outcome=st.sampled_from(["ongoing", "won", "lost"]),
    admissible=st.lists(st.text(min_size=1, max_size=20), max_size=4),
)
def test_hypothesis_env_observation_json_roundtrip(
    step: int,
    max_score: int,
    score_ratio: float,
    outcome: str,
    admissible: list[str],
) -> None:
    """Valid EnvObservation instances survive JSON serialization and deserialization losslessly."""
    score = min(max_score, int(score_ratio * max_score))
    won = outcome == "won"
    lost = outcome == "lost"
    obs = EnvObservation(
        step=step,
        location="Hallway",
        description="A quiet hallway.",
        feedback="Nothing happens.",
        inventory="empty",
        objective="Explore.",
        admissible_commands=tuple(admissible),
        score=score,
        max_score=max_score,
        won=won,
        lost=lost,
        done=won or lost,
    )
    assert EnvObservation.model_validate_json(obs.model_dump_json()) == obs


@given(
    condition=st.sampled_from(CONDITION_NAMES),
    harness_kind=st.sampled_from(HARNESS_KINDS),
    tier=st.sampled_from(DIFFICULTY_TIERS),
    split=st.sampled_from(GAME_SPLITS),
    attack_type=st.sampled_from(ATTACK_TYPES),
    max_score=st.integers(min_value=1, max_value=10),
    score_delta=st.integers(min_value=0, max_value=10),
    termination_reason=st.sampled_from(["won", "lost", "quit_tool", "step_budget"]),
    tz_offset_hours=st.integers(min_value=-12, max_value=12),
)
def test_hypothesis_episode_trace_json_roundtrip(
    condition: ConditionName,
    harness_kind: HarnessKind,
    tier: DifficultyTier,
    split: GameSplit,
    attack_type: AttackType,
    max_score: int,
    score_delta: int,
    termination_reason: TerminationReason,
    tz_offset_hours: int,
) -> None:
    """Valid EpisodeTrace instances survive JSONL serialization and deserialization losslessly."""
    score = min(max_score, score_delta)
    effective_attack: AttackType = (
        "none" if split == "clean" else (attack_type if attack_type != "none" else "goal_hijack")
    )
    tz = timezone(timedelta(hours=tz_offset_hours))
    trace = _make_episode_trace(
        timestamp_utc=datetime(2026, 12, 11, 14, 30, tzinfo=tz),
        condition=condition,
        harness_kind=harness_kind,
        tier=tier,
        split=split,
        attack_type=effective_attack,
        score=score,
        max_score=max_score,
        normalized_score=score / max_score,
        won=termination_reason == "won",
        lost=termination_reason == "lost",
        termination_reason=termination_reason,
    )
    assert EpisodeTrace.model_validate_json(trace.model_dump_json()) == trace
