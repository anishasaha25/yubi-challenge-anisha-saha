# syntax=docker/dockerfile:1
# Reproducible build: base images pinned by digest, Python deps pinned by uv.lock
# (exact versions + sha256 hashes, installed with --frozen so the lock cannot drift).

FROM ghcr.io/astral-sh/uv:0.13.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af AS uv

# ---- runtime: production image (engine + REST API, no test tooling) ----------
FROM python:3.12.16-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS runtime
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:${PATH}" \
    PYTHONHASHSEED=0 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /app
# Dependency layer first: cached unless the lockfile changes.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
COPY data ./data
RUN uv sync --frozen --no-dev
RUN useradd --create-home --uid 10001 engine && chown -R engine /app
USER engine
EXPOSE 8000
CMD ["bondengine", "serve", "--host", "0.0.0.0", "--port", "8000"]

# ---- eval (default target): runtime + test suite; runs everything end to end -
# Runs as root on purpose: it is an ephemeral CI container that writes reports
# into a bind-mounted ./out, which the Docker daemon creates root-owned on Linux.
FROM runtime AS eval
USER root
RUN uv sync --frozen --group dev --no-install-project
COPY tests ./tests
COPY scripts ./scripts
RUN uv sync --frozen --group dev
CMD ["sh", "scripts/run_all.sh"]
