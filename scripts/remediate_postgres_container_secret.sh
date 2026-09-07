#!/usr/bin/env bash
set -Eeuo pipefail

umask 077

PROJECT_ROOT="${PROJECT_ROOT:-/opt/huahai-iot-platform}"
COMPOSE_FILE="$PROJECT_ROOT/deploy/docker-compose.yml"
ENV_FILE="$PROJECT_ROOT/deploy/.env"
PROVISION_SCRIPT="$PROJECT_ROOT/scripts/provision_ecs_databases.sh"
SECRET_DIR="${SECRET_DIR:-/opt/huahai-iot/secrets}"
CONTAINER_SECRET_DIR="${CONTAINER_SECRET_DIR:-/opt/huahai-iot/container-secrets}"
AUDIT_DIR="${AUDIT_DIR:-/data/audit/postgres-secret-permission-20260831}"
HEALTH_TIMEOUT_SECONDS="${HEALTH_TIMEOUT_SECONDS:-360}"
CONFIRMATION="${CONFIRM_POSTGRES_CONTAINER_SECRET_COPY:-}"

die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

require_confirmation() {
  [[ "$CONFIRMATION" == "CREATE_COPY_AND_RECREATE_POSTGRES" ]] ||
    die "set CONFIRM_POSTGRES_CONTAINER_SECRET_COPY=CREATE_COPY_AND_RECREATE_POSTGRES"
  [[ "${EUID:-$(id -u)}" -eq 0 ]] || die "run as root"
}

verify_preconditions() {
  [[ -x "$PROVISION_SCRIPT" ]] || die "provision script is missing"
  [[ -f "$COMPOSE_FILE" && -f "$ENV_FILE" ]] || die "compose files are missing"
  [[ "$(docker inspect huahai-iot-postgres-1 --format '{{.State.Status}}')" == "exited" ]] ||
    die "PostgreSQL container is not stopped"
  [[ "$(docker inspect huahai-iot-tdengine-1 --format '{{.State.Health.Status}}')" == "healthy" ]] ||
    die "TDengine is not healthy"
  [[ -z "$(find /data/postgresql -mindepth 1 -print -quit)" ]] ||
    die "PostgreSQL data directory is not empty"
  [[ ! -e "$CONTAINER_SECRET_DIR" ]] || die "container secret directory already exists"
  [[ ! -e "$AUDIT_DIR" ]] || die "audit directory already exists"

  local secret
  for secret in postgres_superuser_password postgres_runtime_password; do
    [[ -s "$SECRET_DIR/$secret" ]] || die "canonical secret is missing: $secret"
    [[ "$(stat -c '%U:%G:%a' "$SECRET_DIR/$secret")" == "root:root:600" ]] ||
      die "canonical secret ownership or mode is unsafe: $secret"
  done

  grep -Fxq \
    'POSTGRES_CONTAINER_PASSWORD_FILE=/opt/huahai-iot/container-secrets/postgres_superuser_password' \
    "$ENV_FILE" || die "container superuser secret path is not configured"
  grep -Fxq \
    'POSTGRES_RUNTIME_CONTAINER_PASSWORD_FILE=/opt/huahai-iot/container-secrets/postgres_runtime_password' \
    "$ENV_FILE" || die "container runtime secret path is not configured"
}

archive_failed_container_evidence() {
  install -d -o root -g root -m 0700 "$AUDIT_DIR"
  docker inspect huahai-iot-postgres-1 > "$AUDIT_DIR/container-inspect.json"
  docker logs huahai-iot-postgres-1 > "$AUDIT_DIR/container.log" 2>&1 || true
  sha256sum \
    "$AUDIT_DIR/container-inspect.json" \
    "$AUDIT_DIR/container.log" > "$AUDIT_DIR/SHA256SUMS"
  chmod 0600 "$AUDIT_DIR/container-inspect.json" "$AUDIT_DIR/container.log" "$AUDIT_DIR/SHA256SUMS"
}

create_container_secret_copies() {
  install -d -o root -g root -m 0700 "$CONTAINER_SECRET_DIR"
  install -o 999 -g 999 -m 0400 \
    "$SECRET_DIR/postgres_superuser_password" \
    "$CONTAINER_SECRET_DIR/postgres_superuser_password"
  install -o 999 -g 999 -m 0400 \
    "$SECRET_DIR/postgres_runtime_password" \
    "$CONTAINER_SECRET_DIR/postgres_runtime_password"

  [[ "$(stat -c '%U:%G:%a' "$SECRET_DIR/postgres_superuser_password")" == "root:root:600" ]] ||
    die "canonical superuser secret changed"
  [[ "$(stat -c '%U:%G:%a' "$SECRET_DIR/postgres_runtime_password")" == "root:root:600" ]] ||
    die "canonical runtime secret changed"
  [[ "$(stat -c '%u:%g:%a' "$CONTAINER_SECRET_DIR/postgres_superuser_password")" == "999:999:400" ]] ||
    die "container superuser secret copy has unsafe metadata"
  [[ "$(stat -c '%u:%g:%a' "$CONTAINER_SECRET_DIR/postgres_runtime_password")" == "999:999:400" ]] ||
    die "container runtime secret copy has unsafe metadata"
}

recreate_and_verify_postgres() {
  docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" up -d --force-recreate --pull never postgres

  local deadline=$((SECONDS + HEALTH_TIMEOUT_SECONDS))
  local health=""
  while ((SECONDS < deadline)); do
    health="$(docker inspect huahai-iot-postgres-1 --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' 2>/dev/null || true)"
    [[ "$health" == "healthy" ]] && break
    if [[ "$health" == "unhealthy" ]]; then
      docker logs --tail 160 huahai-iot-postgres-1 >&2 || true
      die "PostgreSQL became unhealthy"
    fi
    sleep 2
  done
  [[ "$health" == "healthy" ]] || die "PostgreSQL health timeout"
  [[ "$(docker inspect huahai-iot-tdengine-1 --format '{{.State.Health.Status}}')" == "healthy" ]] ||
    die "TDengine lost healthy state"

  ss -lnt | grep -Eq '127\.0\.0\.1:5432[[:space:]]' || die "PostgreSQL loopback listener missing"
  if ss -lnt | grep -Eq '(^|[[:space:]])(0\.0\.0\.0|\[::\]):5432[[:space:]]'; then
    die "PostgreSQL is wildcard-bound"
  fi

  docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" exec -T postgres sh -ceu '
    password="$(cat /run/secrets/postgres_superuser_password)"
    PGPASSWORD="$password" psql -h 127.0.0.1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
      --set=ON_ERROR_STOP=1 --tuples-only --command \
      "SELECT current_database(), to_regclass('"'"'iot.stations'"'"'), EXISTS (SELECT 1 FROM pg_roles WHERE rolname='"'"'huahai_runtime'"'"');" \
      | grep -Eq "huahai_iot[[:space:]]*\\|[[:space:]]*iot.stations[[:space:]]*\\|[[:space:]]*t"
    unset password
  '
}

require_confirmation
verify_preconditions
archive_failed_container_evidence
create_container_secret_copies
recreate_and_verify_postgres
printf 'HUAI_POSTGRES_SECRET_REMEDIATION_COMPLETE\n'
