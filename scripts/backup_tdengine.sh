#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname -- "$SCRIPT_DIR")"
COMPOSE_FILE="${COMPOSE_FILE:-$PROJECT_ROOT/deploy/docker-compose.yml}"
ENV_FILE="${ENV_FILE:-$PROJECT_ROOT/deploy/.env}"
TDENGINE_DATABASE="${TDENGINE_DATABASE:-huahai_telemetry}"
BACKUP_ROOT="${TDENGINE_BACKUP_DIR:-/data/backups/tdengine}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
OSS_UPLOAD_ENABLED="${OSS_UPLOAD_ENABLED:-0}"

die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

safe_remove_partial_dir() {
  local target="${1:-}"
  case "$target" in
    "$BACKUP_ROOT"/.partial_*)
      [[ -d "$target" ]] && find "$target" -depth -delete
      ;;
    '') ;;
    *) die "refusing to remove unexpected path: $target" ;;
  esac
}

for command_name in docker flock tar; do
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
flock -n 9 || die "another TDengine backup is already running"

timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
partial_dir="$BACKUP_ROOT/.partial_${TDENGINE_DATABASE}_${timestamp}"
archive_file="$BACKUP_ROOT/${TDENGINE_DATABASE}_${timestamp}.tar.gz"
partial_archive="${archive_file}.partial"

cleanup() {
  safe_remove_partial_dir "$partial_dir"
  rm -f -- "$partial_archive" "${partial_archive}.sha256"
}
trap cleanup EXIT INT TERM

mkdir -m 0700 -- "$partial_dir"
container_output="/backup/$(basename -- "$partial_dir")"

# taosdump's documented safe password mode is an interactive prompt. The secret
# is piped from Docker's mounted secret file; it never appears in argv or logs.
docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" exec -T \
  -e TDENGINE_DATABASE="$TDENGINE_DATABASE" \
  -e TDENGINE_OUTPUT="$container_output" \
  tdengine sh -eu -c '
    password="$(tr -d "\r\n" < /run/secrets/tdengine_root_password)"
    [ -n "$password" ] || { echo "empty TDengine secret" >&2; exit 1; }
    printf "%s\n" "$password" | taosdump \
      --host=127.0.0.1 \
      --user=root \
      --password \
      --databases="$TDENGINE_DATABASE" \
      --outpath="$TDENGINE_OUTPUT"
    unset password
  '

find "$partial_dir" -type f -size +0c -print -quit | grep -q . \
  || die "taosdump produced no non-empty backup files"

tar -C "$BACKUP_ROOT" -czf "$partial_archive" "$(basename -- "$partial_dir")"
[[ -s "$partial_archive" ]] || die "TDengine archive is empty"
mv -- "$partial_archive" "$archive_file"
(cd "$BACKUP_ROOT" && "${SHA256_COMMAND[@]}" "$(basename -- "$archive_file")") > "${archive_file}.sha256"
safe_remove_partial_dir "$partial_dir"
trap - EXIT INT TERM

find "$BACKUP_ROOT" -maxdepth 1 -type f \
  \( -name "${TDENGINE_DATABASE}_*.tar.gz" -o -name "${TDENGINE_DATABASE}_*.tar.gz.sha256" \) \
  -mtime "+$RETENTION_DAYS" -delete

if [[ "$OSS_UPLOAD_ENABLED" == "1" ]]; then
  printf 'ERROR: local backup completed, but OSS upload is only an interface placeholder in v1.\n' >&2
  printf 'Archive retained at: %s\n' "$archive_file" >&2
  exit 78
fi

printf 'TDengine backup complete: %s\n' "$archive_file"
printf 'Checksum: %s\n' "${archive_file}.sha256"
