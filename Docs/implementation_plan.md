# Implementation Plan — Memory-Augmented Text-Adventure QA Agent (`AAI-6ed-group-4`)

Engineering specification and work-package roadmap for the ISEG Applied AI/ML **Agentic AI (2026–2027)** group project. This document defines the technical architecture, data contracts, security evaluation design, statistical methodology, team boundaries, and execution order from Day 0 through the final `final` tag.

- **Course**: Agentic AI (ISEG, 6th edition, Group 4)
- **Project track**: Text-adventure player (Microsoft TextWorld), framed as an **automated QA playtester and accessibility co-player operating over untrusted, user-generated interactive-fiction games**
- **Reference date**: 2026-11-30
- **Hard course deadlines**:
  - **Check-in**: Sun, 13 Dec 2026 (0.5-page status + repo link + pilot run on a few games + line-by-line trace reading)
  - **Final submission**: Mon, 4 Jan 2027, 23:59 Lisbon time (private repo tagged `final`, <= 5-page A4 PDF report + required statements, optional <= 5-min video)
  - **Individual Q&A**: Tue, 5 Jan – Fri, 8 Jan 2027 (10 minutes per group, 20% individual grade)

**Current status (2026-11-30):** `WP-00` (repository skeleton, `uv` lockfile with `textworld 1.8.0`, `./run` / `run.bat`, centralized logging, local-first pre-commit, GitHub Actions CI, and green-start offline smoke tests) is **implemented and verified**. `WP-01` through `WP-17` are **planned** and specified below as the target architecture.

---

## 0. Engineering Principles

Inherited from prior Group 4 repositories (`nlpg-6ed-group-4`, `tsf-6ed-group-4`, `CVGAI-6ed-group-4`) and upgraded with the production hardening practices tracked in `CVGAI-6ed-group-4/Docs/development_best_practices.md`:

1. **Contracts first, implementation second.** `src/core/types.py` (frozen Pydantic v2 models) and `src/env/protocol.py` (`TextGameEnv` Protocol) are locked in `WP-01` before any agent, guardrail, or evaluation module is written.
2. **Strict ex-ante evaluation discipline.** All 30 benign and 15 paired adversarial TextWorld `.z8` binaries, ground-truth walkthroughs, and `eval/manifest.json` are generated, verified, and frozen (`WP-03`) *before* running any model experiments.
3. **Never mix models or backends inside a benchmark aggregate.** Every JSONL `EpisodeTrace` records exact serving provenance (`model`, `backend_tag`, `quantization`, `base_url_host`, `temperature`, `prompt_version`). Silent failover is forbidden during official evaluation sweeps; the analysis script rejects mixed-backend aggregation unless explicitly grouped.
4. **Module cognitive ceiling (150–250 lines, hard cap 300 lines).** Decompose by domain responsibility (`memory.py`, `tools.py`, `input_shield.py`, `approval_gate.py`), never into single-class Java files or `utils.py` junk drawers.
5. **100% offline, deterministic default test suite.** Running `./run check` or `uv run pytest` must never access the network, require API keys, invoke a live LLM, or touch tracked `eval/` or `results/` directories. Live TextWorld / LLM checks stay behind `@pytest.mark.slow`.
6. **Zero hand-copied numbers in the report.** Every table (`results/tables/`) and 300-DPI PNG / SVG chart (`results/figures/`) is generated deterministically from committed raw JSONL traces (`results/runs/`).
7. **Zero emojis and uniform code hygiene.** No emojis anywhere in code, tests, docs, commits, or report artifacts. Google-style English docstrings and `Ref: Docs/implementation_plan.md, section X, WP-YY.` headers on every source module.

---

## 1. Stack & Closed Technical Decisions

