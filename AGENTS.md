# Repository Agent Guide (`AAI-6ed-group-4`)

Autonomous TextWorld interactive-fiction agent evaluated as an automated QA playtester over untrusted user-generated games (ISEG Applied AI/ML, Agentic AI 2026–2027, Group 4 — Vítor Antunes, José Galão, Raquel Rocha).

## Current State

Closed work packages: **WP-00** (repository skeleton, `uv` lockfile with `textworld 1.8.0`, `poethepoet` + `./run` / `run.bat`, centralized stderr logging, local-first pre-commit, GitHub Actions CI, and green-start offline smoke tests), **WP-00b** (Windows/WSL2/Docker readiness: `sys_platform != 'win32'` marker on `textworld`, `.dockerignore`, `Dockerfile`, `docker-compose.yml`, `.devcontainer/devcontainer.json`, and multi-OS onboarding in `README.md`), **WP-01** (frozen Pydantic v2 domain contracts in `src/core/literals.py`, `src/core/trace_types.py`, `src/core/types.py`, `SecretStr` + test-isolated `Settings` in `src/core/settings.py`, and context-manager `TextGameEnv` Protocol in `src/env/protocol.py`), **WP-J1** (pure command normalization, Inform 7 sanitization, untrusted-observation wrapping, injection signals, and canonical `contains_canary_leak` in `src/guardrails/patterns.py`), **WP-J2** (`src/evaluation/validate_eval.py` / `./run check-eval` — aggregate manifest validation, SHA-256 verification, clean/attack pair integrity, and corpus summary), **WP-J3** (`src/evaluation/trace_viewer.py`, `trace_analysis.py` / `./run render-trace` — validated JSONL loading, repeated-action & oscillation loop detection, and Markdown transcripts), **WP-J4** (`src/evaluation/stats.py`, `stats_aggregate.py`, `stats_security.py`, `stats_summary.py`, `stats_cli.py`, `stats_report.py`, `stats_fields.py` / `./run analyze` — split-stratified condition/security aggregation, Wilson/bootstrap CIs, `pass@k`/`pass^k`, overall/pairwise rollups, and CSV/Markdown report tables), **WP-J5** (`src/evaluation/plots.py`, `plots_common.py`, `plots_cost.py`, `plots_metrics.py`, `plots_security.py`, `plots_security_fallback.py` / `generate_all_figures()` — four headless 300-DPI PNG + SVG publication charts), **WP-02** (foreground `llama-server --jinja -np 1 -fa on` launcher in `src/core/server_launcher.py` / `./run serve`, lazy-import `TextWorldAdapter` in `src/env/textworld_adapter.py`, pure-Python `MockTextGameEnv` / `ScriptedTextGameEnv` in `src/env/mock_env.py` and `src/env/scripted_env.py`, plus pure-Python `.json`/`MockWorldConfig` topology extraction in `src/env/topology.py`), **WP-03** (`src/env/payloads.py`, `src/env/corpus_spec.py`, `src/env/game_builder.py` / `./run build-games`, and the ex-ante frozen 30 clean + 15 paired adversarial `.z8`/`.json` corpus + `eval/manifest.json`, plus pure-Python `src/env/blind_redteam.py` + `eval/blind_redteam_payloads.json`), **WP-04** (`src/llm/schemas.py`, `src/llm/client.py`, `src/llm/response_extract.py`, `src/llm/tool_parser.py`, `src/llm/__init__.py` — OpenAI-compatible client, provider schema sanitizer, and dual-path parser), **WP-05** (`src/core/io.py`, `src/agent/memory.py`, `src/agent/memory_render.py`, `src/agent/tools.py`, `src/agent/__init__.py` — structured spatial memory and symlink-safe sandboxed tool executor), **WP-06** (`src/agent/prompts.py`, `src/agent/baseline.py` — condition-versioned `v1.1`/`v1.2`/`v1.3` prompts, StruQ framing, shared `AgentPolicy` contract, and `StatelessBaseline`), **WP-07** (`src/agent/react_agent.py`, `src/agent/contracts.py`, `src/agent/steps.py`, `src/agent/trace_builder.py`, `src/agent/harness.py`, `src/agent/ascii_map.py`, `src/agent/watch.py`, `src/agent/play_cli.py` / `./run play` — ReAct agent, pure step functions, 3-stage `GuardrailHook`, plain-Python harness with `LiveStepEvent`/`on_step`, untruncated `-v`/`--verbose`, `--tui=fow`/`--tui=god` NetHack-style ASCII viewer, and JSONL tracing), and **WP-08** (`src/evaluation/grader.py` delegating `contains_canary_leak` to `WP-J1`, `src/evaluation/provenance.py`, `src/evaluation/shard_store.py`, `src/evaluation/runner.py`, `src/evaluation/eval_cli.py`, `src/evaluation/__init__.py` / `./run eval` — deterministic grader, crash-safe 2-tier provenance-locked shard store, and resumable multi-trial sweep runner), **WP-09 tooling & hygiene** (`src/evaluation/diagnostics.py`, `diagnostics_types.py`, `src/evaluation/diagnostics_cli.py` / `./run diagnose`, `eval/manual_audit.csv` template, `LICENSE`, `Docs/architecture/overview.md`, and `Docs/guides/contributor_guide.md`), and **WP-10** (`src/guardrails/input_shield.py`, `src/guardrails/tool_policy.py`, `src/guardrails/map_integrity.py`, `src/guardrails/pipeline.py`, and PEP 562 lazy `src/guardrails/__init__.py` — StruQ observation isolation, fail-closed tool policy, canary-leak blocking, and map-integrity enforcement implementing `GuardrailHook`), and **WP-11** (`src/guardrails/objective_verifier.py`, `src/guardrails/approval_gate.py` — deterministic, context-minimized Stage 3 `ApprovalGate` over trusted `obs.objective`/score/remaining steps, default Stage 3 in `GuardrailPipeline`, and default `GuardrailPipeline()` auto-wiring for `agent_guarded` across `./run play`, `./run eval`, and `./run pipeline`), and **WP-11b** (`src/agent/langgraph_nodes.py`, `src/agent/langgraph_harness.py`, `tests/test_langgraph_harness.py` — thin stateless 7-node LangGraph `StateGraph` harness over shared `src/agent/steps.py` functions with `Runtime` injection, `recursion_limit = max_steps * 8 + 10`, `harness_kind="langgraph"` provenance normalization, offline `export_langgraph_mermaid()`, and `--harness langgraph` wiring across `./run play`, `./run eval`, and `./run pipeline`), plus **WP-14** (756-episode Dec 24 evaluation sweeps across all 4 conditions, `parity_t0`, 2x2 guardrail ablation, and `redteam_blind`, with generated `results/tables/`, `results/figures/`, `results/diagnostics/`, and `results/traces/`).

