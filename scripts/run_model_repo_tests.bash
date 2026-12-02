#!/usr/bin/env bash
set -euo pipefail
SERVICE_DIR="${1:?service directory is required}"
CONTAINER="gen3-ai-model-repo-test-${RANDOM}-${RANDOM}"
WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/gen3-ai-model-repo-tests.XXXXXX")"
PG_PORT="$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()')"
APP_PORT="$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()')"
APP_PID=""
cleanup() {
    status=$?
    set +e
    if [[ -n "${APP_PID}" ]]; then
        kill "${APP_PID}" 2>/dev/null
        wait "${APP_PID}" 2>/dev/null
    fi
    docker rm -f "${CONTAINER}" >/dev/null 2>&1
    rm -rf "${WORK_DIR}"
    exit "${status}"
}
trap cleanup EXIT
docker run --rm -d --name "${CONTAINER}" -e POSTGRES_USER=model_repo_test -e POSTGRES_PASSWORD=model_repo_test -e POSTGRES_DB=model_repo_test -p "127.0.0.1:${PG_PORT}:5432" postgres:16-alpine >/dev/null
for _ in {1..60}; do PGPASSWORD=model_repo_test pg_isready -h 127.0.0.1 -p "${PG_PORT}" -U model_repo_test >/dev/null 2>&1 && break; sleep 1; done
PGPASSWORD=model_repo_test pg_isready -h 127.0.0.1 -p "${PG_PORT}" -U model_repo_test >/dev/null
export PGHOST=127.0.0.1 PGPORT="${PG_PORT}" PGUSER=model_repo_test PGPASSWORD=model_repo_test PGDATABASE=model_repo_test DB_MIGRATION_USER=model_repo_test DB_MIGRATION_PASSWORD=model_repo_test
export GEN3_AI_MODEL_REPO_TEST_DATABASE_URL="postgresql://model_repo_test:model_repo_test@127.0.0.1:${PG_PORT}/model_repo_test" # pragma: allowlist secret
export GEN3_AI_MODEL_REPO_TEST_ADMIN_DATABASE_URL="postgresql://model_repo_test:model_repo_test@127.0.0.1:${PG_PORT}/postgres" # pragma: allowlist secret
dbmate -u "${GEN3_AI_MODEL_REPO_TEST_DATABASE_URL}?sslmode=disable" --schema-file "${WORK_DIR}/schema.sql" -d "${SERVICE_DIR}/db/migrations" --wait up
export DEBUG=false DEBUG_SKIP_AUTH=true STORAGE_PROVIDER=local LOCAL_STORAGE_PATH="${WORK_DIR}/storage" PROMETHEUS_MULTIPROC_DIR="${WORK_DIR}/metrics" ENABLE_OPENTELEMETRY_TRACES=false
mkdir -p "${LOCAL_STORAGE_PATH}" "${PROMETHEUS_MULTIPROC_DIR}"
export GEN3_AI_MODEL_REPO_TEST_URL="http://127.0.0.1:${APP_PORT}"
export HF_ENDPOINT="${GEN3_AI_MODEL_REPO_TEST_URL}" HF_HUB_DISABLE_IMPLICIT_TOKEN=true HF_HUB_DISABLE_XET=true
(cd "${SERVICE_DIR}" && uv run uvicorn gen3_ai_model_repo.main:app_instance --host 127.0.0.1 --port "${APP_PORT}") >"${WORK_DIR}/service.log" 2>&1 & APP_PID=$!
for _ in {1..60}; do curl --fail --silent "${GEN3_AI_MODEL_REPO_TEST_URL}/_status" >/dev/null 2>&1 && break; sleep 1; done
curl --fail --silent "${GEN3_AI_MODEL_REPO_TEST_URL}/_status" >/dev/null || { cat "${WORK_DIR}/service.log"; exit 1; }
# Shared PostgreSQL/service state is serial; independent tests remain xdist-compatible when invoked directly.
cd "${SERVICE_DIR}"
uv run pytest --color=yes -n 0 . -vv
