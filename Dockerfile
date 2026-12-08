# syntax=docker/dockerfile:1.7

# ---- Stage 1: generate the Nuxt site ----
FROM node:24.22.3-alpine AS frontend-build
WORKDIR /app/frontend
COPY frontend/ ./
RUN npm ci --no-audit --no-fund && npm run build && node scripts/check-build.mjs

# ---- Stage 2: Python deps ----
FROM python:3.11.18-slim AS python-deps
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1
COPY backend/requirements.txt /tmp/requirements.txt
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install pip==26.3 \
    && /opt/venv/bin/pip install -r /tmp/requirements.txt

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
