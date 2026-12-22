# AAI-6ed-group-4 — Autonomous Text-Adventure QA Agent

Group 4 project for **Agentic AI (ISEG Applied AI/ML, 2026–2027)** — Vítor Antunes, José Galão, Raquel Rocha.

We build, evaluate, and attack an autonomous tool-using LLM agent playing procedurally generated interactive-fiction games in **Microsoft TextWorld**, evaluated through the real-world lens of an **automated QA playtester operating over untrusted, user-generated text games**. A stateless single-turn command selector serves as the controlled baseline, and we evaluate both a **plain Python harness** and a **thin LangGraph state-graph harness** directly over the OpenAI SDK (with Pydantic v2 schemas and JSONL tracing).

- Engineering specification & WP contracts: [`Docs/implementation_plan.md`](Docs/implementation_plan.md)
- Architecture overview & diagrams: [`Docs/architecture/overview.md`](Docs/architecture/overview.md)
- Contributor & onboarding guide: [`Docs/guides/contributor_guide.md`](Docs/guides/contributor_guide.md)
- Submitted proposal: [`Docs/proposal-final.pdf`](Docs/proposal-final.pdf)
- Repository conventions & invariants: [`AGENTS.md`](AGENTS.md)

## Quick-Start (3 Steps — Teaching Staff & Local Demo)

```bash
# 1. Install locked Python 3.12 environment (Linux/macOS/WSL2; on Windows use Docker or .\run.bat)
uv sync

# 2. Configure the free OpenAI-compatible endpoint (Ollama, llama-server, or Google AI Studio)
cp .env.example .env   # set COURSE_MODEL, COURSE_BASE_URL, COURSE_API_KEY

# 3. Verify offline tests and run one frozen TextWorld task (or the full pipeline)
./run check
./run play --game clean_easy_01 --condition agent_structured -v
./run pipeline --pilot   # one-command end-to-end sweep + reports + charts + failed traces
```

## Current Status

- **Completed**: `WP-00`, `WP-00b`, `WP-01`, `WP-J1`, `WP-J2`, `WP-J3`, `WP-J4`, `WP-J5`, `WP-02`, `WP-03`, `WP-04`, `WP-05`, `WP-06`, `WP-07`, `WP-08`, `WP-10`, `WP-11`, `WP-11b` (`src/agent/langgraph_nodes.py`, `src/agent/langgraph_harness.py` — thin stateless 7-node LangGraph `StateGraph` parity harness over shared `steps.py` functions, offline `export_langgraph_mermaid()`, and `--harness langgraph` CLI wiring), plus `WP-09` execution-health diagnostics (`src/evaluation/diagnostics.py`, `src/evaluation/diagnostics_cli.py` / `./run diagnose`), the stratified 10-game `eval/manual_audit.csv` template, and one-shot pipeline orchestration (`src/core/server_process.py`, `src/evaluation/pipeline*.py` / `./run pipeline` with automatic `llama-server` lifecycle management). WP-J2 adds `src/evaluation/validate_eval.py` / `./run check-eval` for manifest schema, artifact hashes, clean/attack pair integrity, and corpus summaries. WP-J3 adds `src/evaluation/trace_viewer.py` / `./run render-trace` for JSONL-to-Markdown transcripts and loop warnings. WP-J4 adds `src/evaluation/stats.py` / `./run analyze` for confidence intervals, pass@k/pass^k metrics, and code-generated CSV/Markdown reports; aggregation and serialization internals live in `stats_aggregate.py`, `stats_security.py`, `stats_cli.py`, and `stats_report.py`. WP-J5 adds `src/evaluation/plots.py` (`plots_common.py`, `plots_metrics.py`, `plots_security.py`) / `generate_all_figures()` for four headless charts, each saved as 300-DPI PNG and SVG. Both `StatelessBaseline` and `ReActAgent` share `DEFAULT_MAX_COMPLETION_TOKENS = 1024` (`PROMPT_VERSION = "v1.1"`) with attempt-level truncation telemetry and 2-tier provenance locking (`ShardProvenanceKey` + `ServingProvenanceKey`).
- **Planned (`WP-09` human audit completion and `WP-14` – `WP-17`)**: Complete human verdicts in `eval/manual_audit.csv` + Check-in status (`WP-09`), controlled full GPU sweeps (`WP-14`), failure taxonomy (`WP-15`), C4/report PDF (`WP-16`), and clean-room `final` tag audit (`WP-17`).