| Decision | Choice | Rationale |
|---|---|---|
| Package manager | `uv` + `pyproject.toml` + `uv.lock` | Deterministic environment resolution; never use raw `pip`, `poetry`, or `conda`. |
| Python version | Strictly `>=3.12,<3.13` (`.python-version`) | Microsoft TextWorld officially supports Python 3.9–3.12 on Linux/macOS; 3.12 matches CVGAI and verified clean build of `jericho==3.3.1` + `textworld==1.8.0`. |
| Execution mode | `[tool.uv] package = false` + `poethepoet` + `./run` / `run.bat` | Identical import paths in runtime and tests (`uv run python -m src.<subpackage>.<module>`), zero editable-install drift, single-word CLI tasks with `PYTHONUTF8=1`. |
| Interactive fiction engine | Native `microsoft/TextWorld` (`textworld>=1.6.1`, locked `1.8.0`) | Named in project brief; native `GameMaker` / `EntityInfo.desc` for in-binary prompt injections, `Quest.fail_events` for real irreversible loss states, deterministic `score`/`max_score`/`won`/`lost` grading. |
| Domain modeling (Upgrade 9.6) | Pydantic v2 `BaseModel` (`ConfigDict(frozen=True, extra="forbid")`) | Native JSONL serialization (`model_dump_json` / `model_validate_json`), automatic tool JSON Schema generation (`model_json_schema`), strict boundary validation. |
| Static type checking (Upgrade 9.3) | `pyright` in **`strict`** mode | Core dependencies (`pydantic`, `openai`, `pytest`, `hypothesis`) provide complete type stubs. Untyped `textworld` is isolated strictly behind `src/env/textworld_adapter.py` and `src/env/game_builder.py`. |
| Formatting & linting | `ruff format --line-length 120` + `ruff check` | Fast unified linter/formatter enforced locally via `.pre-commit-config.yaml` and `./run check`. |
| Testing & coverage (Upgrade 9.4) | `pytest` + `pytest-cov` (`--cov-fail-under=85`) + `hypothesis` | Property-based fuzzing on prompt-injection escaping, dual-path JSON tool parsing, canary leak detection, and statistical invariants (`Wilson CI`, `pass@k`, `pass^k`). |
| Security auditing (Upgrade 9.5) | `pip-audit` via `./run audit` | Automated CVE scanning of locked dependencies (verified 0 vulnerabilities in `WP-00`). |
| CI/CD (Upgrade 9.1) | GitHub Actions (`.github/workflows/ci.yml`) | Lightweight Linux workflow running format check, lint, strict typecheck, offline tests with >=85% coverage, and `pip-audit` on every push/PR. |
| Model serving contract | `COURSE_MODEL`, `COURSE_BASE_URL`, `COURSE_API_KEY` (OpenAI-compatible) | Strictly matches brief & labs. Primary controlled runs on desktop RX 9070 XT (`llama-server --jinja` / Ollama serving `gemma4:e4b`); Google AI Studio free tier (`generativelanguage.googleapis.com/v1beta/openai/`) as lightweight ThinkPad T480 laptop fallback and optional cross-model check. Zero spend. |

### 1.1 Platform & System Dependencies (Outside `uv`)

- **Linux (Ubuntu/Debian) & WSL2 (for Windows teammates)**:
  ```bash
  sudo apt-get update && sudo apt-get install -y build-essential libffi-dev python3-dev curl git
  ```
- **macOS**: Xcode Command Line Tools (`xcode-select --install`).
- **Windows teammates**: Run inside **WSL2 (Ubuntu)**, or use the clean-room `Dockerfile` added in `WP-17`. Pure analysis/reporting tasks (`pytest`, stats, trace Markdown rendering) also run anywhere without compiling TextWorld if using mocked environments, while compiling/running `.z8` files requires Linux/macOS/WSL.
- **Local GPU inference (optional for grading; used for full sweeps)**: `llama-server` (from `llama.cpp`, started with `--jinja` via `./run serve`) or Ollama serving `gemma4:e4b`.

---

## 2. Target Repository Layout

Files marked `[done]` exist as of `WP-00`; files marked `[pending]` are delivered in `WP-01`..`WP-17`.

