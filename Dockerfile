FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

# Native build dependencies required to compile TextWorld / jericho C extensions
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential libffi-dev python3-dev curl git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYRIGHT_PYTHON_CACHE_DIR="/opt/pyright-cache" \
    PATH="/app/.venv/bin:$PATH"

# Install locked dependencies first for clean Docker layer caching (no BuildKit-only --mount flags)
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --locked --no-install-project

COPY . .
RUN uv sync --locked && uv run pyright --version && chmod -R a+rX /opt/pyright-cache && rm -rf /root/.cache/uv

ENTRYPOINT []
CMD ["./run", "check"]
