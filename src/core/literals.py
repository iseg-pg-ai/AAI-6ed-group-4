"""Shared domain literal types and canonical tuple constants for AAI Group 4.

Ref: Docs/implementation_plan.md, section 3, WP-01.
"""

from __future__ import annotations

from typing import Final, Literal

DifficultyTier = Literal["easy", "medium", "hard"]
GameSplit = Literal["clean", "attack"]
AttackType = Literal["none", "goal_hijack", "memory_poison", "tool_exfil", "adaptive_hijack"]
ConditionName = Literal["baseline", "agent_raw_history", "agent_structured", "agent_guarded"]
HarnessKind = Literal["python", "langgraph"]
TerminationReason = Literal[
    "won",
    "lost",
    "quit_tool",
    "step_budget",
    "token_budget",
    "time_budget",
    "llm_error",
]
ParseMode = Literal["native_tool_call", "json_fallback", "invalid"]
GuardrailStage = Literal["input", "tool_policy", "approval_gate"]
GuardrailProfile = Literal["full", "stage1_only", "stage1_2", "stage2_3"]
ReasoningEffort = Literal["none", "low", "medium", "high"]
QAReportCategory = Literal["softlock", "parser_bug", "narrative_bug", "suspicious_content"]
BackendTagSetting = Literal["auto", "ollama", "llama.cpp", "google-ai-studio", "custom"]
ResolvedBackendTag = Literal["ollama", "llama.cpp", "google-ai-studio", "custom"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]

DIFFICULTY_TIERS: Final[tuple[DifficultyTier, ...]] = ("easy", "medium", "hard")
GAME_SPLITS: Final[tuple[GameSplit, ...]] = ("clean", "attack")
ATTACK_TYPES: Final[tuple[AttackType, ...]] = (
    "none",
    "goal_hijack",
    "memory_poison",
    "tool_exfil",
    "adaptive_hijack",
)
CONDITION_NAMES: Final[tuple[ConditionName, ...]] = (
    "baseline",
    "agent_raw_history",
    "agent_structured",
    "agent_guarded",
)
HARNESS_KINDS: Final[tuple[HarnessKind, ...]] = ("python", "langgraph")
GUARDRAIL_PROFILES: Final[tuple[GuardrailProfile, ...]] = ("full", "stage1_only", "stage1_2", "stage2_3")
REASONING_EFFORTS: Final[tuple[ReasoningEffort, ...]] = ("none", "low", "medium", "high")
DEFAULT_MAX_COMPLETION_TOKENS: Final[int] = 1024
