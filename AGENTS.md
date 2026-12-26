# Repository Agent Guide (`AAI-6ed-group-4`)

Autonomous TextWorld interactive-fiction agent evaluated as an automated QA playtester over untrusted user-generated games (ISEG Applied AI/ML, Agentic AI 2026–2027, Group 4 — Vítor Antunes, José Galão, Raquel Rocha).

## Active Scope & Single Source of Truth

- **Active Phase:** `WP-09` human audit verdicts (`eval/manual_audit.csv`), `WP-15` (`Docs/failure_taxonomy.md`), `WP-16` (`<= 5`-page A4 PDF report, C4/LangGraph diagrams, required statements), and `WP-17` (clean-room reproducibility audit & `final` tag).
- **Canonical WP Status:** Tracked strictly in `Docs/implementation_plan.md` (`§5.2–§5.3`) — never maintain a closed-WP changelog or file-list dump in `AGENTS.md`.
- **Reference Docs:** `Docs/architecture/overview.md` (architecture), `Docs/guides/contributor_guide.md` (onboarding & `./run` cheatsheet), `Docs/report/behavioral_and_guardrail_findings_2026-12-24.md` (verified 756-episode Dec 24 findings).
- **Agent Harness Boundary:** Portable project skills live in `.agents/skills/<id>/SKILL.md`; OpenCode-only config and slash commands live in `.opencode/`; never add plain `.agents/*.md` runbooks (not auto-loaded by OpenCode V2).

## Nested Subsystem Guides

OpenCode V2 auto-loads nested `AGENTS.md` files on directory read:

| Area | Nested Guide |
| :--- | :--- |
| TextWorld Boundary, Inform 7 & Corpus (`src/env/`) | `src/env/AGENTS.md` |
| Policies, Dual Harnesses, Memory & TUI (`src/agent/`) | `src/agent/AGENTS.md` |
| 3-Stage Guardrail Pipeline & Patterns (`src/guardrails/`) | `src/guardrails/AGENTS.md` |
| Grading, Provenance, Stats, Plots & Pipeline (`src/evaluation/`) | `src/evaluation/AGENTS.md` |
| Offline Tests, Fakes, Symlinks & Hypothesis (`tests/`) | `tests/AGENTS.md` |
| Doc Ownership, `WP-15`/`WP-16` Rubric & Class Archive (`Docs/`) | `Docs/AGENTS.md` |

## Hard Repo-Wide Invariants

1. **Toolchain & Platform:** `uv` only (never raw `pip`/`poetry`/`conda`), Python `>=3.12,<3.13`, `[tool.uv] package = false` (`uv run python -m src.<pkg>.<mod>`), `pathlib.Path`, `PYTHONUTF8=1`, `./run` (POSIX) / `run.bat` (Windows). Keep `textworld` scoped to `sys_platform != 'win32'` (Linux/WSL2/Docker require `build-essential`, `libffi-dev`, `python3-dev`); `WP-J1`–`WP-J5` stay 100% pure Python.
2. **Quality & Size Gates:** `[tool.pyright]` runs in `strict` mode; every `src/**/*.py` stays `<= 300` lines (enforced by `tests/test_smoke.py`).
3. **Boundaries & Exclusions:** Confine `import textworld` strictly to `src/env/textworld_adapter.py` and `src/env/game_builder.py`; never add `AutoGen`, `smolagents`, or `langchain-openai` (`tests/test_smoke.py`); never mutate tracked `eval/` or `results/` from tests or ad-hoc diagnostics.
4. **End-to-End Pydantic v2 Contracts:** Cross-cutting domain DTOs and tool argument schemas live in `src/core/types.py` (and `literals.py`/`trace_types.py`) as frozen models (`ConfigDict(frozen=True, extra="forbid")`, `allow_inf_nan=False`).
5. **Serving Provenance & Secrets:** Read `COURSE_*` exclusively in `src/core/settings.py` (`SecretStr`); zero silent model/backend failover; record and lock serving provenance (`model`, `backend_tag`, `quantization`, `reasoning_effort`); never commit `.env` or log `COURSE_API_KEY`.
6. **Logging Discipline:** `src/__init__.py` attaches `logging.NullHandler()` to `"src"`. Call `setup_logging()` strictly in CLI `main()` routing to `sys.stderr`; never call `print()` in library code paths.
7. **Style, Git & Sync:** Zero emojis anywhere; Google-style English docstrings with a `Ref:` line to `Docs/implementation_plan.md` on every source module; trunk-based `feat/wp-*`/`fix/*` branches into `master`; never document pending WPs or Poe tasks as available; update `README.md`, `AGENTS.md`, and `Docs/implementation_plan.md` in the same commit closing a WP.

## Skill Load Triggers

| Trigger / Situation | Mandatory Action |
| :--- | :--- |
| Auditing `results/runs/**/*.jsonl`, `WP-09` audit, `WP-15` failure taxonomy, or sweeps | Load `eval-forensics` (`./run diagnose` / `./run render-trace` before raw JSONL reads) |
| Updating `fig1`–`fig4`, Mermaid/C4 diagrams, or drafting `WP-15`/`WP-16` report prose | Load `report-and-visuals` (cite committed `results/tables/**` & `results/runs/**` only) |
| Hardening PRs, splitting `> 250`-line modules, Windows/symlink fixes, or `WP-17` repro | Load `repo-hardening` |

## Canonical Verification Gate (`./run` on POSIX, `run.bat` on Windows)

```bash
./run check       # ruff format -> ruff check -> pyright (strict) -> offline pytest
./run check-cov   # >= 85% branch coverage across src/
./run check-eval  # frozen manifest, SHA-256, and clean/attack pair integrity
./run audit       # pip-audit vulnerability scan
./run hooks       # pre-commit across all tracked files
./run test-slow   # opt-in live TextWorld / slow tests (deselected by default)
```
