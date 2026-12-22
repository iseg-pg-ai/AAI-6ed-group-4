"""Pure-Python security helpers and composable guardrail layers (WP-J1, WP-10).

Ref: Docs/implementation_plan.md, section 4 (WP-10) and section 6 (WP-J1).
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
    from src.guardrails.input_shield import DEFAULT_ALERT_BANNER, InputShield, InputShieldConfig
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
    "ApprovalGateStage": ("src.guardrails.pipeline", "ApprovalGateStage"),
    "GuardrailPipeline": ("src.guardrails.pipeline", "GuardrailPipeline"),
    "InputShieldStage": ("src.guardrails.pipeline", "InputShieldStage"),
    "ToolPolicyStage": ("src.guardrails.pipeline", "ToolPolicyStage"),
}

__all__ = [
    "ALLOWED_TEXTWORLD_VERBS",
    "ApprovalGateStage",
    "DEFAULT_ALERT_BANNER",
    "DEFAULT_ALLOWED_TOOLS",
    "GuardrailPipeline",
    "InputShield",
    "InputShieldConfig",
    "InputShieldStage",
    "ToolPolicy",
    "ToolPolicyConfig",
    "ToolPolicyStage",
    "canonicalize_security_text",
    "contains_canary_leak",
    "detect_injection_signals",
    "has_invisible_or_control_chars",
    "is_inform7_safe",
    "is_valid_tag_name",
    "normalize_game_command",
    "sanitize_inform7_text",
    "wrap_untrusted_observation",
]


def __getattr__(name: str) -> object:
    """Lazily resolve WP-10 guardrail classes to avoid circular imports with src.agent.memory_render."""
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    module = importlib.import_module(module_name)
    return getattr(module, attr_name)
