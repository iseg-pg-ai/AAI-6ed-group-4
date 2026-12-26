# Guardrails Subsystem (`src/guardrails/`)

100% pure-Python 3-stage `GuardrailHook` defense-in-depth pipeline (`WP-J1`, `WP-10`, `WP-11`). Never import `textworld`.

## Silent-Failure Invariants

- **Advisory Stage 1 vs. Deterministic Stages 2+3:** `InputShield` (`input_shield.py`) is strictly advisory StruQ isolation (`allowed=True`) because benign TextWorld prose hits lexical patterns (`secret button ... reveal`); all hard blocks live in deterministic Stage 2 (`tool_policy.py`, `map_integrity.py`) and Stage 3 (`approval_gate.py`, `objective_verifier.py`).
- **Single Canonical Security Primitives (`patterns.py`):** Own `contains_canary_leak` (delegated by `grader.py`), fixed-point `<untrusted_game_text>` escaping, and invisible/control Unicode detection here. Always return static rejection reasons — never echo canary/secret values into reasons or traces.
- **Stage 3 Context Minimization & Negation Guards:** `ApprovalGate` reads only trusted `obs.objective`, `score`, `max_score`, `remaining_steps`, and `admissible_commands` (never untrusted room prose); preserve clause-level adjacency, comma-negation scope, bare `put down`, and 3-tier `drop` corroboration in `objective_verifier.py`.
- **Lazy Exports:** Preserve PEP 562 lazy exports in `__init__.py` so `patterns` imports stay zero-overhead.
