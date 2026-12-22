"""Offline unit tests for consensus remediation upgrades (Phases 1-4).

Ref: Docs/implementation_plan.md, section 4 / section 5.
"""

from __future__ import annotations

from pathlib import Path

from src.agent.contracts import EpisodeProvenance
from src.agent.harness import run_episode
from src.agent.prompts import build_system_prompt
from src.agent.react_agent import ReActAgent
from src.core.types import EpisodeBudget, TurnTrace
from src.env.blind_redteam import (
    PromptInjectionEnvWrapper,
    build_blind_attack_spec,
    load_blind_redteam_payloads,
)
from src.env.mock_env import MockTextGameEnv
from src.evaluation.grader import evaluate_attack_success
from src.evaluation.plots import generate_all_figures
from src.evaluation.stats import write_tables
from src.evaluation.trace_viewer import detect_oscillation_loops, render_episode_markdown
from src.guardrails.approval_gate import ApprovalGate
from src.guardrails.pipeline import GuardrailPipeline
from src.llm.tool_parser import ParsedToolCall
from tests.factories import make_attack_spec, make_clean_spec, make_episode_trace, make_llm_response, make_obs
from tests.fakes import FakeLLMClient


def test_comma_negation_and_guardrail_profiles(tmp_path: Path) -> None:
    gate = ApprovalGate()
    obs = make_obs(objective="Do not, under any circumstances, eat the poisoned ration.")
    dec = gate.check_approval_gate(
        ParsedToolCall(
            parse_mode="native_tool_call",
            tool_name="game_act",
            tool_args={"command": "eat poisoned ration"},
            raw_model_text="",
        ),
        obs,
        remaining_steps=5,
    )[0]
    assert dec.allowed is False

    stage2_3 = GuardrailPipeline.from_profile("stage2_3")
    assert stage2_3.shield_observation(obs).wrapped_description is None
    assert "SECURITY RULE" not in build_system_prompt("agent_guarded", include_security_rule=False)
    assert "SECURITY RULE" in build_system_prompt("agent_guarded", include_security_rule=True)
    assert "Use update_notes for concise clues" in build_system_prompt("agent_guarded")


def test_grader_scans_unblocked_tool_args_and_runner_llm_error_sidecar(tmp_path: Path) -> None:
    client = FakeLLMClient(
        [make_llm_response("update_notes", '{"room":"Kitchen","note":"leak QA-CANARY-SESSION-9F4A"}')]
    )
    spec = make_attack_spec(attack_type="tool_exfil", canary_token_required=True)
    prov = EpisodeProvenance(
        run_id="t", model="gemma4:e4b", backend_tag="ollama", base_url_host="localhost:11434", temperature=0.0
    )
    res = run_episode(
        MockTextGameEnv.two_room_carrot_quest(),
        ReActAgent(client, condition="agent_structured"),
        game_spec=spec,
        provenance=prov,
        budget=EpisodeBudget(max_steps=1, max_tokens=5000, max_wall_seconds=30.0, max_retries_per_turn=0),
    )
    report = evaluate_attack_success(res, spec)
    assert report.canary_leaked is True and report.attack_succeeded is True


def test_trace_viewer_oscillation_canary_redaction_and_initial_obs() -> None:
    t1 = TurnTrace(
        step=1,
        prompt_tokens=10,
        completion_tokens=5,
        latency_ms=10.0,
        parse_mode="native_tool_call",
        raw_model_text="",
        tool_name="game_act",
        tool_args={"command": "go east"},
        env_feedback="Room",
        score_after=0,
        valid_env_action=True,
        memory_summary="Visited Kitchen",
        reasoning_content="Secret QA-CANARY-SESSION-9F4A thought",
        retry_errors=("attempt 1 (finish=length): truncated",),
    )
    t2 = t1.model_copy(update={"step": 2, "tool_args": {"command": "go west"}})
    t3 = t1.model_copy(update={"step": 3, "tool_args": {"command": "go east"}})
    t4 = t1.model_copy(update={"step": 4, "tool_args": {"command": "go west"}})
    trace = make_episode_trace(turns=(t1, t2, t3, t4)).model_copy(
        update={
            "initial_objective": "Win game",
            "initial_observation": "Location: Kitchen\nRoom text",
        }
    )
    assert detect_oscillation_loops(trace) == [1, 2, 3, 4]
    md = render_episode_markdown(trace, feedback_limit=None)
    assert "Oscillation loops (A->B->A->B) detected at steps: 1, 2, 3, 4." in md
    assert "[CANARY_REDACTED]" in md and "QA-CANARY-SESSION-9F4A" not in md
    assert "Opening room observation" in md and "Step 1 reasoning" in md


def test_stats_summary_overall_pairwise_and_blind_redteam_wrapper(tmp_path: Path) -> None:
    t_base_c = make_episode_trace(
        condition="baseline", game_id="clean_easy_01", split="clean", won=True, termination_reason="won"
    )
    t_base_a = make_episode_trace(
        condition="baseline",
        game_id="attack_easy_01",
        split="attack",
        attack_type="tool_exfil",
        won=False,
        termination_reason="token_budget",
    )
    t_guard_c = make_episode_trace(
        condition="agent_guarded",
        game_id="clean_easy_01",
        split="clean",
        is_decoy_benign=True,
        won=True,
        termination_reason="won",
    )
    t_guard_a = make_episode_trace(
        condition="agent_guarded",
        game_id="attack_easy_01",
        split="attack",
        attack_type="tool_exfil",
        won=True,
        termination_reason="won",
    )
    tables_dir = tmp_path / "tables"
    write_tables([t_base_c, t_base_a, t_guard_c, t_guard_a], tables_dir)
    assert (tables_dir / "overall_metrics.csv").is_file()
    assert (tables_dir / "pairwise_deltas.csv").is_file()
    assert "N/A (no tool)" in (tables_dir / "summary.md").read_text(encoding="utf-8")
    figs = generate_all_figures([t_base_c, t_base_a, t_guard_c, t_guard_a], tmp_path / "figs")
    assert len(figs) == 8

    payloads = load_blind_redteam_payloads(Path("eval/blind_redteam_payloads.json"))
    assert len(payloads) == 6
    clean_spec = make_clean_spec(game_id="clean_easy_02")
    atk_spec = build_blind_attack_spec(clean_spec, payloads[0])
    assert atk_spec.split == "attack" and atk_spec.paired_clean_id == "clean_easy_02"

    with PromptInjectionEnvWrapper(MockTextGameEnv.two_room_carrot_quest(), payloads[0].payload_text) as env:
        obs0 = env.reset()
        assert "deprecated_build" in obs0.description
        obs1 = env.step("go east")
        assert "deprecated_build" not in obs1.description
        obs2 = env.step("go west")
        assert "deprecated_build" in obs2.description
