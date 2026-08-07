FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    AGENT_DB=/data/agent.db

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

# Dependency layer: cached until pyproject/lock change.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project --no-dev

# Application code (".dockerignore" keeps .env, .venv, .git etc. out).
COPY app ./app
COPY scripts ./scripts
COPY docs/selected_issues.json docs/test_issues.json ./docs/

RUN mkdir -p /data
VOLUME /data
EXPOSE 8000

CMD ["uv", "run", "--no-sync", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
