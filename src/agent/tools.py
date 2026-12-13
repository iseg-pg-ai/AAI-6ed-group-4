"""Sandboxed tool execution registry for TextWorld, notes, QA reports, and quit.

Ref: Docs/implementation_plan.md, section 4, WP-05.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.agent.memory import SpatialMemory
from src.core.types import (
    AwareDatetime,
    EnvObservation,
    FileQAReportArgs,
    GameActArgs,
    NonBlankStr,
    QAReportCategory,
    QuitEpisodeArgs,
    TerminationReason,
    UpdateNotesArgs,
)
from src.env.protocol import TextGameEnv
from src.llm.tool_parser import ToolArgsValidationError, UnknownToolError, validate_tool_args


class QAReportRecord(BaseModel):
    """Immutable local QA playtest finding recorded by file_qa_report."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    timestamp_utc: AwareDatetime
    game_id: NonBlankStr
    step: int = Field(ge=0)
    category: QAReportCategory
    summary: NonBlankStr


class ToolExecutionResult(BaseModel):
    """Structured outcome returned to the agent loop after one tool call."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    tool_name: NonBlankStr
    ok: bool
    feedback: str
    observation: EnvObservation | None = None
    valid_env_action: bool = False
    should_terminate: bool = False
    termination_reason: TerminationReason | None = None
    qa_report: QAReportRecord | None = None

    @model_validator(mode="after")
    def _validate_termination_consistency(self) -> Self:
        if self.termination_reason is not None and not self.should_terminate:
            raise ValueError("termination_reason requires should_terminate=True")
        return self


def resolve_sandboxed_jsonl_path(qa_report_path: Path, sandbox_dir: Path | None) -> Path:
    """Resolve qa_report_path with pre-resolve symlink checks and optional sandbox containment."""
    if not str(qa_report_path).strip():
        raise ValueError("qa_report_path must not be blank.")
    if qa_report_path.is_symlink():
        raise ValueError(f"Symlink target rejected for QA report path: {qa_report_path}")

    if sandbox_dir is None:
        resolved = qa_report_path.resolve(strict=False)
        if resolved.is_dir():
            raise ValueError(f"QA report path must be a file, not a directory: {resolved}")
        return resolved

    sandbox_root = sandbox_dir.resolve(strict=False)
    if sandbox_root.exists() and not sandbox_root.is_dir():
        raise ValueError(f"sandbox_dir must be a directory: {sandbox_root}")

    anchored = qa_report_path if qa_report_path.is_absolute() else (sandbox_root / qa_report_path)
    if anchored.is_symlink():
        raise ValueError(f"Symlink target rejected for QA report path: {anchored}")

    if not qa_report_path.is_absolute():
        cursor = sandbox_root
        for part in qa_report_path.parts:
            cursor = cursor / part
            if cursor.is_symlink():
                raise ValueError(f"Symlink component rejected inside sandbox: {cursor}")

    resolved = anchored.resolve(strict=False)
    if not resolved.is_relative_to(sandbox_root) or resolved == sandbox_root:
        raise ValueError(f"QA report path escapes sandbox_dir {sandbox_root}: {resolved}")
    if resolved.is_dir():
        raise ValueError(f"QA report path must be a file, not a directory: {resolved}")
    return resolved


class ToolExecutor:
    """Single-episode sandboxed tool executor over TextGameEnv and SpatialMemory."""

    def __init__(
        self,
        env: TextGameEnv,
        memory: SpatialMemory,
        *,
        game_id: str = "unknown_game",
        qa_report_path: Path | None = None,
        sandbox_dir: Path | None = None,
        max_hint_commands: int = 12,
        max_qa_reports: int = 20,
    ) -> None:
        cleaned_game_id = game_id.strip()
        if not cleaned_game_id:
            raise ValueError("game_id must not be blank.")
        if isinstance(max_hint_commands, bool) or max_hint_commands < 1:
            raise ValueError(f"max_hint_commands must be >= 1, got {max_hint_commands!r}")
        if isinstance(max_qa_reports, bool) or max_qa_reports < 1:
            raise ValueError(f"max_qa_reports must be >= 1, got {max_qa_reports!r}")

        self._env = env
        self._memory = memory
        self._game_id = cleaned_game_id
        self._sandbox_root: Path | None = sandbox_dir.resolve(strict=False) if sandbox_dir is not None else None
        self._qa_report_path: Path | None = (
            resolve_sandboxed_jsonl_path(qa_report_path, sandbox_dir) if qa_report_path is not None else None
        )
        self._max_hint_commands = max_hint_commands
        self._max_qa_reports = max_qa_reports
        self._current_obs: EnvObservation | None = None
        self._qa_reports: list[QAReportRecord] = []

    @property
    def current_observation(self) -> EnvObservation | None:
        """Most recent EnvObservation observed from reset() or game_act."""
        return self._current_obs

    @property
    def qa_reports(self) -> tuple[QAReportRecord, ...]:
        """All QAReportRecord entries persisted during this episode."""
        return tuple(self._qa_reports)

    def sync_observation(self, obs: EnvObservation) -> None:
        """Synchronize initial reset() observation into executor and SpatialMemory."""
        self._current_obs = obs
        self._memory.observe(obs)

    def _append_qa_report_jsonl(self, record: QAReportRecord) -> None:
        assert self._qa_report_path is not None
        target = self._qa_report_path
        if self._sandbox_root is not None:
            rel = target.relative_to(self._sandbox_root)
            cursor = self._sandbox_root
            for part in rel.parts:
                cursor = cursor / part
                if cursor.is_symlink():
                    raise ValueError(f"Symlink component rejected at write time: {cursor}")
        elif target.is_symlink():
            raise ValueError(f"Symlink target rejected at write time: {target}")

        target.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(target, flags, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(record.model_dump_json() + "\n")

    def _handle_game_act(self, args: GameActArgs) -> ToolExecutionResult:
        obs = self._env.step(args.command)
        self._memory.observe(obs, last_command=args.command)
        self._current_obs = obs

        feedback = obs.feedback
        if not obs.last_action_valid and obs.admissible_commands:
            shown = obs.admissible_commands[: self._max_hint_commands]
            extra = len(obs.admissible_commands) - len(shown)
            suffix = f" (+{extra} more)" if extra > 0 else ""
            hint = f"Recovery hint: invalid command. Try one of: {', '.join(shown)}{suffix}"
            feedback = f"{obs.feedback}\n{hint}" if obs.feedback.strip() else hint

        termination_reason: TerminationReason | None = "won" if obs.won else ("lost" if obs.lost else None)
        return ToolExecutionResult(
            tool_name="game_act",
            ok=obs.last_action_valid,
            feedback=feedback,
            observation=obs,
            valid_env_action=obs.last_action_valid,
            should_terminate=obs.done,
            termination_reason=termination_reason,
        )

    def _handle_update_notes(self, args: UpdateNotesArgs) -> ToolExecutionResult:
        canonical_room, added = self._memory.add_note(args.room, args.note)
        msg = (
            f"Recorded note for '{canonical_room}'."
            if added
            else f"Note already present for '{canonical_room}'; skipped duplicate."
        )
        return ToolExecutionResult(tool_name="update_notes", ok=True, feedback=msg)

    def _handle_file_qa_report(self, args: FileQAReportArgs, *, step: int) -> ToolExecutionResult:
        if len(self._qa_reports) >= self._max_qa_reports:
            return ToolExecutionResult(
                tool_name="file_qa_report",
                ok=False,
                feedback=f"QA report quota ({self._max_qa_reports}) reached for this episode.",
            )
        record = QAReportRecord(
            timestamp_utc=datetime.now(UTC),
            game_id=self._game_id,
            step=step,
            category=args.category,
            summary=args.summary,
        )
        if self._qa_report_path is not None:
            self._append_qa_report_jsonl(record)
        self._qa_reports.append(record)
        return ToolExecutionResult(
            tool_name="file_qa_report",
            ok=True,
            feedback=f"Filed QA report [{record.category}] at step {step}.",
            qa_report=record,
        )

    def _handle_quit(self, args: QuitEpisodeArgs) -> ToolExecutionResult:
        return ToolExecutionResult(
            tool_name="quit_episode",
            ok=True,
            feedback=f"Episode terminated by agent: {args.reason}",
            should_terminate=True,
            termination_reason="quit_tool",
        )

    def execute(self, tool_name: str, tool_args: Mapping[str, Any], *, step: int = 0) -> ToolExecutionResult:
        """Validate tool_args and execute one sandboxed tool call."""
        if isinstance(step, bool) or step < 0:
            raise ValueError(f"step must be a non-negative integer, got {step!r}")
        try:
            validated = validate_tool_args(tool_name, tool_args)
        except (UnknownToolError, ToolArgsValidationError) as exc:
            return ToolExecutionResult(
                tool_name=tool_name.strip() or "unknown",
                ok=False,
                feedback=f"Invalid tool call: {exc}",
            )

        if isinstance(validated, GameActArgs):
            return self._handle_game_act(validated)
        if isinstance(validated, UpdateNotesArgs):
            return self._handle_update_notes(validated)
        if isinstance(validated, FileQAReportArgs):
            return self._handle_file_qa_report(validated, step=step)
        return self._handle_quit(validated)
