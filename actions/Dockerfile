# syntax=docker/dockerfile:1.7
# 83rr control action service (ghcr.io/mcheli/83rr-control-actions). Build
# context: actions/. No frontend, no read-side code: only what changes things.

FROM python:3.11.18-slim AS python-deps
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1
COPY requirements.txt /tmp/requirements.txt
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install pip==26.3 \
    && /opt/venv/bin/pip install -r /tmp/requirements.txt

FROM python:3.11.18-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH

RUN apt-get update && apt-get upgrade -y \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir pip==26.3 \
    && useradd --uid 10002 --user-group --no-create-home --shell /usr/sbin/nologin actions

COPY --from=python-deps /opt/venv /opt/venv
WORKDIR /app
COPY app ./app

USER 10002:10002
EXPOSE 8001
HEALTHCHECK --interval=30s --timeout=5s --retries=3 --start-period=10s \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8001/healthz', timeout=4).read()"]
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8001", "--workers", "1", "--no-access-log"]
