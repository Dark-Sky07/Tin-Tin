# TinTin VPN Bot - production image
FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Asia/Tehran

WORKDIR /app

# ca-certificates: TLS to panels/gateways; tzdata: correct expiry/reminder dates
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl tzdata \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
COPY scripts/healthcheck.py ./scripts/healthcheck.py

# Persisted volumes: SQLite DB, encrypted backups, auto-generated secret key
VOLUME ["/app/data", "/app/backups", "/app/.secrets"]
ENV DATABASE_URL=sqlite:////app/data/tintin.db \
    BACKUP_DIR=/app/backups \
    SECRETS_DIR=/app/.secrets

# Run unprivileged
RUN useradd --create-home --uid 10001 tintin \
    && mkdir -p /app/data /app/backups /app/.secrets \
    && chown -R tintin:tintin /app
USER tintin

# Ask the running process (real DB round-trip), not the environment.
HEALTHCHECK --interval=60s --timeout=10s --start-period=40s --retries=3 \
    CMD ["python", "scripts/healthcheck.py"]

CMD ["python", "-m", "app.main"]
