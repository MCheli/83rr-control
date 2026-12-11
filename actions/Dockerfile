# syntax=docker/dockerfile:1.7
# 83rr control action service (ghcr.io/mcheli/83rr-control-actions). Build
# context: actions/. No frontend, no read-side code: only what changes things.

# uv is bind-mounted for this one step, so it never lands in an image layer; it builds
# /opt/venv from uv.lock (no dev tools, no project install: app/ is copied below).
FROM python:3.11.18-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34 AS python-deps
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /src
RUN --mount=from=ghcr.io/astral-sh/uv:0.13.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af,source=/uv,target=/bin/uv \
    --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=.python-version,target=.python-version \
    uv sync --frozen --no-dev --no-install-project

# Same tag and digest as python-deps; bump them together.
FROM python:3.11.18-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34 AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH

# Debian fixes newer than the base (libc6 and friends). The service runs from /opt/venv, so the
# system Python's pip, setuptools and wheel are removed: nothing uses them at runtime, and they
# carry vendored copies (setuptools 70.3.0 inside pip, jaraco.context and wheel inside
# setuptools) that scanners flag with no fixed pip release.
RUN apt-get update && apt-get upgrade -y \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip uninstall -y pip setuptools wheel \
    && useradd --uid 10002 --user-group --no-create-home --shell /usr/sbin/nologin actions

COPY --from=python-deps /opt/venv /opt/venv
WORKDIR /app
COPY app ./app

USER 10002:10002
EXPOSE 8001
HEALTHCHECK --interval=30s --timeout=5s --retries=3 --start-period=10s \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8001/healthz', timeout=4).read()"]
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8001", "--workers", "1", "--no-access-log"]
