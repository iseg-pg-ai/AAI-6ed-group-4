# Contributor & Onboarding Guide (`AAI-6ed-group-4`)

Quick-reference guide for Group 4 contributors (Vítor, José, Raquel) and reviewers preparing for the 20% individual Q&A. For full work-package specs and MR checklists, see [`Docs/implementation_plan.md`](../implementation_plan.md) (§6 and §9).

---

## 1. 5-Minute Codebase Reading Order

Read these files in order to understand the entire end-to-end system:

1. `src/core/types.py` & `src/core/io.py` — All frozen Pydantic v2 contracts (`GameSpec`, `EnvObservation`, tool args, `TurnTrace`, `EpisodeBudget`, `EpisodeTrace`) and symlink-safe JSONL/SHA-256 helpers.
2. `src/env/protocol.py` — Typed `TextGameEnv` context-manager Protocol isolating `textworld`.
3. `src/agent/prompts.py` & `src/agent/baseline.py` — `prompt_version_for_condition()` (`"v1.1"` for `baseline`/`agent_raw_history`, `"v1.2"` for `agent_structured`, `"v1.3"` for `agent_guarded`), `AgentPolicy` Protocol, and `StatelessBaseline` (`src/agent/memory_render.py` handles priority-budgeted `SpatialMemory` rendering).
4. `src/agent/steps.py` & `src/agent/harness.py` — Pure step functions (`run_input_shield_step`, `run_think_step`, `run_tool_policy_step`, `run_approval_gate_step`, `run_execute_tool_step`) and `run_episode()`.
5. `src/guardrails/patterns.py`, `src/evaluation/grader.py`, & `src/evaluation/shard_store.py` — Pure security/canary helpers (`WP-J1`), deterministic outcome/attack grading, and 2-tier provenance-locked JSONL shards.
6. `src/evaluation/diagnostics.py` — Deterministic WP-09 execution-health telemetry (`./run diagnose`).
7. `src/evaluation/validate_eval.py` — WP-J2 evaluation manifest, artifact hash, and clean/attack pair validation (`./run check-eval`).
8. `src/evaluation/trace_viewer.py` and `src/evaluation/stats.py` — WP-J3 trace reports (`./run render-trace`) and WP-J4 statistical analysis (`./run analyze`).
9. `src/evaluation/plots.py` — WP-J5 publication charts through `generate_all_figures()`.

---

## 2. `./run` CLI Cheatsheet (`run.bat` on Windows)

| Command | Purpose |
|---|---|
| `./run check` | Format (`ruff format`), lint (`ruff check`), strict typecheck (`pyright`), and offline `pytest` |
| `./run check-cov` | Run offline `pytest` enforcing `>= 85%` branch coverage across `src/` |
| `./run audit` | Run `pip-audit` dependency CVE scan |
| `./run hooks` | Run local pre-commit hooks across all tracked files |
| `./run pull-model --recommend` | Probe RAM/VRAM, display `.env` diff, and offer interactive GGUF + `.env` setup (`--yes` / `--no-prompt`) |
| `./run pull-model` | Download & SHA-256 verify pinned GGUF weights into `models/` (`--quant auto` for hardware-matched) |
| `./run play --game` | List all available frozen manifest games (`--list-games` also works) |
| `./run play --mock --tui=god` | Play one offline mock episode with omniscient ASCII viewer |
| `./run play --game clean_easy_01 -v` | Play one frozen `.z8` game against configured `COURSE_*` endpoint |
| `./run pipeline` | Print detailed one-command pipeline usage guide (`--pilot`, `--full`, `--skip-eval`) |
| `./run pipeline --pilot` | Auto-start/reuse `llama-server`, run all runnable conditions, and generate diagnostics, tables, charts, and failed traces |
| `./run eval --pilot --condition agent_structured` | Run the 6-game Check-in pilot sweep (`--overwrite` resets shard + `_qa.jsonl`) |
| `./run diagnose --baseline <b.jsonl> --agent <a.jsonl>` | Deterministic execution-health & paired sanity diff |
| `./run check-eval` | Validate the evaluation corpus manifest, hashes, and pairs |
| `./run render-trace --run <run.jsonl> --only-failed` | Render failed JSONL episodes as Markdown with loop warnings |
| `./run analyze --help` | Generate statistical CSV and Markdown reports from evaluation shards |
| `generate_all_figures(traces, output_dir)` | Generate the four WP-J5 PNG/SVG figure pairs |

---

## 3. Single-Source-of-Truth Reuse & Lane Boundaries (`WP-J1` – `WP-J5`)

Never import `textworld` in `WP-J1`–`WP-J5` so all modules remain 100% pure Python and testable on native Windows.

| WP | Target Module | Reuse Directly (Do NOT Duplicate) | Ownership Boundary |
|---|---|---|---|
| **WP-J1** `[done]` | `src/guardrails/patterns.py` | Uses `<untrusted_game_text>` tag matching `src/agent/prompts.py`. | Owns canonical `contains_canary_leak` (already delegated by `grader.py`), `wrap_untrusted_observation`, `detect_injection_signals`, `is_inform7_safe`, `sanitize_inform7_text`. |
| **WP-J2** `[done]` | `src/evaluation/validate_eval.py` | Import `sha256_file` (`src/core/io.py`) and `GameSpec` (`src/core/types.py`). | Owns `./run check-eval` manifest, SHA-256, clean/attack pair integrity, and corpus summary. |
| **WP-J3** `[done]` | `src/evaluation/trace_viewer.py` | Import `load_episode_traces` from `src/evaluation/shard_store.py`. | Implements `./run render-trace`, `detect_action_loops()`, and narrative Markdown transcripts for `WP-15`. |
| **WP-J4** `[done]` | `src/evaluation/stats.py` + `stats_aggregate.py` + `stats_security.py` + `stats_cli.py` + `stats_report.py` | Import `MixedBackendError`, `ServingProvenanceKey`, `serving_provenance_key`, `ensure_single_backend`, and `load_episode_traces` from `src/evaluation/shard_store.py`. | Implements `./run analyze`, Wilson/bootstrap CIs, `pass@k`/`pass^k`, and generates reports in `results/tables/` (or the selected output directory). |
| **WP-J5** `[done]` | `src/evaluation/plots.py` + `plots_common.py` + `plots_metrics.py` + `plots_security.py` | Consume `WP-J4` metrics/tables/traces using headless `matplotlib.use("Agg")`. | `generate_all_figures()` writes four 300-DPI PNG + SVG pairs to the supplied output directory; capability charts (`fig1`–`fig3`) filter `split == "clean"`; no dedicated CLI task is defined. |

---

## 4. Testing Rules & Shared Helpers

- **Shared Fakes & Factories:** Import `FakeLLMClient` from `tests/fakes.py` and `make_obs`, `make_clean_spec`, `make_attack_spec`, `make_episode_trace`, `make_llm_response` from `tests/factories.py` (all strictly typed for `pyright`).
- **Windows Symlink Tests:** Never call `os.symlink(...)` directly in tests — use `try_symlink_or_skip(src, dst)` from `tests/conftest.py` inside a dedicated `test_*_rejects_symlinks` function (never inline inside a multi-behavior test).
- **Offline & Isolated:** Default tests must never touch the network, require API keys, or write outside `tmp_path`. Keep every `src/**/*.py` module `<= 300` lines (enforced by `tests/test_smoke.py`).
