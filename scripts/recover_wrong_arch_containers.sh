#!/usr/bin/env bash
set -Eeuo pipefail

umask 077

PROJECT_ROOT="${PROJECT_ROOT:-/opt/huahai-iot-platform}"
COMPOSE_FILE="$PROJECT_ROOT/deploy/docker-compose.yml"
ENV_FILE="$PROJECT_ROOT/deploy/.env"
PROVISION_SCRIPT="$PROJECT_ROOT/scripts/provision_ecs_databases.sh"
CONFIRMATION="${CONFIRM_FAILED_CONTAINER_RENAME:-}"

FAILED_POSTGRES="huahai-iot-postgres-1"
FAILED_TDENGINE="huahai-iot-tdengine-1"
AUDIT_POSTGRES="huahai-iot-postgres-1-failed-arm64-20260831"
AUDIT_TDENGINE="huahai-iot-tdengine-1-failed-arm64-20260831"

die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

require_confirmation() {
  [[ "$CONFIRMATION" == "RENAME_AND_START_AMD64" ]] ||
    die "set CONFIRM_FAILED_CONTAINER_RENAME=RENAME_AND_START_AMD64"
  [[ "${EUID:-$(id -u)}" -eq 0 ]] || die "run as root"
}

container_status() {
  docker inspect "$1" --format '{{.State.Status}}'
}

container_architecture() {
  local image_id
  image_id="$(docker inspect "$1" --format '{{.Image}}')"
  docker image inspect "$image_id" --format '{{.Architecture}}'
}

verify_preconditions() {
  [[ -x "$PROVISION_SCRIPT" ]] || die "provision script is missing"
  [[ -f "$COMPOSE_FILE" && -f "$ENV_FILE" ]] || die "compose files are missing"

  [[ "$(container_status "$FAILED_POSTGRES")" == "exited" ]] ||
    die "failed PostgreSQL container is not stopped"
  [[ "$(container_status "$FAILED_TDENGINE")" == "exited" ]] ||
    die "failed TDengine container is not stopped"
  [[ "$(container_architecture "$FAILED_POSTGRES")" == "arm64" ]] ||
    die "failed PostgreSQL container is not ARM64"
  [[ "$(container_architecture "$FAILED_TDENGINE")" == "arm64" ]] ||
    die "failed TDengine container is not ARM64"

  ! docker inspect "$AUDIT_POSTGRES" >/dev/null 2>&1 ||
    die "PostgreSQL audit container name already exists"
  ! docker inspect "$AUDIT_TDENGINE" >/dev/null 2>&1 ||
    die "TDengine audit container name already exists"

  [[ "$(docker image inspect postgres:16.15-bookworm --format '{{.Architecture}}/{{.Os}}')" == "amd64/linux" ]] ||
    die "official PostgreSQL tag is not AMD64"
  [[ "$(docker image inspect tdengine/tsdb:3.4.1.6 --format '{{.Architecture}}/{{.Os}}')" == "amd64/linux" ]] ||
    die "official TDengine tag is not AMD64"

  [[ -z "$(find /data/postgresql -mindepth 1 -print -quit)" ]] ||
    die "PostgreSQL data directory is not empty"
  [[ -z "$(find /data/tdengine/data -mindepth 1 -print -quit)" ]] ||
    die "TDengine data directory is not empty"

  local secret
  for secret in \
    /opt/huahai-iot/secrets/postgres_superuser_password \
    /opt/huahai-iot/secrets/postgres_runtime_password \
    /opt/huahai-iot/secrets/tdengine_root_password; do
    [[ -s "$secret" ]] || die "secret is missing: $secret"
    [[ "$(stat -c '%a' "$secret")" == "600" ]] || die "secret mode is unsafe: $secret"
  done

  if ss -lnt | grep -Eq ':(5432|6030|6041)[[:space:]]'; then
    die "a database listener already exists"
  fi
}

rename_with_rollback() {
  local rename_stage=0

  rollback_rename() {
    if ((rename_stage >= 1)) && docker inspect "$AUDIT_POSTGRES" >/dev/null 2>&1; then
      docker rename "$AUDIT_POSTGRES" "$FAILED_POSTGRES" || true
    fi
  }
  trap rollback_rename ERR

  docker rename "$FAILED_POSTGRES" "$AUDIT_POSTGRES"
  rename_stage=1
  docker rename "$FAILED_TDENGINE" "$AUDIT_TDENGINE"
  rename_stage=2

  trap - ERR
}

verify_audit_containers() {
  [[ "$(container_status "$AUDIT_POSTGRES")" == "exited" ]] ||
    die "PostgreSQL audit container is not stopped"
  [[ "$(container_status "$AUDIT_TDENGINE")" == "exited" ]] ||
    die "TDengine audit container is not stopped"
  [[ "$(container_architecture "$AUDIT_POSTGRES")" == "arm64" ]] ||
    die "PostgreSQL audit container lost ARM64 evidence"
  [[ "$(container_architecture "$AUDIT_TDENGINE")" == "arm64" ]] ||
    die "TDengine audit container lost ARM64 evidence"
}

require_confirmation
verify_preconditions
rename_with_rollback
verify_audit_containers
ALLOW_IMAGE_PULL=0 EXPECTED_IMAGE_ARCH=amd64 "$PROVISION_SCRIPT"
printf 'HUAI_AMD64_DATABASES_STARTED_AFTER_AUDIT_RENAME\n'
