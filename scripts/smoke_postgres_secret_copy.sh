#!/usr/bin/env bash
set -Eeuo pipefail

umask 077

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname -- "$SCRIPT_DIR")"
COMPOSE_FILE="$PROJECT_ROOT/deploy/docker-compose.yml"
PROJECT_NAME="huahai-pg-secret-smoke-$$"
SMOKE_DIR="$(mktemp -d /tmp/huahai-pg-secret-smoke.XXXXXX)"
POSTGRES_PORT="${SMOKE_POSTGRES_PORT:-25432}"

case "$SMOKE_DIR" in
  /tmp/huahai-pg-secret-smoke.*) ;;
  *) printf 'unsafe temporary path\n' >&2; exit 90 ;;
esac

compose() {
  COMPOSE_PROJECT_NAME="$PROJECT_NAME" \
  POSTGRES_PASSWORD_FILE="$SMOKE_DIR/pg-super" \
  POSTGRES_RUNTIME_PASSWORD_FILE="$SMOKE_DIR/pg-runtime" \
  POSTGRES_CONTAINER_PASSWORD_FILE="$SMOKE_DIR/pg-super-container" \
  POSTGRES_RUNTIME_CONTAINER_PASSWORD_FILE="$SMOKE_DIR/pg-runtime-container" \
  TDENGINE_ROOT_PASSWORD_FILE="$SMOKE_DIR/td-root" \
  POSTGRES_DATA_DIR="$SMOKE_DIR/postgresql" \
  TDENGINE_DATA_DIR="$SMOKE_DIR/td-data" \
  TDENGINE_LOG_DIR="$SMOKE_DIR/td-log" \
  TDENGINE_BACKUP_DIR="$SMOKE_DIR/td-backup" \
  POSTGRES_HOST_PORT="$POSTGRES_PORT" \
    docker compose -f "$COMPOSE_FILE" "$@"
}

cleanup() {
  compose down >/dev/null 2>&1 || true
  find "$SMOKE_DIR" -depth -delete
}
trap cleanup EXIT INT TERM

printf 'PgSuper1!0123456789abcdef0123456789abcdef' > "$SMOKE_DIR/pg-super"
printf 'Rt1!0123456789abcdef0123456789abcdef01234567' > "$SMOKE_DIR/pg-runtime"
printf 'Aa1!0123456789abcdef0123456789abcdef01234567' > "$SMOKE_DIR/td-root"
cp "$SMOKE_DIR/pg-super" "$SMOKE_DIR/pg-super-container"
cp "$SMOKE_DIR/pg-runtime" "$SMOKE_DIR/pg-runtime-container"
chmod 0600 "$SMOKE_DIR/pg-super" "$SMOKE_DIR/pg-runtime" "$SMOKE_DIR/td-root"
# The mktemp parent is mode 0700. Read-only container copies are intentionally
# separate from the canonical 0600 application/operations files.
chmod 0444 "$SMOKE_DIR/pg-super-container" "$SMOKE_DIR/pg-runtime-container"
mkdir "$SMOKE_DIR/postgresql" "$SMOKE_DIR/td-data" "$SMOKE_DIR/td-log" "$SMOKE_DIR/td-backup"
chmod 0777 "$SMOKE_DIR/postgresql" "$SMOKE_DIR/td-data" "$SMOKE_DIR/td-log" "$SMOKE_DIR/td-backup"

compose up -d postgres

for _attempt in $(seq 1 120); do
  state="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "${PROJECT_NAME}-postgres-1" 2>/dev/null || true)"
  [[ "$state" == healthy ]] && break
  if [[ "$state" == unhealthy ]]; then
    docker logs --tail 160 "${PROJECT_NAME}-postgres-1" >&2 || true
    exit 2
  fi
  sleep 1
done
[[ "$state" == healthy ]]

compose exec -T postgres sh -ceu '
  password="$(cat /run/secrets/postgres_superuser_password)"
  PGPASSWORD="$password" psql -h 127.0.0.1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
    --set=ON_ERROR_STOP=1 --tuples-only --command \
    "SELECT current_database(), to_regclass('"'"'iot.stations'"'"'), EXISTS (SELECT 1 FROM pg_roles WHERE rolname='"'"'huahai_runtime'"'"');" \
    | grep -Eq "huahai_iot[[:space:]]*\\|[[:space:]]*iot.stations[[:space:]]*\\|[[:space:]]*t"
  unset password
'

printf 'HUAI_POSTGRES_CONTAINER_SECRET_COPY_SMOKE_PASSED\n'