---

## Choose Your Setup

Pick whichever path matches your laptop and work package:

| Track / Goal | Recommended Setup | Needs TextWorld? |
|---|---|---|
| **José's track (`WP-J1`–`WP-J5`) on Windows** | **Option 1: Native Windows** (zero Docker/WSL required) | No — 100% pure Python |
| **Windows needing full TextWorld / `.z8` games** | **Option 2: Docker Desktop** (1-click VS Code Dev Container or 3 CLI commands) | Yes (inside container) |
| **Windows wanting native Linux speed** | **Option 3: WSL2 (Ubuntu)** | Yes |
| **Linux / macOS** | **Option 4: Native Linux / macOS** | Yes |

### Option 1 — Native Windows (Fastest for `WP-J1` – `WP-J5`, No WSL/Docker)

`pyproject.toml` skips `textworld` automatically on `win32`, so you can develop, lint, type-check, and run offline `pytest` tests natively in Windows PowerShell:

```powershell
# 1. Install uv (once per machine)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"

# 2. Clone, sync Python 3.12 + dev tools, and verify everything passes
git clone git@github.com:iseg-pg-ai/AAI-6ed-group-4.git
cd AAI-6ed-group-4
uv sync
.\run.bat check
.\run.bat check-cov
```

*(Note: in Windows `cmd.exe` you can type `run check` directly; in PowerShell use `.\run.bat check` or `uv run poe check`.)*

### Option 2 — Windows + Docker Desktop (Full Linux + TextWorld, Zero WSL Setup)

If you want to run live TextWorld `.z8` games or mirror the exact CI/grading Linux environment on Windows:

1. Install **Docker Desktop** for Windows and start it.
2. **Easiest (1-click in VS Code):** Install the **Dev Containers** extension, open the cloned repository folder in VS Code, and click **Reopen in Container** when prompted (or `Ctrl+Shift+P` -> `Dev Containers: Reopen in Container`). VS Code opens straight inside a pre-built Linux Python 3.12 + TextWorld workspace with Ruff and Pyright ready.
3. **Or from PowerShell (3 commands):**
   ```powershell
   docker compose build
   docker compose run --rm dev ./run check
   docker compose run --rm dev bash
   ```
   - To test live TextWorld inside the container: `docker compose run --rm dev ./run test-slow`
   - **Host Ollama tip:** `docker-compose.yml` maps `host.docker.internal`, so set `COURSE_BASE_URL=http://host.docker.internal:11434/v1` in `.env` when running Ollama on Windows.

### Option 3 — Windows + WSL2 (Ubuntu)

If you prefer a full native Linux terminal on Windows:

```powershell
# 1. In an Administrator PowerShell (reboot if WSL was not previously installed):
wsl --install -d Ubuntu
```

Inside the **Ubuntu** terminal:

```bash
# 2. Install C build headers needed by TextWorld / jericho
sudo apt-get update && sudo apt-get install -y build-essential libffi-dev python3-dev curl git

# 3. Install uv
curl -LsSf https://astral.sh/uv/install.sh | sh
exec $SHELL

# 4. IMPORTANT: Clone inside the Linux filesystem (~/Projects/...), NEVER under /mnt/c/...
#    (Git/uv/pytest are 5-10x slower across /mnt/c and line endings/permissions break.)
mkdir -p ~/Projects && cd ~/Projects
git clone git@github.com:iseg-pg-ai/AAI-6ed-group-4.git
cd AAI-6ed-group-4

# 5. Sync environment, run checks, and open VS Code connected to WSL
uv sync
./run check
code .
```

### Option 4 — Native Linux / macOS

