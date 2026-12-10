# syntax=docker/dockerfile:1

# ---- Frontend build ---------------------------------------------------------
FROM node:22-alpine AS frontend

WORKDIR /app/frontend
RUN npm install --global pnpm@10.34.9

# Cache dependencies independently of source changes.
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile

COPY frontend/ ./
RUN pnpm build

# ---- Runtime ----------------------------------------------------------------
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8000 \
    DATABASE_URL=sqlite:////app/data/cryptor.db \
    STATIC_DIR=/app/frontend/dist

WORKDIR /app/backend

RUN groupadd --gid 10001 app \
    && useradd --uid 10001 --gid app --create-home --shell /bin/false app

COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=app:app backend/app ./app
COPY --from=frontend --chown=app:app /app/frontend/dist /app/frontend/dist

# config.py creates backend/data at import time; /app/data is the volume.
RUN mkdir -p /app/backend/data /app/data /app/frontend/dist \
    && chown -R app:app /app/backend/data /app/data /app/frontend/dist

USER app
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + (os.environ.get('PORT') or '8000') + '/api/health', timeout=3).read()"

# Single worker on purpose: SQLite + in-process background sync state.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips=*"]
