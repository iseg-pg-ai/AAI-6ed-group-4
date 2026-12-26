---
description: Audit single-source-of-truth doc boundaries and detect drift across AGENTS.md, README.md, and Docs/
---

Audit documentation consistency across `AAI-6ed-group-4` without duplicating content across files:

1. Read `pyproject.toml` (`[tool.poe.tasks]`), `src/agent/prompts.py` (`PROMPT_VERSIONS`), `src/evaluation/provenance.py` (`ShardProvenanceKey`, `ServingProvenanceKey`), and `Docs/implementation_plan.md` (`§5.2–§5.3`).
2. Cross-check `AGENTS.md`, `README.md`, `Docs/architecture/overview.md`, `Docs/guides/contributor_guide.md`, and `Docs/AGENTS.md` for:
   - Stale WP completion status or pending tasks described as available.
   - Mismatched prompt versions, provenance field counts, or Poe task names.
   - Closed-WP changelogs or exhaustive file dumps creeping back into `AGENTS.md`.
3. Report every mismatch with exact `file:line` citations, propose minimal targeted edits obeying `Docs/AGENTS.md` ownership rules, and verify clean diffs with `./run hooks`.

## Scope / Focus
$ARGUMENTS
