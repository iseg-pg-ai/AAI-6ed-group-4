# Agent & Harness Subsystem (`src/agent/`)

Stateless baseline, structured ReAct agent, dual plain-Python/LangGraph harnesses, spatial memory, sandboxed tools, and live TUI viewers.

## Package Map
- **Policies & Prompts:** `prompts.py`, `baseline.py`, `react_agent.py`.
- **Memory & Tools:** `memory.py`, `memory_render.py`, `tools.py`.
- **Dual Harnesses:** `contracts.py`, `steps.py`, `trace_builder.py`, `harness.py`, `langgraph_nodes.py`, `langgraph_harness.py`.
- **Viewers & CLI:** `ascii_map.py`, `watch.py`, `play_cli.py`.

## Silent-Failure Invariants
- **Dual-Harness Parity:** `run_episode()` (`harness.py`) and `run_episode_langgraph()` (`langgraph_harness.py`) MUST execute the exact same pure step functions in `steps.py` over direct `openai` (`LLMClient`), setting `recursion_limit = max_steps * 8 + 10` (`compute_recursion_limit`), `harness_kind="langgraph"` provenance normalization, and offline `export_langgraph_mermaid()`.
- **Live Observer Isolation:** `on_step(LiveStepEvent)` feeds `-v` and `--tui=fow`/`--tui=god` without ever mutating `EpisodeTrace`.
- **Prompt-Version & Baseline Fairness Lock:** `PROMPT_VERSIONS` (`prompts.py`) maps `baseline` & `agent_raw_history` to `"v1.1"` (keep byte-identical), `agent_structured` to `"v1.2"`, and `agent_guarded` to `"v1.3"`. Enforce `assert_policy_budget_parity()` on `max_completion_tokens`.
- **SpatialMemory Eviction & Sandbox I/O:** Keep `_completed_turns` eviction-proof and reserve `>= 64` chars for `render_for_prompt()` (`memory_render.py`); persist `file_qa_report` strictly through `src/core/io.py` (`resolve_sandboxed_jsonl_path`, `O_NOFOLLOW`, LF).