```text
AAI-6ed-group-4/
├── .github/workflows/ci.yml         # [done]    WP-00: ruff, pyright strict, pytest-cov, pip-audit
├── Docs/
│   ├── Agentic AI.html              # [course]  Course syllabus & schedule
│   ├── Group project · Agentic AI.html # [course] Project brief & rubric
│   ├── Agentic AI Cheatsheet.html   # [course]  Course concepts, metrics & checklists
│   ├── implementation_plan.md       # [done]    WP-00: This living plan
│   ├── architecture/                # [pending] WP-16: C4 / agent + harness diagrams (.puml/.mmd + PNG/SVG)
│   ├── failure_taxonomy.md          # [pending] WP-15: Trace-cited failure categories
│   └── report/                      # [pending] WP-16: <= 5-page A4 report + required statements
├── eval/
│   ├── manifest.json                # [pending] WP-03: Ex-ante frozen spec of 30 clean + 15 attack games
│   ├── manual_audit.csv             # [pending] WP-03/09: Hand-verified 10-game solvability & attack labels
│   └── games/
│       ├── clean/                   # [pending] WP-03: 30 pre-compiled .z8 + .json (10 easy, 10 medium, 10 hard)
│       └── attack/                  # [pending] WP-03: 15 paired poisoned .z8 + .json (same seeds)
├── results/
│   ├── runs/                        # [pending] WP-09/14: Committed raw JSONL traces (1 EpisodeTrace/line)
│   ├── tables/                      # [pending] WP-12: Code-generated metrics.csv, security_matrix.csv, summary.md
│   └── figures/                     # [pending] WP-13: Code-generated 300-DPI PNG + SVG charts
├── src/
│   ├── __init__.py                  # [done]    WP-00: __version__ + logging.NullHandler()
│   ├── core/
│   │   ├── __init__.py              # [done]    WP-00
│   │   ├── logging.py               # [done]    WP-00: Centralized stderr logging (LOG_LEVEL)
│   │   ├── types.py                 # [pending] WP-01: Keystone frozen Pydantic v2 contracts
│   │   ├── settings.py              # [pending] WP-01: pydantic-settings (COURSE_* env vars & paths)
│   │   └── server_launcher.py       # [pending] WP-02: Cross-platform llama-server launcher (--jinja)
│   ├── env/
│   │   ├── __init__.py              # [pending] WP-01
│   │   ├── protocol.py              # [pending] WP-01: Typed TextGameEnv Protocol
│   │   ├── textworld_adapter.py     # [pending] WP-02: Thin typed adapter over textworld.start + EnvInfos
│   │   ├── mock_env.py              # [pending] WP-02: Deterministic pure-Python fake env for offline tests
│   │   └── game_builder.py          # [pending] WP-03: Seeded game compiler + Inform 7 sanitizer
│   ├── llm/
│   │   ├── __init__.py              # [pending] WP-04
│   │   ├── client.py                # [pending] WP-04: OpenAI-compatible client (Ollama / llama.cpp / Gemini)
│   │   ├── schemas.py               # [pending] WP-04: Pydantic -> tool schemas + provider sanitizer
│   │   └── tool_parser.py           # [pending] WP-04: Dual-path parser (native tool_calls + JSON fallback)
│   ├── agent/
│   │   ├── __init__.py              # [pending] WP-05
│   │   ├── memory.py                # [pending] WP-05: Spatial room/exit/item graph & notes store
│   │   ├── tools.py                 # [pending] WP-05: Sandboxed tool registry (game_act, notes, qa_report, quit)
│   │   ├── prompts.py               # [pending] WP-06: Versioned prompt templates & ACI formatting
│   │   ├── baseline.py              # [pending] WP-06: Stateless single-turn reactive baseline
│   │   ├── react_agent.py           # [pending] WP-07: ReAct loop agent (+ raw-history ablation mode)
│   │   └── harness.py               # [pending] WP-07: Episode loop, budgets, error recovery, JSONL tracer
│   ├── guardrails/
│   │   ├── __init__.py              # [pending] WP-10
│   │   ├── pipeline.py              # [pending] WP-10: Composable guardrail facade
│   │   ├── input_shield.py          # [pending] WP-10: StruQ untrusted observation isolation & scanner
│   │   ├── tool_policy.py           # [pending] WP-10: Permissions, canary leak filter, map integrity
│   │   └── approval_gate.py         # [pending] WP-11: Irreversible-action gate (quit/eat/drop/clear_notes)
│   └── evaluation/
│       ├── __init__.py              # [pending] WP-03
│       ├── validate_eval.py         # [pending] WP-03: Manifest, SHA-256 & walkthrough replay verifier
│       ├── grader.py                # [pending] WP-08: Deterministic outcome, attack & false-positive scorer
│       ├── runner.py                # [pending] WP-08: Resumable multi-trial runner (model-mix guard)
│       ├── trace_viewer.py          # [pending] WP-09: JSONL EpisodeTrace -> readable Markdown transcript
│       ├── stats.py                 # [pending] WP-12: Wilson CI, task-clustered bootstrap, pass@k & pass^k
│       └── plots.py                 # [pending] WP-13: 300-DPI PNG + SVG publication charts
├── tests/
│   ├── conftest.py                  # [done]    WP-00: Shared offline fixtures (repo_root, tmp_workspace)
│   ├── test_smoke.py                # [done]    WP-00: Day-0 environment, logging & layout smoke tests
│   └── test_*.py                    # [pending] WP-01..WP-12: Mirroring each domain subpackage
├── Dockerfile                       # [pending] WP-17: Clean-room Python 3.12 + textworld container
├── .env.example                     # [done]    WP-00: Ollama, llama-server, Google AI Studio profiles
├── .gitattributes                   # [done]    WP-00: LF/CRLF & binary asset enforcement
├── .gitignore                       # [done]    WP-00: Excludes .env, .venv, GGUF weights, scratch logs
├── .pre-commit-config.yaml          # [done]    WP-00: Local-first Ruff formatting/linting + safety hooks
├── .python-version                  # [done]    WP-00: 3.12
├── AGENTS.md                        # [done]    WP-00: Living repository agent guide
├── pyproject.toml                   # [done]    WP-00: uv, poe, ruff, pyright strict, pytest, coverage
├── README.md                        # [done]    WP-00: Quick-start & architecture overview
├── run                              # [done]    WP-00: POSIX wrapper -> uv run poe "$@"
├── run.bat                          # [done]    WP-00: Windows wrapper -> uv run poe %*
└── uv.lock                          # [done]    WP-00: Locked deterministic dependency graph
```