Prerequisites: `build-essential libffi-dev python3-dev curl git` (Ubuntu/Debian) or Xcode Command Line Tools (`xcode-select --install` on macOS), plus [`uv`](https://docs.astral.sh/uv/).

```bash
uv sync
./run check
./run check-cov
./run audit
./run test-slow   # Optional: verify live TextWorld runtime imports
```

Optional local Git hooks (runs sub-second Ruff format/lint on every commit):

```bash
uv run pre-commit install
./run hooks
```

---

## Daily Contributor Workflow (`WP-J1` – `WP-J5` Complete)

Every package in José's track (`Docs/implementation_plan.md`, section 6) is pure Python, depends only on `WP-01`, and follows the same 4-step workflow as `CVGAI-6ed-group-4`:

```bash
git checkout master && git pull
git checkout -b feat/wp-j3-trace-viewer

# ... implement module + tests in tmp_path (zero textworld imports) ...

./run check       # or .\run.bat check on Windows PowerShell
./run check-cov   # must stay >= 85% across src/
```

Open a short PR (`<= ~250` lines net diff) summarizing what it does, how it was tested, and any open questions (see the checklist in `Docs/implementation_plan.md`, section 9).

---

## Model Configuration (`COURSE_*` Variables)

All free OpenAI-compatible endpoints are configured via the course standard variables in `src/core/settings.py` (copy `.env.example` to `.env`; never commit `.env`):

- `COURSE_MODEL` (default: `gemma4:e4b`)
- `COURSE_BASE_URL` (default: `http://localhost:11434/v1` for Ollama; use `http://host.docker.internal:11434/v1` from Docker; also supports local `llama-server --jinja` and Google AI Studio free tier `https://generativelanguage.googleapis.com/v1beta/openai/`)
- `COURSE_API_KEY` (default: `ollama`)

### Downloading Local GGUF Weights (for `./run serve`)

Fresh clones include an empty `models/` directory (`models/*.gguf` is git-ignored). If you run **`ollama`**, simply run `ollama pull gemma4:e4b` and skip this step. If you run local **`llama-server`** (`./run serve`), the pilot and evaluation runs use the Unsloth GGUF build of Gemma 4 E4B from Hugging Face ([`unsloth/gemma-4-E4B-it-GGUF`](https://huggingface.co/unsloth/gemma-4-E4B-it-GGUF)):

| Quantization | File Size | Recommended Hardware (`LLAMA_CTX=8192`) |
|---|---|---|
| [`gemma-4-E4B-it-UD-Q8_K_XL.gguf`](https://huggingface.co/unsloth/gemma-4-E4B-it-GGUF/blob/main/gemma-4-E4B-it-UD-Q8_K_XL.gguf) | 8.71 GB | **Official pilot/eval baseline** — GPU with >= 12 GB VRAM (`LLAMA_NGL=99`) or Apple Silicon >= 16 GB |
| [`gemma-4-E4B-it-UD-Q4_K_XL.gguf`](https://huggingface.co/unsloth/gemma-4-E4B-it-GGUF/blob/main/gemma-4-E4B-it-UD-Q4_K_XL.gguf) | 5.13 GB | 8 GB VRAM GPUs (`LLAMA_NGL=99`) or CPU with >= 12 GB RAM (`LLAMA_NGL=0`) |
| [`gemma-4-E4B-it-Q4_K_M.gguf`](https://huggingface.co/unsloth/gemma-4-E4B-it-GGUF/blob/main/gemma-4-E4B-it-Q4_K_M.gguf) | 4.98 GB | Standard 4-bit alternative for 8 GB VRAM / CPU |

```bash
# Inspect your GPU VRAM / system RAM and interactively set up models/ + .env
# (use --no-prompt or --dry-run to inspect without prompting; --yes to auto-confirm):
./run pull-model --recommend

# Download the official UD-Q8_K_XL weights into models/ (resumable + SHA-256 verified):
./run pull-model

# Or auto-select and download the best quant for your machine (use .\run.bat on Windows):
./run pull-model --quant auto --write-env

# Or download manually with curl (resumable, fails on HTTP errors):
curl -fL -C - -o models/gemma-4-E4B-it-UD-Q8_K_XL.gguf \
  https://huggingface.co/unsloth/gemma-4-E4B-it-GGUF/resolve/bfc15c382204943c3a8fff0c750b94ae2364d7a3/gemma-4-E4B-it-UD-Q8_K_XL.gguf
```

Matching `.env` settings for `./run serve` (adjust `LLAMA_MODEL_PATH`, `COURSE_QUANTIZATION`, and `LLAMA_NGL` if `--recommend` selected a smaller quant):

```ini
COURSE_MODEL=gemma4:e4b
COURSE_BASE_URL=http://127.0.0.1:8080/v1
COURSE_API_KEY=local
COURSE_QUANTIZATION=UD-Q8_K_XL
LLAMA_MODEL_PATH=models/gemma-4-E4B-it-UD-Q8_K_XL.gguf
LLAMA_NGL=99
```

## Running & Watching Episodes (`./run play` and `./run eval`)

Both `./run play` and `./run eval` stream clean final summaries to `stdout` and support live observation on `stderr` via mutually exclusive `-v`/`--verbose` and `--tui` modes:

- `-v` / `--verbose`: Streams untruncated turn-by-turn reasoning, raw model output, tool calls, guardrail decisions, and multi-line environment feedback.
- `--tui=fow`: Renders a live NetHack-style ASCII dashboard in fog-of-war mode, revealing rooms, verified exits, `#` closed/locked markers, `[?]` unexplored exits, inventory, objective, agent notes, and recent actions as the agent explores.
- `--tui=god`: Renders an omniscient NetHack-style ASCII dashboard parsed from the game's `.json` sidecar (or `MockWorldConfig`), showing all rooms, unvisited `(Room)` nodes, and live `#` door states from step 0.
- `--delay <seconds>`: Optional pause after each `--tui` frame for watching fast local GPU runs.

```bash
# Watch a single episode in fog-of-war or omniscient ASCII mode (Python or LangGraph harness)
./run play --game clean_hard_01 --condition agent_structured --tui=fow --delay 0.3
./run play --mock --harness langgraph --condition agent_guarded -v
./run play --mock --tui=god

# Run the 6-game Check-in pilot with untruncated verbose logs or live TUI
./run eval --pilot --condition agent_structured -v
./run eval --pilot --condition agent_structured --harness langgraph
./run eval --pilot --condition agent_structured --tui=fow --delay 0.2

# Run deterministic execution-health diagnostics & paired sanity diff on JSONL shards
./run diagnose \
  --baseline results/runs/baseline_python_gemma4_e4b_pilot.jsonl \
  --agent results/runs/agent_structured_python_gemma4_e4b_pilot.jsonl \
  --episode attack_medium_02
```

## Work-Package Roadmap & Milestones

See [`Docs/implementation_plan.md`](Docs/implementation_plan.md) (sections 5–6) for the full `WP-00`–`WP-17` and `WP-J1`–`WP-J5` roadmap:

- **Check-in (Sun, 13 Dec 2026)**: `WP-00` – `WP-09` (frozen `.z8` eval suite, baseline, ReAct agent, plain-Python harness, offline tests, 6-game pilot run, and line-by-line trace reading).
- **Guardrails, LangGraph Parity & Full Evaluation (Mon, 14 Dec – Sun, 27 Dec 2026)**: `WP-10` – `WP-15` + `WP-11b` (`WP-10`, `WP-11`, `WP-11b` thin LangGraph `StateGraph` harness, `WP-J2` manifest validator, `WP-J3` trace viewer, `WP-J4` statistics, and `WP-J5` publication charts are complete; remaining work includes full controlled GPU sweep and team failure taxonomy).
- **Final Submission (Mon, 4 Jan 2027)**: `WP-16` – `WP-17` (C4/architecture diagrams, <= 5-page A4 report + required statements, clean-room quick-start audit, tagged `final`).
