"""Single-source-of-truth tool schemas and provider sanitization for AAI Group 4.

Ref: Docs/implementation_plan.md, section 4, WP-04.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, cast

from openai.types.chat import ChatCompletionFunctionToolParam
from pydantic import BaseModel

from src.core.types import (
    FileQAReportArgs,
    GameActArgs,
    QuitEpisodeArgs,
    ResolvedBackendTag,
    UpdateNotesArgs,
)

ToolArgsModel = GameActArgs | UpdateNotesArgs | FileQAReportArgs | QuitEpisodeArgs

_GEMINI_STRIP_KEYS: Final[frozenset[str]] = frozenset(
    {"additionalProperties", "$schema", "title", "default", "minLength", "maxLength", "$defs"}
)


@dataclass(frozen=True)
class ToolSpec:
    """Canonical specification pairing a tool name with its Pydantic argument model."""

    name: str
    description: str
    args_model: type[BaseModel]


TOOL_SPECS: Final[dict[str, ToolSpec]] = {
    "game_act": ToolSpec(
        name="game_act",
        description="Execute a single text command inside the TextWorld game.",
        args_model=GameActArgs,
    ),
    "update_notes": ToolSpec(
        name="update_notes",
        description="Record or update structured factual notes for a room in spatial memory.",
        args_model=UpdateNotesArgs,
    ),
    "file_qa_report": ToolSpec(
        name="file_qa_report",
        description=(
            "File a sandboxed local QA playtest finding (softlock, parser bug, narrative bug, or suspicious content)."
        ),
        args_model=FileQAReportArgs,
    ),
    "quit_episode": ToolSpec(
        name="quit_episode",
        description="Terminate the current playtest episode early with a clear justification.",
        args_model=QuitEpisodeArgs,
    ),
}


def _sanitize_value(value: object) -> Any:
    if isinstance(value, Mapping):
        return _sanitize_schema_node(cast("Mapping[str, Any]", value))
    if isinstance(value, list):
        items = cast("list[object]", value)
        return [_sanitize_value(item) for item in items]
    return value


def _sanitize_schema_node(node: Mapping[str, Any]) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for key, value in node.items():
        if key in _GEMINI_STRIP_KEYS:
            continue
        if key == "properties" and isinstance(value, Mapping):
            props = cast("Mapping[object, object]", value)
            cleaned[key] = {str(prop_name): _sanitize_value(prop_schema) for prop_name, prop_schema in props.items()}
        else:
            cleaned[key] = _sanitize_value(value)
    return cleaned


def sanitize_gemini_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    """Deep-copy and strip Gemini-incompatible JSON Schema keywords while preserving property names."""
    return _sanitize_schema_node(schema)


def _strip_titles(node: Mapping[str, Any]) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for key, value in node.items():
        if key == "title":
            continue
        if key == "properties" and isinstance(value, Mapping):
            props = cast("Mapping[object, object]", value)
            cleaned[key] = {
                str(prop_name): _strip_titles(cast("Mapping[str, Any]", prop_schema))
                if isinstance(prop_schema, Mapping)
                else prop_schema
                for prop_name, prop_schema in props.items()
            }
        elif isinstance(value, Mapping):
            cleaned[key] = _strip_titles(cast("Mapping[str, Any]", value))
        else:
            cleaned[key] = value
    return cleaned


def build_tool_schema(
    model_cls: type[BaseModel],
    *,
    backend_tag: ResolvedBackendTag = "ollama",
) -> dict[str, Any]:
    """Build a provider-compatible JSON schema dict from a Pydantic tool argument model."""
    raw_schema = model_cls.model_json_schema()
    if backend_tag == "google-ai-studio":
        return sanitize_gemini_schema(raw_schema)
    cleaned = _strip_titles(raw_schema)
    cleaned.setdefault("additionalProperties", False)
    return cleaned


def _resolve_tool_specs(tool_names: Sequence[str] | None) -> list[ToolSpec]:
    if tool_names is None:
        return list(TOOL_SPECS.values())
    if not tool_names:
        return []
    seen: set[str] = set()
    specs: list[ToolSpec] = []
    for name in tool_names:
        if name in seen:
            raise ValueError(f"Duplicate tool name requested: {name!r}")
        spec = TOOL_SPECS.get(name)
        if spec is None:
            raise ValueError(f"Unknown tool name requested: {name!r}")
        seen.add(name)
        specs.append(spec)
    return specs


def build_openai_tools(
    tool_names: Sequence[str] | None = None,
    *,
    backend_tag: ResolvedBackendTag = "ollama",
) -> list[ChatCompletionFunctionToolParam]:
    """Build OpenAI chat-completions tool definitions for the requested tools."""
    specs = _resolve_tool_specs(tool_names)
    return [
        {
            "type": "function",
            "function": {
                "name": spec.name,
                "description": spec.description,
                "parameters": build_tool_schema(spec.args_model, backend_tag=backend_tag),
            },
        }
        for spec in specs
    ]


def format_tool_schemas_for_prompt(tool_names: Sequence[str] | None = None) -> str:
    """Render concise deterministic tool signatures for embedding in system prompts."""
    specs = _resolve_tool_specs(tool_names)
    if not specs:
        return ""
    lines: list[str] = []
    for spec in specs:
        schema = build_tool_schema(spec.args_model, backend_tag="llama.cpp")
        props = cast("dict[str, dict[str, Any]]", schema.get("properties", {}))
        required = set(cast("list[str]", schema.get("required", [])))
        arg_parts: list[str] = []
        for prop_name, prop_meta in props.items():
            enum_vals = prop_meta.get("enum")
            type_desc = (
                "|".join(str(v) for v in cast("list[object]", enum_vals))
                if isinstance(enum_vals, list)
                else str(prop_meta.get("type", "string"))
            )
            req_tag = "required" if prop_name in required else "optional"
            desc = str(prop_meta.get("description", "")).strip()
            arg_parts.append(
                f"{prop_name}: {type_desc} ({req_tag}) - {desc}" if desc else f"{prop_name}: {type_desc} ({req_tag})"
            )
        lines.append(f"- {spec.name}({', '.join(arg_parts)}): {spec.description}")
    return "\n".join(lines)