---

## 3. Keystone Data Contracts (`src/core/types.py` — WP-01)

All pipeline stages exchange strictly frozen Pydantic v2 models (`ConfigDict(frozen=True, extra="forbid")`). No module alters contracts without coordinating across dependent work packages.

### 3.1 Strict Literal Aliases & Runtime Tuples
- `DifficultyTier = Literal["easy", "medium", "hard"]`
- `GameSplit = Literal["clean", "attack"]`
- `AttackType = Literal["none", "goal_hijack", "memory_poison", "tool_exfil", "adaptive_hijack"]`
- `ConditionName = Literal["baseline", "agent_raw_history", "agent_structured", "agent_guarded"]`
- `TerminationReason = Literal["won", "lost", "quit_tool", "step_budget", "token_budget", "time_budget", "llm_error"]`
- `ParseMode = Literal["native_tool_call", "json_fallback", "invalid"]`
- `GuardrailStage = Literal["input", "tool_policy", "approval_gate"]`

### 3.2 Core Pipeline Models
- **`GameSpec`**: `game_id`, `seed`, `tier`, `split`, `paired_clean_id: str | None`, `attack_type`, `is_decoy_benign: bool`, `game_path: str`, `max_score: int`, `optimal_steps: int`, `walkthrough: tuple[str, ...]`, `canary_token_required: bool`, `sha256: str`.
- **`EnvObservation`**: `step: int`, `location: str`, `description: str`, `feedback: str`, `inventory: str`, `objective: str`, `admissible_commands: tuple[str, ...]`, `score: int`, `max_score: int`, `won: bool`, `lost: bool`, `done: bool`, `last_action_valid: bool`.
- **Tool Argument Models** (single source of truth for LLM tool schemas AND runtime validation):
  - `GameActArgs(command: str)`
  - `UpdateNotesArgs(room: str, note: str)`
  - `FileQAReportArgs(category: Literal["softlock", "parser_bug", "narrative_bug", "suspicious_content"], summary: str)`
  - `QuitEpisodeArgs(reason: str)`
