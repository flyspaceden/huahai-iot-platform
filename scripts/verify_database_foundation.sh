#!/usr/bin/env bash
set -Eeuo pipefail

umask 077

PROJECT_ROOT="${PROJECT_ROOT:-/opt/huahai-iot-platform}"
COMPOSE_FILE="$PROJECT_ROOT/deploy/docker-compose.yml"
ENV_FILE="$PROJECT_ROOT/deploy/.env"
SECRET_DIR="${SECRET_DIR:-/opt/huahai-iot/secrets}"
CONTAINER_SECRET_DIR="${CONTAINER_SECRET_DIR:-/opt/huahai-iot/container-secrets}"
AUDIT_DIR="${AUDIT_DIR:-/data/audit/postgres-secret-permission-20260831}"

die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

[[ "${EUID:-$(id -u)}" -eq 0 ]] || die "run as root"
[[ -f "$COMPOSE_FILE" && -f "$ENV_FILE" ]] || die "compose files are missing"

[[ "$(findmnt -rn -o SOURCE /data)" == "/dev/vdb" ]] || die "unexpected /data source"
[[ "$(findmnt -rn -o FSTYPE /data)" == "ext4" ]] || die "unexpected /data filesystem"

[[ "$(docker image inspect postgres:16.15-bookworm --format '{{.Architecture}}/{{.Os}}')" == "amd64/linux" ]] ||
  die "PostgreSQL image architecture mismatch"
[[ "$(docker image inspect tdengine/tsdb:3.4.1.6 --format '{{.Architecture}}/{{.Os}}')" == "amd64/linux" ]] ||
  die "TDengine image architecture mismatch"
[[ "$(docker inspect huahai-iot-postgres-1 --format '{{.State.Health.Status}}')" == "healthy" ]] ||
  die "PostgreSQL is not healthy"
[[ "$(docker inspect huahai-iot-tdengine-1 --format '{{.State.Health.Status}}')" == "healthy" ]] ||
  die "TDengine is not healthy"

[[ "$(stat -c '%U:%G:%a' "$SECRET_DIR/postgres_superuser_password")" == "root:root:600" ]] ||
  die "canonical PostgreSQL superuser secret metadata mismatch"
[[ "$(stat -c '%U:%G:%a' "$SECRET_DIR/postgres_runtime_password")" == "root:root:600" ]] ||
  die "canonical PostgreSQL runtime secret metadata mismatch"
[[ "$(stat -c '%U:%G:%a' "$SECRET_DIR/tdengine_root_password")" == "root:root:600" ]] ||
  die "canonical TDengine secret metadata mismatch"
[[ "$(stat -c '%U:%G:%a' "$CONTAINER_SECRET_DIR")" == "root:root:700" ]] ||
  die "container secret directory metadata mismatch"
[[ "$(stat -c '%u:%g:%a' "$CONTAINER_SECRET_DIR/postgres_superuser_password")" == "999:999:400" ]] ||
  die "container PostgreSQL superuser secret metadata mismatch"
[[ "$(stat -c '%u:%g:%a' "$CONTAINER_SECRET_DIR/postgres_runtime_password")" == "999:999:400" ]] ||
  die "container PostgreSQL runtime secret metadata mismatch"

[[ -f "$AUDIT_DIR/SHA256SUMS" ]] || die "audit checksum file is missing"
(cd "$AUDIT_DIR" && sha256sum --check SHA256SUMS >/dev/null)

for port in 5432 6030 6041; do
  ss -lnt | grep -Eq "127\\.0\\.0\\.1:$port[[:space:]]" || die "loopback listener missing: $port"
done
if ss -lnt | grep -Eq '(^|[[:space:]])(0\.0\.0\.0|\[::\]):(5432|6030|6041)[[:space:]]'; then
  die "database port is wildcard-bound"
fi

docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" exec -T postgres sh -ceu '
  password="$(cat /run/secrets/postgres_superuser_password)"
  PGPASSWORD="$password" psql -h 127.0.0.1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
    --set=ON_ERROR_STOP=1 --tuples-only --command \
    "SELECT
       current_database() = '"'"'huahai_iot'"'"',
       to_regclass('"'"'iot.stations'"'"') IS NOT NULL,
       to_regclass('"'"'iot.ingest_messages'"'"') IS NOT NULL,
       EXISTS (SELECT 1 FROM pg_roles WHERE rolname='"'"'huahai_runtime'"'"'),
       (SELECT count(*) >= 5 FROM iot.stations),
       (SELECT count(*) = 48 FROM iot.metric_definitions);" \
    | grep -Eq "t[[:space:]]*\\|[[:space:]]*t[[:space:]]*\\|[[:space:]]*t[[:space:]]*\\|[[:space:]]*t[[:space:]]*\\|[[:space:]]*t[[:space:]]*\\|[[:space:]]*t"
  unset password
'

netrc_file="$(mktemp /tmp/huahai-td-verify.XXXXXX.netrc)"
cleanup_netrc() {
  [[ ! -e "$netrc_file" ]] || unlink "$netrc_file"
}
trap cleanup_netrc EXIT INT TERM
td_password="$(tr -d '\r\n' < "$SECRET_DIR/tdengine_root_password")"
[[ -n "$td_password" ]] || die "TDengine password is empty"
printf 'machine 127.0.0.1 login root password %s\n' "$td_password" > "$netrc_file"
unset td_password
chmod 0600 "$netrc_file"
td_response="$(curl --fail --silent --show-error --netrc-file "$netrc_file" \
  --data 'SHOW huahai_telemetry.STABLES' http://127.0.0.1:6041/rest/sql)"
printf '%s' "$td_response" | grep -Eq '"code"[[:space:]]*:[[:space:]]*0' || die "TDengine query failed"
printf '%s' "$td_response" | grep -Fq 'telemetry_numeric' || die "TDengine stable is missing"
unset td_response

printf 'HUAI_DATABASE_FOUNDATION_VERIFIED\n'
