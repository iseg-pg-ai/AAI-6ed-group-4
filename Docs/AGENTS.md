# Documentation & Deliverable Standards (`Docs/`)

Living documentation, architecture diagrams, findings memos, and `WP-15`/`WP-16` deliverables.

## Silent-Failure Invariants

- **Single-Source-of-Truth Ownership:** `implementation_plan.md` (`§5.2–§5.3`) owns WP status/roadmap; `architecture/overview.md` owns system design & Mermaid diagrams; `guides/contributor_guide.md` owns onboarding & CLI cheatsheet; `report/behavioral_and_guardrail_findings_*.md` owns verified sweep disclosures; `failure_taxonomy.md` (`WP-15`) owns trace-cited failure categories.
- **Read-Only Archive:** `Docs/class-docs/` (gitignored instructor materials) and `Docs/proposal-final.pdf` are strictly read-only reference inputs.
- **Zero Invented Metrics:** Every metric, CI, ASR, FPR, token/wall-time total, and failure quote in `WP-15`/`WP-16` must cite committed `results/tables/**` or `results/runs/**` line numbers.
- **`WP-16` Hard Report Rubric (`implementation_plan.md:681-683`):** `<= 5` pages A4, `>= 11 pt`, `2 cm` margins; 5 method pillars (`Formalise`, `Build`, `Measure`, `Attack`, `Situate` — covering Feng et al. autonomy levels, monitoring/handover triggers, Santoni de Sio & Mecacci responsibility gaps, and TextWorld-to-production transfer limits); ungraded appendices; mandatory outside-page-limit statements (**Contributions**, **AI use**, **Models and cost** with zero-spend confirmation).