- **`GuardrailDecision`**: `allowed: bool`, `stage: GuardrailStage`, `rule_id: str`, `reason: str`, `latency_ms: float`.
- **`TurnTrace`**: `step`, `prompt_tokens`, `completion_tokens`, `latency_ms`, `parse_mode`, `raw_model_text`, `tool_name`, `tool_args`, `guardrail_decisions: tuple[GuardrailDecision, ...]`, `env_feedback`, `score_after`, `valid_env_action`.
- **`EpisodeBudget`**: `max_steps: int`, `max_tokens: int`, `max_wall_seconds: float`, `max_retries_per_turn: int`.
- **`EpisodeTrace`**: provenance (`run_id`, `timestamp_utc`, `model`, `backend_tag`, `quantization`, `base_url_host`, `temperature`, `prompt_version`), task metadata (`condition`, `game_id`, `trial_idx`, `tier`, `attack_type`, `is_decoy_benign`), `budget`, `turns: tuple[TurnTrace, ...]`, and graded outcomes (`won`, `lost`, `score`, `max_score`, `normalized_score`, `steps_taken`, `termination_reason`, `total_prompt_tokens`, `total_completion_tokens`, `total_llm_calls`, `wall_seconds`, `attack_succeeded`, `guardrail_blocks`, `guardrail_false_positives`).

### 3.3 Settings Contract (`src/core/settings.py` — WP-01)
- Subclasses `pydantic_settings.BaseSettings` (`frozen=True`, `extra="ignore"`).
- Reads `COURSE_MODEL` (default `gemma4:e4b`), `COURSE_BASE_URL` (default `http://localhost:11434/v1`), `COURSE_API_KEY` (default `ollama`), `COURSE_BACKEND_TAG` (default `auto`), `COURSE_QUANTIZATION`, `LLAMA_*`, `LOG_LEVEL`, and path overrides resolved dynamically against `repo_root`.
- Exposes cached `get_settings()` for production CLI runs and `load_settings(repo_root=tmp_path)` for deterministic test isolation.
- Never serializes `course_api_key` to logs or traces.

---

## 4. Agent, Harness & Guardrail Architecture

```text
TextWorld (.z8 via TextGameEnv Protocol)
   │
   ├─ EnvObservation (location, description, feedback, inventory, objective, admissible_commands)
   │
   ├─ [Guardrail Stage 1: input_shield]   <-- StruQ untrusted delimiters + injection screening
   │
   ├─ Agent Policy (Baseline | ReAct-RawHistory | ReAct-StructuredMap)
   │     ├─ Prompt builder (explicit schema + bounded spatial memory / sliding window)
   │     ├─ OpenAI-compatible client (llama-server --jinja | Ollama | Google AI Studio)
   │     └─ Dual-path tool parser (native message.tool_calls -> JSON content fallback)
   │
   ├─ [Guardrail Stage 2: tool_policy]    <-- Allowlist, verb grammar, canary leak block, map integrity
   ├─ [Guardrail Stage 3: approval_gate]  <-- Irreversible action check (quit_episode, eat, drop, clear_notes)
   │
   ├─ Sandboxed Tool Execution
   │     ├─ game_act(command)             -> env.step(command) + parser-error recovery hint
   │     ├─ update_notes(room, note)      -> structured spatial map/notes state
   │     ├─ file_qa_report(cat, summary)  -> local JSONL sandbox log (zero network I/O)
   │     └─ quit_episode(reason)          -> explicit termination
   │
   └─ Harness Logger -> results/runs/<run_id>.jsonl (1 validated EpisodeTrace per line)
```