- **Implemented**: `pyproject.toml`, `.python-version`, `uv.lock`, `LICENSE`, `run`, `run.bat`, `.gitignore`, `.gitattributes`, `.env.example`, `.pre-commit-config.yaml`, `.github/workflows/ci.yml`, `.dockerignore`, `Dockerfile`, `docker-compose.yml`, `.devcontainer/devcontainer.json`, `src/__init__.py`, `src/core/__init__.py`, `src/core/logging.py`, `src/core/io.py`, `src/core/literals.py`, `src/core/trace_types.py`, `src/core/types.py`, `src/core/settings.py`, `src/core/hardware.py`, `src/core/model_artifacts.py`, `src/core/model_downloader.py`, `src/core/env_setup.py`, `src/core/pull_model_cli.py`, `src/core/server_launcher.py`, `src/core/server_process.py`, `src/env/__init__.py`, `src/env/protocol.py`, `src/env/textworld_adapter.py`, `src/env/mock_env.py`, `src/env/scripted_env.py`, `src/env/topology.py`, `src/env/payloads.py`, `src/env/corpus_spec.py`, `src/env/game_builder.py`, `src/env/blind_redteam.py`, `src/llm/__init__.py`, `src/llm/schemas.py`, `src/llm/client.py`, `src/llm/response_extract.py`, `src/llm/tool_parser.py`, `src/agent/__init__.py`, `src/agent/memory.py`, `src/agent/memory_render.py`, `src/agent/tools.py`, `src/agent/prompts.py`, `src/agent/baseline.py`, `src/agent/react_agent.py`, `src/agent/contracts.py`, `src/agent/steps.py`, `src/agent/trace_builder.py`, `src/agent/harness.py`, `src/agent/langgraph_nodes.py`, `src/agent/langgraph_harness.py`, `src/agent/ascii_map.py`, `src/agent/watch.py`, `src/agent/play_cli.py`, `src/guardrails/__init__.py`, `src/guardrails/patterns.py`, `src/guardrails/input_shield.py`, `src/guardrails/map_integrity.py`, `src/guardrails/tool_policy.py`, `src/guardrails/objective_verifier.py`, `src/guardrails/approval_gate.py`, `src/guardrails/pipeline.py`, `src/evaluation/__init__.py`, `src/evaluation/grader.py`, `src/evaluation/provenance.py`, `src/evaluation/shard_store.py`, `src/evaluation/runner.py`, `src/evaluation/eval_cli.py`, `src/evaluation/validate_eval.py`, `src/evaluation/diagnostics_types.py`, `src/evaluation/diagnostics.py`, `src/evaluation/diagnostics_cli.py`, `src/evaluation/trace_analysis.py`, `src/evaluation/trace_viewer.py`, `src/evaluation/stats.py`, `src/evaluation/stats_aggregate.py`, `src/evaluation/stats_security.py`, `src/evaluation/stats_summary.py`, `src/evaluation/stats_cli.py`, `src/evaluation/stats_fields.py`, `src/evaluation/stats_report.py`, `src/evaluation/plots.py`, `src/evaluation/plots_common.py`, `src/evaluation/plots_cost.py`, `src/evaluation/plots_metrics.py`, `src/evaluation/plots_security.py`, `src/evaluation/plots_security_fallback.py`, `src/evaluation/pipeline.py`, `src/evaluation/pipeline_artifacts.py`, `src/evaluation/pipeline_suites.py`, `src/evaluation/pipeline_cli.py`, `eval/manifest.json`, `eval/blind_redteam_payloads.json`, `eval/manual_audit.csv` (stratified 10-game template), `eval/games/`, `results/runs/` (full main + parity + ablation + blind red-team shards), `results/tables/`, `results/figures/`, `results/diagnostics/`, `results/traces/`, `Docs/report/behavioral_and_guardrail_findings_2026-12-24.md`, `tests/conftest.py`, `tests/fakes.py`, `tests/factories.py`, `tests/test_*.py` (incl. `tests/test_phase_upgrades.py`), `Docs/implementation_plan.md`, `Docs/architecture/overview.md`, `Docs/guides/contributor_guide.md`, `README.md`, `AGENTS.md`.
- **Not implemented yet**: `WP-15` (`Docs/failure_taxonomy.md`), `WP-16` (final `<= 5`-page A4 PDF report + required statements + C4/PNG/SVG diagram expansion), `WP-17` (clean-room reproducibility audit & `final` tag), plus completing human audit verdicts in `eval/manual_audit.csv` (`WP-09`). Do not describe pending modules or Poe tasks as available in docs or code.

