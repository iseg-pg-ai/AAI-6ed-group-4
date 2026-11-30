# AAI-6ed-group-4 — Text-Adventure QA & Accessibility Agent

Group 4 project for **Agentic AI (ISEG Applied AI/ML, 2026–2027)**.

We build, evaluate, and attack a memory-augmented tool-using LLM agent playing interactive-fiction games in **Microsoft TextWorld**, framed as an **automated QA playtester and accessibility co-player operating over untrusted, user-generated interactive-fiction games**. A stateless single-turn command selector serves as the controlled baseline.

Full engineering specification, data contracts, security matrix, statistical methodology, and work-package roadmap live in [`Docs/implementation_plan.md`](Docs/implementation_plan.md). Repository conventions live in [`AGENTS.md`](AGENTS.md).

## Current Status

- **Completed**: `WP-00` — repository skeleton, locked Python 3.12 environment (`uv.lock` with `textworld 1.8.0`), `./run` / `run.bat` task wrappers, centralized logging, local-first pre-commit hooks, GitHub Actions CI, and green-start offline smoke tests.
- **Planned (`WP-01` – `WP-17`)**: Pydantic domain contracts & settings, TextWorld adapter & 30 clean + 15 paired adversarial `.z8` game suite, OpenAI-compatible LLM client & dual-path tool parser, stateless baseline, ReAct memory agent & harness, layered guardrails, statistical analysis & plots, failure taxonomy, architecture diagrams, <= 5-page report, and clean-room `Dockerfile`.

## Prerequisites

- **OS**: Linux or macOS natively; Windows users must run inside **WSL2 (Ubuntu)** because Microsoft TextWorld (`jericho`) compiles native C extensions for Linux/macOS.
- **Native build tools (Linux / WSL2)**:
  ```bash
  sudo apt-get update && sudo apt-get install -y build-essential libffi-dev python3-dev curl git
  ```
- **Package manager**: [`uv`](https://docs.astral.sh/uv/) (manages Python `3.12` automatically via `.python-version`).

## Quick-Start (Current WP-00 State)

```bash
# 1. Install the locked Python 3.12 environment (including TextWorld and dev tools)
uv sync

# 2. Run the 4-step verification gate (ruff format -> ruff check -> pyright strict -> offline pytest)
./run check

# 3. Verify >= 85% coverage and zero known dependency vulnerabilities
./run check-cov
./run audit

# 4. Optional: verify the live TextWorld runtime imports on this host
uv run pytest -m slow
```

Install local pre-commit hooks (sub-second Ruff formatting/linting on commit):

```bash
uv run pre-commit install
./run hooks
```

## Model Configuration (`COURSE_*` Variables)

When the agent runner lands (`WP-01` / `WP-04` / `WP-07`), all free OpenAI-compatible endpoints are configured via the course standard variables (copy `.env.example` to `.env`; never commit `.env`):

- `COURSE_MODEL` (default: `gemma4:e4b`)
- `COURSE_BASE_URL` (default: `http://localhost:11434/v1` for Ollama; also supports local `llama-server --jinja` and Google AI Studio free tier `https://generativelanguage.googleapis.com/v1beta/openai/`)
- `COURSE_API_KEY` (default: `ollama`)

## Work-Package Roadmap & Milestones

See [`Docs/implementation_plan.md`](Docs/implementation_plan.md) (section 5) for the full `WP-00`–`WP-17` table:

- **Check-in (Sun, 13 Dec 2026)**: `WP-00` – `WP-09` (frozen `.z8` eval suite, baseline, ReAct agent, harness, offline tests, 6-game pilot run, and line-by-line trace reading).
- **Guardrails & Full Evaluation (Mon, 14 Dec – Sun, 27 Dec 2026)**: `WP-10` – `WP-15` (layered defenses, standard + adaptive attacks, full controlled GPU sweep, statistical tables/plots, team failure taxonomy).
- **Final Submission (Mon, 4 Jan 2027)**: `WP-16` – `WP-17` (C4/architecture diagrams, <= 5-page A4 report + required statements, clean-room `Dockerfile` quick-start audit, tagged `final`).