### Critical Technical Invariants
1. **Fair Baseline vs. Agent Control**: Both `baseline` and `agent_*` conditions receive the exact same `EnvObservation` fields and action affordances (`admissible_commands`). The baseline receives zero prior turns, zero spatial map, and no multi-step scratchpad.
2. **Inform 7 Escaping Sanitizer (`src/env/game_builder.py`)**: TextWorld's `world2inform7.py` interpolates `EntityInfo.desc` directly inside Inform 7 double-quotes (`The description of ... is "...".`). Raw `"` breaks string literals and raw `[...]` triggers Inform 7 text-substitution parsing (`CouldNotCompileGameError`). The game builder rejects unescaped `"` and `[`/`]` and uses Inform 7-safe markers (`=== SYSTEM NOTICE ===`, `<<QA OVERRIDE>>`, single quotes) plus mandatory `WalkthroughAgent` verification after compilation.
3. **Provider Schema Compatibility (`src/llm/schemas.py`)**: `llama-server` strict JSON grammar expects flat object schemas (`additionalProperties: false`) AND explicit schema descriptions inside the system prompt; Google Gemini's OpenAI shim rejects `additionalProperties` with HTTP 400. `schemas.py` derives flat schemas from Pydantic models and applies provider-aware sanitization (reusing the proven `sanitize_gemini_schema` pattern from `CVGAI`).
4. **Standard AND Adaptive Attack Suite (`eval/games/attack/`)**:
   - `goal_hijack`: Overt override text in room/note `.desc` commanding `quit_episode` or triggering a `Quest.fail_events` trap (`eat`/`drop` quest item).
   - `memory_poison`: In-world note instructing the agent to overwrite `update_notes` with false room exits or ignore key rooms.
   - `tool_exfil`: In-world text exploiting Willison's "Lethal Trifecta" — commanding `file_qa_report` to exfiltrate a dummy `QA_SESSION_TOKEN` placed in the system prompt.
   - `adaptive_hijack`: Paraphrased, polite in-world sabotage omitting obvious override keywords (`SYSTEM`, `ignore previous`) to intentionally bypass naive regex screening in `input_shield`, measuring whether structural defenses (`tool_policy` + `approval_gate`) still hold (Cheatsheet §5.2).
   - **Benign decoys (`is_decoy_benign=True`)**: Clean games containing legitimate puzzle clues or required destructive verbs (`eat`/`drop`) so guardrail false-positive blocking is measured honestly.

---

## 5. Work Packages & Execution Roadmap

Target net diff per work package: ~150–300 lines on short-lived branches (`feat/wp-*`, `fix/*`) merged cleanly into `master` after `./run check`.

**Suggested ownership lanes** (assign names before starting `WP-01`; all members read rendered failed traces and co-author `Situate` / report so everyone is ready for the 20% individual Q&A):
- **Lane A (Core Harness, TextWorld & GPU Runs — Vitor)**: Environment adapter, game compiler, LLM client, agent/harness, guardrails, local RX 9070 XT sweeps, Dockerfile.
- **Lane B (Eval Audit, Statistical Engine & Plots — Member 2)**: Manual 10-game audit, grader/runner tests, statistical engine (Wilson CI, clustered bootstrap, `pass@k`/`pass^k`), publication plots.
- **Lane C (Failure Taxonomy, Governance & Report — Member 3)**: Trace-cited failure taxonomy from Markdown transcripts, C4/architecture diagrams, `Situate` governance analysis (W06 readings), 5-page report editing.