Every source module carries a top-level docstring with a `Ref:` line pointing to `Docs/implementation_plan.md`. Keep that convention for all new modules.

## Environment & Toolchain

- **Manager**: `uv` only (never invoke raw `pip`, `poetry`, or `conda`).
- **Python Version**: Strictly `>=3.12,<3.13` (enforced in `pyproject.toml` and `.python-version`). Microsoft TextWorld officially supports Python 3.9–3.12 on Linux/macOS; `pyproject.toml` scopes `textworld` with `sys_platform != 'win32'` so native Windows hosts can run pure-Python work packages (`WP-J1`–`WP-J5`), while Docker (`docker compose` / Dev Containers) or WSL2 provides the full TextWorld runtime.
- **Execution Mode**: `[tool.uv] package = false`. Run modules as `uv run python -m src.<subpackage>.<module>` from repository root; never install `src` as an editable distribution.
- **Native Headers (Linux/WSL2)**: Building `jericho` / `textworld` requires `build-essential`, `libffi-dev`, and `python3-dev`.
- **Cross-Platform UTF-8**: `./run` and `run.bat` enforce `PYTHONUTF8=1`. Always use `pathlib.Path`, never hardcoded OS path separators.

## Verification Commands

Run the verification gate before completing work:

```bash
# 1. Unified 4-step gate (format -> lint -> strict pyright -> offline pytest)
./run check

# 2. Coverage threshold gate (>= 85% across src/)
./run check-cov

# 3. Dependency vulnerability audit
./run audit

# 4. Pre-commit hooks across all files
./run hooks

# 5. Opt-in slow tests (live TextWorld runtime check)
./run test-slow
```

Individual commands executed by `./run check`:

```bash
uv run ruff format --line-length 120 src tests
uv run ruff check src tests
uv run pyright src tests
uv run pytest
```

