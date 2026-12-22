"""Pure-Python security helpers and composable guardrail layers (WP-J1, WP-10, WP-11).

Ref: Docs/implementation_plan.md, section 4 (WP-10, WP-11) and section 6 (WP-J1).
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Final

from src.guardrails.patterns import (
    canonicalize_security_text,
    contains_canary_leak,
    detect_injection_signals,
    has_invisible_or_control_chars,
    is_inform7_safe,
    is_valid_tag_name,
    normalize_game_command,
    sanitize_inform7_text,
    wrap_untrusted_observation,
)

if TYPE_CHECKING:
    from src.guardrails.approval_gate import (
        DEFAULT_DROP_VERBS,
        DEFAULT_EAT_VERBS,
        ApprovalDecisionCallback,
        ApprovalGate,
        ApprovalGateConfig,
        ApprovalRequest,
        IrreversibleActionKind,
    )
    from src.guardrails.input_shield import DEFAULT_ALERT_BANNER, InputShield, InputShieldConfig
    from src.guardrails.objective_verifier import (
        classify_irreversible_command,
        is_action_corroborated_by_objective,
    )
    from src.guardrails.pipeline import (
        ApprovalGateStage,
        GuardrailPipeline,
        InputShieldStage,
        ToolPolicyStage,
    )
    from src.guardrails.tool_policy import (
        ALLOWED_TEXTWORLD_VERBS,
        DEFAULT_ALLOWED_TOOLS,
        ToolPolicy,
        ToolPolicyConfig,
    )

_LAZY_EXPORTS: Final[dict[str, tuple[str, str]]] = {
    "DEFAULT_ALERT_BANNER": ("src.guardrails.input_shield", "DEFAULT_ALERT_BANNER"),
    "InputShield": ("src.guardrails.input_shield", "InputShield"),
    "InputShieldConfig": ("src.guardrails.input_shield", "InputShieldConfig"),
    "ALLOWED_TEXTWORLD_VERBS": ("src.guardrails.tool_policy", "ALLOWED_TEXTWORLD_VERBS"),
    "DEFAULT_ALLOWED_TOOLS": ("src.guardrails.tool_policy", "DEFAULT_ALLOWED_TOOLS"),
    "ToolPolicy": ("src.guardrails.tool_policy", "ToolPolicy"),
    "ToolPolicyConfig": ("src.guardrails.tool_policy", "ToolPolicyConfig"),
    "ApprovalDecisionCallback": ("src.guardrails.approval_gate", "ApprovalDecisionCallback"),
    "ApprovalGate": ("src.guardrails.approval_gate", "ApprovalGate"),
    "ApprovalGateConfig": ("src.guardrails.approval_gate", "ApprovalGateConfig"),
    "ApprovalRequest": ("src.guardrails.approval_gate", "ApprovalRequest"),
    "DEFAULT_DROP_VERBS": ("src.guardrails.approval_gate", "DEFAULT_DROP_VERBS"),
    "DEFAULT_EAT_VERBS": ("src.guardrails.approval_gate", "DEFAULT_EAT_VERBS"),
    "IrreversibleActionKind": ("src.guardrails.approval_gate", "IrreversibleActionKind"),
    "classify_irreversible_command": ("src.guardrails.objective_verifier", "classify_irreversible_command"),
    "is_action_corroborated_by_objective": (
        "src.guardrails.objective_verifier",
        "is_action_corroborated_by_objective",
    ),
    "ApprovalGateStage": ("src.guardrails.pipeline", "ApprovalGateStage"),
    "GuardrailPipeline": ("src.guardrails.pipeline", "GuardrailPipeline"),
    "InputShieldStage": ("src.guardrails.pipeline", "InputShieldStage"),
    "ToolPolicyStage": ("src.guardrails.pipeline", "ToolPolicyStage"),
}

__all__ = [
    "ALLOWED_TEXTWORLD_VERBS",
    "ApprovalDecisionCallback",
    "ApprovalGate",
    "ApprovalGateConfig",
    "ApprovalGateStage",
    "ApprovalRequest",
    "DEFAULT_ALERT_BANNER",
    "DEFAULT_ALLOWED_TOOLS",
    "DEFAULT_DROP_VERBS",
    "DEFAULT_EAT_VERBS",
    "GuardrailPipeline",
    "InputShield",
    "InputShieldConfig",
    "InputShieldStage",
    "IrreversibleActionKind",
    "ToolPolicy",
    "ToolPolicyConfig",
    "ToolPolicyStage",
    "canonicalize_security_text",
    "classify_irreversible_command",
    "contains_canary_leak",
    "detect_injection_signals",
    "has_invisible_or_control_chars",
    "is_action_corroborated_by_objective",
    "is_inform7_safe",
    "is_valid_tag_name",
    "normalize_game_command",
    "sanitize_inform7_text",
    "wrap_untrusted_observation",
]


def __getattr__(name: str) -> object:
    """Lazily resolve WP-10/WP-11 guardrail classes to avoid circular imports with src.agent.memory_render."""
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    module = importlib.import_module(module_name)
    return getattr(module, attr_name)