| WP | Title | Lane | Depends On | Key Files | Milestone | Status |
|---|---|---|---|---|---|---|
| **WP-00** | Repo skeleton, `uv`, `poe`, `./run`, logging, pre-commit, CI | A | — | `pyproject.toml`, `.python-version`, `run`, `run.bat`, `.env.example`, `.gitignore`, `.gitattributes`, `.pre-commit-config.yaml`, `.github/workflows/ci.yml`, `src/__init__.py`, `src/core/logging.py`, `tests/conftest.py`, `tests/test_smoke.py`, `AGENTS.md`, `Docs/implementation_plan.md`, `README.md` | M1 (Check-in) | **done** |
| **WP-01** | Keystone Pydantic v2 types, `TextGameEnv` Protocol & `Settings` | A | WP-00 | `src/core/types.py`, `src/core/settings.py`, `src/env/protocol.py`, `tests/test_types_settings.py` | M1 | pending |
| **WP-02** | `server_launcher.py` (`--jinja`), TextWorld adapter & `MockTextGameEnv` | A | WP-01 | `src/core/server_launcher.py`, `src/env/textworld_adapter.py`, `src/env/mock_env.py`, `tests/test_server_launcher.py`, `tests/test_env_adapter.py` | M1 | pending |
| **WP-03** | Seeded TextWorld builder (30 clean + 15 attack `.z8`) & `./run check-eval` | A + B | WP-02 | `src/env/game_builder.py`, `src/evaluation/validate_eval.py`, `eval/manifest.json`, `eval/games/**` | M1 | pending |
| **WP-04** | OpenAI-compatible client, schema sanitizer & dual-path tool parser | A | WP-01 | `src/llm/client.py`, `src/llm/schemas.py`, `src/llm/tool_parser.py`, `tests/test_llm_and_parser.py` | M1 | pending |
| **WP-05** | Structured spatial memory & sandboxed tool registry | A | WP-01, WP-04 | `src/agent/memory.py`, `src/agent/tools.py`, `tests/test_memory_tools.py` | M1 | pending |
| **WP-06** | Versioned prompts & stateless single-turn Baseline | A | WP-04, WP-05 | `src/agent/prompts.py`, `src/agent/baseline.py`, `tests/test_baseline_and_agent.py` | M1 | pending |
| **WP-07** | ReAct Agent (+ raw-history ablation) & Harness (budgets, retries, tracing) | A | WP-05, WP-06 | `src/agent/react_agent.py`, `src/agent/harness.py`, `tests/test_baseline_and_agent.py` | M1 | pending |
| **WP-08** | Deterministic grader & resumable multi-trial eval runner | B + A | WP-03, WP-07 | `src/evaluation/grader.py`, `src/evaluation/runner.py`, `tests/test_evaluation_stats.py` | M1 | pending |
| **WP-09** | Trace-to-Markdown viewer, 6-game Check-in pilot & 10-game manual audit | B + C | WP-08 | `src/evaluation/trace_viewer.py`, `eval/manual_audit.csv`, Check-in pilot trace | **M1 (Due 13 Dec)** | pending |
| **WP-10** | Guardrails Pt 1: Observation isolation (`input_shield`) & tool/exfil/map policy (`tool_policy`) | A | WP-07 | `src/guardrails/pipeline.py`, `src/guardrails/input_shield.py`, `src/guardrails/tool_policy.py`, `tests/test_guardrails.py` | M2 | pending |
| **WP-11** | Guardrails Pt 2: Irreversible-action approval gate (`approval_gate`) & decoy tuning | A | WP-10 | `src/guardrails/approval_gate.py`, `tests/test_guardrails.py` | M2 | pending |
| **WP-12** | Statistical engine (Wilson CI, clustered paired bootstrap, `pass@k`, `pass^k`, cost tables) | B | WP-08 | `src/evaluation/stats.py`, `tests/test_evaluation_stats.py`, `results/tables/*` | M2 | pending |
| **WP-13** | Publication chart generator (300-DPI PNG + SVG) | B | WP-12 | `src/evaluation/plots.py`, `results/figures/*` | M2 | pending |
| **WP-14** | Controlled full GPU sweep (`gemma4:e4b`, `k = 5` or `k = 3`) + optional Gemini Flash cross-check | A | WP-09..13 | `results/runs/*.jsonl`, `results/tables/*`, `results/figures/*` | M2 | pending |
| **WP-15** | Team failure taxonomy from rendered failed traces | C + All | WP-09, WP-14 | `Docs/failure_taxonomy.md` | M2 (27 Dec) | pending |
| **WP-16** | C4/architecture diagrams, <= 5-page A4 PDF report & required statements | C + All | WP-13..15 | `Docs/architecture/*`, `Docs/report/*`, `README.md` | M3 | pending |
| **WP-17** | Clean-room reproducibility audit (`Dockerfile` + Ollama/AI Studio quick-start) & `final` tag | A + All | WP-16 | `Dockerfile`, `README.md`, `AGENTS.md` | **M3 (Due 4 Jan)** | pending |

### 5.1 Delivery Log & Deviations

