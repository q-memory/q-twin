#!/usr/bin/env bash
# Run the engine locally, every step in one go. Safe to run again: each step is skipped when already done.
#
#   scripts/dev.sh                  # database, .env, migrations, examples, worker, then the engine on :8001
#   scripts/dev.sh --run-examples   # the same, and queue every ready study of the examples for the worker
#
# Steps:
#   1. .venv with the engine and its tools (make install), if missing
#   2. the local PostgreSQL container on 127.0.0.1:5433 (make db), if not running
#   3. a database of its own for development, qtwin_dev (the tests empty the database `qtwin` on every run)
#   4. .env from .env.example, pointed at qtwin_dev, if there is no .env (an existing .env is never changed)
#   5. the migrations (make migrate)
#   6. the example projects from QTWIN_EXAMPLES_DIR into the read-only workspace `_examples`
#   7. with --run-examples: queue their studies
#   8. the worker in the background, the engine in the foreground: http://127.0.0.1:8001/docs and /redoc
#      (Authorize with the QTWIN_ENGINE_TOKEN of .env). Ctrl-C stops both.
set -euo pipefail

cd "$(dirname "$0")/.."

PORT=8001
DB_CONTAINER=qtwin-test-db
DEV_DB=qtwin_dev
DEV_URL="postgresql+psycopg://qtwin:qtwin@localhost:5433/${DEV_DB}"

RUN_EXAMPLES=0
for arg in "$@"; do
  case "$arg" in
    --run-examples) RUN_EXAMPLES=1 ;;
    -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg (see --help)" >&2; exit 2 ;;
  esac
done

step() { printf '\n== %s\n' "$*"; }

if ss -ltn 2>/dev/null | grep -q ":${PORT} "; then
  echo "port ${PORT} is already in use: stop the engine that runs there first" >&2
  exit 1
fi

step "1. Python environment"
if [ -x .venv/bin/python ]; then echo "ok: .venv"; else make install; fi

step "2. Database container"
if docker ps --format '{{.Names}}' | grep -qx "${DB_CONTAINER}"; then
  echo "ok: ${DB_CONTAINER} is running"
else
  make db
fi
for _ in $(seq 1 30); do
  docker exec "${DB_CONTAINER}" pg_isready -U qtwin -q && break
  sleep 1
done
docker exec "${DB_CONTAINER}" pg_isready -U qtwin -q || { echo "the database did not start" >&2; exit 1; }

step "3. Development database ${DEV_DB}"
if docker exec "${DB_CONTAINER}" psql -U qtwin -d qtwin -tAc "SELECT 1 FROM pg_database WHERE datname='${DEV_DB}'" | grep -q 1; then
  echo "ok: ${DEV_DB} exists"
else
  docker exec "${DB_CONTAINER}" psql -U qtwin -d qtwin -qc "CREATE DATABASE ${DEV_DB}"
  echo "created ${DEV_DB}"
fi

step "4. Settings (.env)"
if [ -f .env ]; then
  echo "ok: .env exists (left as it is)"
else
  sed "s#^QTWIN_ENGINE_DATABASE_URL=.*#QTWIN_ENGINE_DATABASE_URL=${DEV_URL}#" .env.example > .env
  echo "created .env from .env.example, database ${DEV_DB}"
fi
set -a
# shellcheck disable=SC1091
. ./.env
set +a
mkdir -p "${QTWIN_DATA:-data}"

step "5. Migrations"
.venv/bin/alembic upgrade head

step "6. Example projects (${QTWIN_EXAMPLES_DIR:-fixtures/engine/examples})"
.venv/bin/python -m engine.examples load "${QTWIN_EXAMPLES_DIR:-fixtures/engine/examples}"

if [ "${RUN_EXAMPLES}" = 1 ]; then
  step "7. Queue the examples' studies"
  .venv/bin/python -m engine.examples run
fi

step "8. Worker and engine"
.venv/bin/python -m engine.worker &
WORKER=$!
stop() {
  kill -INT "${WORKER}" 2>/dev/null || true
  wait "${WORKER}" 2>/dev/null || true
}
trap stop EXIT INT TERM
echo "worker started (pid ${WORKER})"
echo "engine: http://127.0.0.1:${PORT}/docs and /redoc (Authorize with QTWIN_ENGINE_TOKEN from .env). Ctrl-C stops both."
.venv/bin/uvicorn engine.app:create_app --factory --reload --host 127.0.0.1 --port "${PORT}"
