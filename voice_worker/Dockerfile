# syntax=docker/dockerfile:1

FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONPATH=/app \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

# The lockfile decides every version; --locked fails the build if it is stale.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev

# The build context is the package itself; .dockerignore trims it.
COPY . ./voice_worker

RUN useradd --create-home --uid 10001 appuser
# A number, so Kubernetes can tell it is not root.
USER 10001

# Logged at startup next to a fingerprint of the source in the image.
ARG GIT_SHA=unknown
ENV GIT_SHA=$GIT_SHA

CMD ["python", "-m", "voice_worker", "start"]
