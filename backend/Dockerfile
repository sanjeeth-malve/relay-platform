# Multi-stage container build for RELAY Backend API & Polling Worker
FROM python:3.11-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /build

COPY pyproject.toml requirements-prod.txt README.md ./
COPY backend ./backend
COPY scripts ./scripts

RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir --upgrade pip \
    && /opt/venv/bin/pip install --no-cache-dir --only-binary :all: -r requirements-prod.txt \
    && /opt/venv/bin/pip install --no-cache-dir --no-deps .

FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

RUN groupadd --system relay && useradd --system --gid relay --create-home relay

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY --chown=relay:relay backend ./backend
COPY --chown=relay:relay scripts ./scripts
COPY --chown=relay:relay supabase ./supabase

USER relay

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen(f\"http://127.0.0.1:{os.environ.get('PORT') or '8000'}/api/v1/health/live\", timeout=3)"]

CMD ["sh", "-c", "exec uvicorn backend.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers"]
