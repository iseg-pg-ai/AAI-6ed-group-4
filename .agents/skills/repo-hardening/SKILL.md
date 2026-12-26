---
name: repo-hardening
description: "Pre-merge Python hardening, <= 300-line module decomposition, strict Pyright/Windows portability fixes, and WP-17 clean-room reproducibility audits for AAI-6ed-group-4. Use when reviewing/hardening branches, splitting > 250-line src/**/*.py modules, fixing symlink/Settings/Pyright issues, or auditing Dockerfile/README/fresh-clone reproducibility before tagging final. Do not use for analyzing JSONL evaluation shards (eval-forensics) or drafting report prose/charts (report-and-visuals)."
---

# Skill: repo-hardening

## 1. Proven `<= 300`-Line Split Patterns (`tests/test_smoke.py:122-129`)

When a `src/**/*.py` module approaches 300 lines, decompose along proven boundaries with backward-compatible re-exports and atomic test import updates:
- Frozen contracts & literals -> `*_types.py` or `*_fields.py`
- Argument parsing & `main()` -> `*_cli.py`
- Pure formatting / text rendering -> `*_render.py`

## 2. Recurring Hardening Checklist (Git-Verified Regressions)

- **Symlink & Sandbox I/O:** Route JSONL/SHA-256 paths through `src/core/io.py` (`O_NOFOLLOW`, intermediate-component symlink checks, LF endings).
- **Windows Portability:** Never import `textworld` outside `src/env/{textworld_adapter,game_builder}.py`; in tests, wrap symlinks via `try_symlink_or_skip()` inside dedicated `test_*_rejects_symlinks` functions (`tests/conftest.py`).
- **Settings & Numeric Hygiene:** Isolate `Settings` with `env_file=None` in tests; keep CLI exits `ValidationError`-safe; enforce `allow_inf_nan=False` and `< 1e-12` / `'-0.000'` float-dust clamping.

## 3. Test Discipline & Verification Gate

- Reuse `FakeLLMClient` (`tests/fakes.py`) and typed factories (`tests/factories.py`); maintain Hypothesis tests on parsers, sanitizers, policies, and stats; never weaken assertions to turn a test green.
- Run the full gate before handoff to `reviewer`:

```bash
./run check && ./run check-cov && ./run check-eval && ./run audit && ./run hooks
```

## 4. `WP-17` Clean-Room Reproducibility Checklist

- Verify `Dockerfile`, `docker-compose.yml`, `.devcontainer/devcontainer.json`, `.env.example`, and `README.md` commands match live `pyproject.toml` Poe tasks across Linux, WSL2, Windows (`run.bat`), and Docker.
- Confirm `.env`, model weights, and private notes remain excluded/unlogged, and confirm all 5 verification gates pass in a clean environment prior to tagging `final`.