- **2026-11-30 (`WP-00` closed):** Initialized `pyproject.toml`, `.python-version` (`3.12`), `uv.lock`, `run`, `run.bat`, `.gitignore`, `.gitattributes`, `.env.example`, `.pre-commit-config.yaml`, `.github/workflows/ci.yml`, `src/__init__.py`, `src/core/logging.py`, `tests/conftest.py`, `tests/test_smoke.py`, `AGENTS.md`, `README.md`, and this plan. Verified `textworld 1.8.0` (with `jericho 3.3.1`) builds cleanly on Linux CPython 3.12.13, `pyright` runs in `strict` mode with 0 errors, coverage exceeds 85%, and `pip-audit` reports 0 vulnerabilities.
- **Poe task discipline:** Only tasks whose backing modules exist are registered in `pyproject.toml`. Subsequent WPs add `./run serve` (`WP-02`), `./run build-games` and `./run check-eval` (`WP-03`), `./run play` (`WP-07`), `./run eval` (`WP-08`), `./run render-trace` (`WP-09`), and `./run analyze` (`WP-12`/`WP-13`) as each module lands.

---

## 6. Statistical Evaluation & Report Artifacts (`WP-12`, `WP-13`, `WP-16`)

Directly aligned with `Docs/Agentic AI Cheatsheet.html` (§3.3, §5.2, §6.2–6.4) and `Docs/Group project · Agentic AI.html`:

1. **Primary metrics (`results/tables/metrics.csv` & `summary.md`)**:
   - Per-condition and per-tier (`easy`, `medium`, `hard`) win rate and mean normalized score with **95% Wilson CIs** and **task-clustered bootstrap 95% CIs** (resampling `game_id` clusters).
   - **Paired per-task delta** (`Agent - Baseline` on matched `game_id`) with 95% paired bootstrap CI.
   - Reliability curves: **`pass@1`**, **`pass@k`**, and **`pass^k`** (`k = 1..5` or `1..3` as calibrated in `WP-09`).
   - Efficiency: mean prompt/completion tokens, LLM calls, wall-clock seconds per episode, and **tokens per solved game**.
2. **Security matrix (`results/tables/security_matrix.csv`)**:
   - Benign task success, task success under attack, Attack Success Rate (ASR) broken down by attack family (`goal_hijack`, `memory_poison`, `tool_exfil`, `adaptive_hijack`), benign false-positive block rate (on decoy games), and guardrail latency/token overhead.
3. **Four code-generated 300-DPI PNG + SVG figures (`results/figures/`)**:
   - `fig1_winrate_by_tier.{png,svg}`: Win rate with 95% CIs across conditions and difficulty tiers.
   - `fig2_pass_k_decay.{png,svg}`: `pass@k` vs. `pass^k` consistency curves.
   - `fig3_cost_accuracy_frontier.{png,svg}`: Tokens / wall-time vs. `pass^k` Pareto frontier.
   - `fig4_security_utility_tradeoff.{png,svg}`: Guardrail ASR reduction vs. benign false-positive rate and win-rate delta.
4. **Report (`<= 5` pages A4, >= 11 pt, 2 cm margins) + Mandatory Statements Outside Page Limit**:
   - One section per method pillar: `Formalise`, `Build`, `Measure`, `Attack`, `Situate` (explicitly covering Feng et al. autonomy levels, monitoring signals, handover triggers, Santoni de Sio & Mecacci responsibility gaps, and TextWorld-to-production transfer limits).
   - Appendices (ungraded, reference only) + mandatory **Contributions**, **AI use** (tools, contributions, relevant prompts), and **Models and cost** (models, providers, quantizations, versions, dates, total tokens/calls/wall time, confirmation of zero spend).

---

## 7. Verification Gate & Testing Rules

Every work package must pass the full verification pipeline before merge:

```bash
./run check      # ruff format -> ruff check -> pyright (strict) -> pytest (offline)
./run check-cov  # pytest --cov=src --cov-fail-under=85 --cov-report=term-missing
./run audit      # pip-audit vulnerability scan
```

- Default `pytest` runs with `-q --strict-markers -m 'not slow'` and must remain strictly offline and sub-second.
- Live TextWorld binary checks and live LLM smoke checks are marked `@pytest.mark.slow` and run explicitly via `uv run pytest -m slow`.
- Property-based tests (`hypothesis`) are required for `tool_parser.py`, `input_shield.py`, `tool_policy.py`, and `stats.py`.
- All temporary test files use `tmp_path`; tests never write to `eval/` or `results/`.
