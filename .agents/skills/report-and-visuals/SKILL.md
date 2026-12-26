---
name: report-and-visuals
description: "Publication Matplotlib figure craft, dual-theme Mermaid/C4 architecture diagrams, and WP-15/WP-16 academic report authoring for AAI-6ed-group-4. Use when editing src/evaluation/plots*.py, creating Docs/architecture/* diagrams, or writing/auditing Docs/failure_taxonomy.md and the <= 5-page A4 WP-16 PDF report + mandatory statements. Do not use for debugging raw JSONL shards or running sweeps (eval-forensics) or code/Docker hardening (repo-hardening)."
---

# Skill: report-and-visuals

## 1. Strict Data-to-Prose Provenance

- Trace every win rate, CI, `pass@k`/`pass^k`, ASR, FPR, token/wall-time total, and episode quote verbatim to committed `results/tables/**`, `results/runs/**`, or `Docs/report/behavioral_and_guardrail_findings_2026-12-24.md`.
- Never invent or hand-round metrics inconsistently; keep `clean` vs. `attack` splits and `N/A (no tool)` explicit.
- Disclose architectural boundaries honestly: Stage-1 benign prose flags (`8/90` clean episodes, `0` blocks) and `redteam_blind` non-topological `update_notes` reliance on StruQ prompting rather than Stage-2 regex blocking.

## 2. Matplotlib Publication Contract (`src/evaluation/plots_common.py`)

- Enforce headless `matplotlib.use("Agg")` and emit paired **300-DPI PNG + SVG** outputs (`generate_all_figures()`).
- Keep canonical `CONDITION_COLORS` and condition ordering consistent across `fig1`–`fig4`.
- Enforce `split == "clean"` filtering on capability plots (`fig1`–`fig3`), aligned zero-cap markers, and non-overlapping callouts.

## 3. Dual-Theme Mermaid & C4 Diagrams (`Docs/architecture/`)

- Use `fill:transparent` with high-contrast strokes (`classDef ... fill:transparent,stroke:...`) so diagrams stay legible in both light and dark viewers.
- Export the compiled 7-node LangGraph `StateGraph` offline via `export_langgraph_mermaid()` (`src/agent/langgraph_harness.py`) rather than hand-drawing divergent node edges.

## 4. `WP-16` Hard Report Rubric (`Docs/implementation_plan.md:681-683`)

- **Format:** `<= 5` pages A4, `>= 11 pt` body font, `2 cm` margins, zero emojis.
- **Five Required Pillars:** `Formalise`, `Build`, `Measure`, `Attack`, and `Situate` (explicitly covering Feng et al. autonomy levels, monitoring signals, handover triggers, Santoni de Sio & Mecacci responsibility gaps, and TextWorld-to-production transfer limits).
- **Outside Page Limit:** Ungraded reference appendices plus mandatory **Contributions**, **AI use** (tools, contributions, relevant prompts), and **Models and cost** (models, providers, quantizations, versions, dates, total tokens/calls/wall time, zero-spend confirmation).
