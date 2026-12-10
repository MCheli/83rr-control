# syntax=docker/dockerfile:1.7

# ---- Stage 1: generate the Nuxt site ----
# pnpm is installed in this build stage only (same version as package.json's packageManager).
FROM node:24.23.0-alpine AS frontend-build
WORKDIR /app/frontend
RUN npm install -g --no-audit --no-fund pnpm@10.34.9
COPY frontend/ ./
RUN pnpm install --frozen-lockfile && pnpm build && node scripts/check-build.mjs

# ---- Stage 2: Python deps ----
# uv is bind-mounted for this one step, so it never lands in an image layer; it builds
# /opt/venv from backend/uv.lock (no dev tools, no project install: app/ is copied below).
FROM python:3.11.18-slim AS python-deps
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /src
RUN --mount=from=ghcr.io/astral-sh/uv:0.13.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af,source=/uv,target=/bin/uv \
    --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=backend/pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=backend/uv.lock,target=uv.lock \
    --mount=type=bind,source=backend/.python-version,target=.python-version \
    uv sync --frozen --no-dev --no-install-project

# ---- Stage 3: runtime (no compiler, no curl; runs with a read-only root fs) ----
FROM python:3.11.18-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH \
    CONTROL_STATIC_DIR=/app/static

RUN apt-get update && apt-get upgrade -y \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir pip==26.3 \
    && useradd --uid 10001 --user-group --no-create-home --shell /usr/sbin/nologin app

COPY --from=python-deps /opt/venv /opt/venv
WORKDIR /app
COPY backend/app ./app
COPY --from=frontend-build /app/frontend/.output/public ./static

USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 --start-period=10s \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).read()"]
# --proxy-headers: the MCP OAuth rate limits key on the client address from the
# edge nginx's X-Forwarded-For. Which proxies are trusted comes from
# FORWARDED_ALLOW_IPS (the Deployment sets the pod network; default 127.0.0.1).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-access-log", "--proxy-headers"]
