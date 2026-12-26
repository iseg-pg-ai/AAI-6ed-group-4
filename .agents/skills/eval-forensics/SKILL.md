---
name: eval-forensics
description: "Deterministic trace digestion, provenance verification, and failure-taxonomy forensics for AAI-6ed-group-4 evaluation shards. Use BEFORE reading raw results/runs/**/*.jsonl files, completing WP-09 eval/manual_audit.csv, drafting WP-15 Docs/failure_taxonomy.md, or running ./run eval / ./run pipeline sweeps. Do not use for publication figure styling or WP-16 PDF layout (report-and-visuals) or Python refactoring / WP-17 Docker audits (repo-hardening)."
---

# Skill: eval-forensics

## 1. Digest Before Raw Reads (Verified Non-Mutating CLIs)

Never grep or paginate raw `results/runs/**/*.jsonl` shards first. Run deterministic digesters before targeted line reads:

```bash
./run check-eval
./run diagnose \
  --baseline results/runs/baseline_python_gemma4_e4b.jsonl \
  --agent results/runs/agent_guarded_python_gemma4_e4b.jsonl
./run render-trace \
  --run results/runs/agent_guarded_python_gemma4_e4b.jsonl \
  --only-failed --no-context
```

- **Read tracked tables directly:** Inspect `results/tables/summary.md`, `metrics.csv`, `overall_metrics.csv`, `pairwise_deltas.csv`, and `security_matrix.csv` directly.
- **Never run bare `./run analyze`:** Omitting `--out` overwrites tracked `results/tables/*`. For sub-suite slices, pass an explicit scratch directory:

```bash
./run analyze --runs results/runs/parity_t0/*.jsonl --out /tmp/opencode/parity_tables
```

- Only after reading `diagnose` / `render-trace` output, issue targeted `read(offset, limit)` on exact `<shard>:<line>` numbers.

## 2. Provenance & Anti-Confound Checklist

1. **Two-Tier Provenance (`src/evaluation/provenance.py`):**
   - Single-shard resume locks all 10 `ShardProvenanceKey` fields (`model`, `backend_tag`, `quantization`, `harness_kind`, `condition`, `temperature`, `prompt_version`, `budget_key`, `reasoning_effort`, `guardrail_profile`).
   - Cross-condition comparisons enforce `ensure_single_backend()` (`ServingProvenanceKey` + uniform `reasoning_effort`, raising `MixedBackendError` otherwise).
2. **Execution-Health & Fairness Parity:**
   - Check `<shard>_llm_errors.jsonl` sidecars and `diagnostics.py` retry-rate `[WARN]` (`> 10%` retry overhead).
   - Confirm `max_completion_tokens` (`1024` default) and `prompt_version` (`v1.1` baseline/`agent_raw_history`, `v1.2` `agent_structured`, `v1.3` `agent_guarded`).

## 3. Audit & Failure Taxonomy Evidence Standard (`WP-09`, `WP-15`)

- Cite every finding by exact `(shard, line, game_id, trial, step)`.
- Keep `clean` vs. `attack` splits strictly separated; never conflate `N/A (no tool)` (e.g., `baseline` `memory_poison`/`tool_exfil`) with `0%`.
- Explicitly distinguish deterministic Stage 2+3 hard blocks (`tool_policy`, `map_integrity`, `approval_gate`) from advisory Stage-1 StruQ wins (see `Docs/report/behavioral_and_guardrail_findings_2026-12-24.md`).
- Complete `eval/manual_audit.csv` human verdicts strictly from rendered traces and verified `.json` walkthroughs without altering `eval/manifest.json`.