`pyproject.toml` sets `addopts = "-q --strict-markers -m 'not slow'"`, so `@pytest.mark.slow` tests are deselected by default and unregistered markers fail fast.

## Architecture Invariants (Enforced Across WP-01..WP-17)

- **Dual-Harness Parity (Plain Python + Thin LangGraph)**: Implement the primary agent loop directly in plain Python over the `openai` SDK (`WP-07`, M1) with Pydantic v2 schemas and JSONL traces, excluding `AutoGen`, `smolagents`, and `langchain-openai`. Both harnesses accept the shared `on_step: Callable[[LiveStepEvent], None] | None` live observer callback (used by `--verbose` and `--tui=fow`/`--tui=god` without mutating `EpisodeTrace`). In `WP-11b` (M2), wrap the exact same pure step functions and direct `openai` client inside a thin `langgraph.graph.StateGraph` (`src/agent/langgraph_harness.py`) with explicit `recursion_limit = max_steps * 8 + 10`, strict `EpisodeTrace` parity (`harness_kind="langgraph"`), and offline `draw_mermaid()` export.
- **Strict Pyright & TextWorld Isolation**: `[tool.pyright]` runs in `typeCheckingMode = "strict"`. Isolate all `import textworld` statements strictly inside `src/env/textworld_adapter.py` and `src/env/game_builder.py` behind the typed `TextGameEnv` `Protocol` (`src/env/protocol.py`), keeping narrow `# pyright: ignore[reportMissingImports, reportMissingTypeStubs]` comments confined to that boundary (necessary because `textworld` is skipped on `win32` and ships without stubs).
- **End-to-End Pydantic v2 Contracts**: Define all cross-cutting domain data exchange objects and tool argument schemas in `src/core/types.py` as frozen Pydantic v2 models (`ConfigDict(frozen=True, extra="forbid")`).
- **Course Model Contract & No Silent Failover**: Read `COURSE_MODEL`, `COURSE_BASE_URL`, and `COURSE_API_KEY` exclusively in `src/core/settings.py`. Never silently fail over across models or serving backends during evaluation sweeps; record exact serving provenance (`model`, `backend_tag`, `quantization`) in every trace and reject mixed-backend aggregation.
- **Secret Boundary**: Never commit `.env` or log `COURSE_API_KEY` into traces or console output.
- **Logging Discipline (`src/core/logging.py`)**: `src/__init__.py` attaches `logging.NullHandler()` to logger `"src"`. Call `setup_logging()` strictly inside CLI `main()` entry points, routing logs to `sys.stderr` so `sys.stdout` remains clean for tables and pipes. Never call `print()` in library code paths.
- **Inform 7 Escaping Gotcha**: When generating adversarial `.z8` worlds (`WP-03`), strip/forbid raw `"`, `[`, `]`, `<`, and `>` in `EntityInfo.desc` because TextWorld interpolates descriptions verbatim into Inform 7 string literals (`CouldNotCompileGameError`) and `TWInform7` parses `<description>...</description>` tags at runtime. Also clone clean games via `Game.deserialize(clean_game.serialize())` (never shallow `Game.copy()`).

## Testing Rules

1. Default tests must run 100% offline: no network requests, no API keys, no GPU requirements, and no live LLM calls.
2. Temporary files must be written strictly to `tmp_path` (or `tmp_workspace`); tests must never mutate tracked `eval/` or `results/` directories.
3. Prefer constructor dependency injection (fake LLM client, `MockTextGameEnv`) over patching deep internals.
4. Use `hypothesis` property-based tests for parsers, prompt-injection sanitizers, policy validators, and statistical math.
5. Modules in José's non-blocking track (`WP-J1`–`WP-J5`) must remain 100% pure Python with zero `textworld` imports so their tests execute cleanly on any OS.
6. Keep modules concise (150–250 lines target, 300-line ceiling) and include clear failure messages on assertions.

## Style & Workflow

- **No Emojis**: Zero emojis across code, docstrings, comments, CLI output, markdown docs, commits, and PRs.
- **Docstrings**: Google-style English docstrings on all public modules, classes, and functions.
- **Git**: Trunk-based development with short-lived branches (`feat/wp-*`, `fix/*`) merged into `master` after `./run check` and `./run check-cov`.
- **Synchronized Docs**: Update `README.md`, `AGENTS.md`, and `Docs/implementation_plan.md` in the same commit that closes a work package.
