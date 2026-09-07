#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname -- "$SCRIPT_DIR")"
COMPOSE_FILE="${COMPOSE_FILE:-$PROJECT_ROOT/deploy/docker-compose.yml}"
ENV_FILE="${ENV_FILE:-$PROJECT_ROOT/deploy/.env}"
POSTGRES_DB="${POSTGRES_DB:-huahai_iot}"
POSTGRES_USER="${POSTGRES_USER:-huahai_owner}"
BACKUP_ROOT="${POSTGRES_BACKUP_DIR:-/data/backups/postgresql}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
OSS_UPLOAD_ENABLED="${OSS_UPLOAD_ENABLED:-0}"

die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

for command_name in docker flock; do
  command -v "$command_name" >/dev/null 2>&1 || die "required command not found: $command_name"
done
if command -v sha256sum >/dev/null 2>&1; then
  SHA256_COMMAND=(sha256sum)
elif command -v shasum >/dev/null 2>&1; then
  SHA256_COMMAND=(shasum -a 256)
else
  die "required checksum command not found: sha256sum or shasum"
fi
[[ -f "$COMPOSE_FILE" ]] || die "compose file not found: $COMPOSE_FILE"
[[ -f "$ENV_FILE" ]] || die "environment file not found: $ENV_FILE"
[[ "$RETENTION_DAYS" =~ ^[0-9]+$ ]] || die "BACKUP_RETENTION_DAYS must be a non-negative integer"
[[ "$OSS_UPLOAD_ENABLED" =~ ^[01]$ ]] || die "OSS_UPLOAD_ENABLED must be 0 or 1"

install -d -m 0700 -- "$BACKUP_ROOT"
exec 9>"$BACKUP_ROOT/.backup.lock"
flock -n 9 || die "another PostgreSQL backup is already running"

timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
final_file="$BACKUP_ROOT/${POSTGRES_DB}_${timestamp}.dump"
partial_file="$(mktemp "$BACKUP_ROOT/.${POSTGRES_DB}_${timestamp}.partial.XXXXXX")"

cleanup() {
  rm -f -- "$partial_file"
}
trap cleanup EXIT INT TERM

# The password stays inside the container secret file. A temporary pgpass file
# is created in the container and never appears in command arguments or logs.
docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" exec -T postgres sh -eu -c '
  pgpass_file="$(mktemp)"
  cleanup_pgpass() { rm -f -- "$pgpass_file"; }
  trap cleanup_pgpass EXIT INT TERM
  chmod 600 "$pgpass_file"
  password="$(tr -d "\r\n" < /run/secrets/postgres_superuser_password)"
  [ -n "$password" ] || { echo "empty PostgreSQL secret" >&2; exit 1; }
  printf "127.0.0.1:5432:%s:%s:%s\n" "$POSTGRES_DB" "$POSTGRES_USER" "$password" > "$pgpass_file"
  unset password
  PGPASSFILE="$pgpass_file" pg_dump \
    --host=127.0.0.1 \
    --username="$POSTGRES_USER" \
    --dbname="$POSTGRES_DB" \
    --format=custom \
    --compress=9 \
    --no-owner \
    --no-acl
' > "$partial_file"

[[ -s "$partial_file" ]] || die "pg_dump produced an empty archive"
docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" exec -T postgres \
  pg_restore --list < "$partial_file" >/dev/null

mv -- "$partial_file" "$final_file"
(cd "$BACKUP_ROOT" && "${SHA256_COMMAND[@]}" "$(basename -- "$final_file")") > "${final_file}.sha256"
trap - EXIT INT TERM

find "$BACKUP_ROOT" -maxdepth 1 -type f \
  \( -name "${POSTGRES_DB}_*.dump" -o -name "${POSTGRES_DB}_*.dump.sha256" \) \
  -mtime "+$RETENTION_DAYS" -delete

if [[ "$OSS_UPLOAD_ENABLED" == "1" ]]; then
  printf 'ERROR: local backup completed, but OSS upload is only an interface placeholder in v1.\n' >&2
  printf 'Archive retained at: %s\n' "$final_file" >&2
  exit 78
fi

printf 'PostgreSQL backup complete: %s\n' "$final_file"
printf 'Checksum: %s\n' "${final_file}.sha256"
