# syntax=docker/dockerfile:1.7

# =============================================================================
# Stage 1: Builder — compiles/installs dependencies into an isolated virtualenv
# =============================================================================
FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libffi-dev \
    libjpeg62-turbo-dev \
    zlib1g-dev \
    libwebp-dev \
    && rm -rf /var/lib/apt/lists/*

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

WORKDIR /build
COPY pyproject.toml ./
COPY app ./app
RUN pip install --upgrade pip && pip install .

# =============================================================================
# Stage 2: Shared runtime base (non-root, lean runtime libraries)
# =============================================================================
FROM python:3.12-slim AS runtime-base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

RUN apt-get update && apt-get install -y --no-install-recommends \
    libjpeg62-turbo \
    zlib1g \
    libwebp7 \
    ffmpeg \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --system --gid 1001 appgroup \
    && useradd --system --uid 1001 --gid appgroup --home-dir /app --shell /usr/sbin/nologin appuser

WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app

RUN sed -i 's/\r$//' /app/app/entrypoint_api.sh \
    && chmod +x /app/app/entrypoint_api.sh \
    && chown -R appuser:appgroup /app

# =============================================================================
# Stage 3a: API runtime target (512 MB limit, no ffmpeg overhead)
# =============================================================================
FROM runtime-base AS api

USER appuser
EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"

ENTRYPOINT ["/app/app/entrypoint_api.sh"]

# =============================================================================
# Stage 3b: Worker runtime target (512 MB limit, includes ffmpeg for media ops)
# =============================================================================
FROM runtime-base AS worker

USER root
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && ffmpeg -version >/dev/null

USER appuser

HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \
    CMD python -m app.healthcheck_worker

CMD ["arq", "app.worker.WorkerSettings"]
