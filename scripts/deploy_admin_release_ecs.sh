#!/usr/bin/env bash
# Apply the reviewed administration schema and source release on the isolated
# Huahai IoT ECS. This script never creates administrators, starts services,
# changes Nginx/DNS, or touches the public dashboard.
set -Eeuo pipefail

umask 077

readonly PROJECT_ROOT="/opt/huahai-iot-platform"
readonly RELEASE_ROOT="/data/import/huahai-admin-release-20260903-v2"
readonly RELEASE_ARCHIVE="/data/import/huahai-iot-admin-phase0-6-20260903-v2.tar.gz"
readonly RELEASE_SHA256="1a2aa659dfaac2bba13c69119bee7d0a79df363bb97c64d5d1ee805e222ca412"
readonly BACKUP_FILE="/data/backups/postgresql/huahai_iot_20260903T175849Z.dump"
readonly BACKUP_ROOT="/data/backups/huahai-iot-admin"
readonly CONFIRMATION="${CONFIRM_HUAHAI_ADMIN_RELEASE:-}"

readonly -a MIGRATIONS=(
  004_admin_foundation.sql
  005_admin_rpc_rls.sql
  006_admin_phase3_rpc.sql
  007_admin_phase4_rpc.sql
  008_admin_phase5_rpc.sql
  009_admin_iam_management.sql
  010_admin_operations_readonly.sql
  011_admin_mfa_lifecycle.sql
  012_admin_calibration_write.sql
  013_admin_operations_bounded.sql
  014_admin_ingest_scope_projection.sql
)

die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

[[ "$CONFIRMATION" == "APPLY_ADMIN_RELEASE_004_014" ]] ||
  die "set CONFIRM_HUAHAI_ADMIN_RELEASE=APPLY_ADMIN_RELEASE_004_014"
[[ "${EUID:-$(id -u)}" -eq 0 ]] || die "run as root"
[[ -d "$PROJECT_ROOT" && -x "$PROJECT_ROOT/.venv/bin/python" ]] ||
  die "project runtime is missing"
[[ -d "$RELEASE_ROOT/src/huahai_iot_admin" && -f "$RELEASE_ARCHIVE" ]] ||
  die "reviewed v2 release is not staged"
[[ "$(sha256sum "$RELEASE_ARCHIVE" | cut -d' ' -f1)" == "$RELEASE_SHA256" ]] ||
  die "release archive checksum mismatch"
[[ -f "$BACKUP_FILE" && -f "$BACKUP_FILE.sha256" ]] ||
  die "verified pre-migration backup is missing"
(
  cd "$(dirname "$BACKUP_FILE")"
  sha256sum --check "$(basename "$BACKUP_FILE").sha256" >/dev/null
)

postgres_container="$(docker ps --filter label=com.docker.compose.service=postgres \
  --format '{{.ID}}' | head -1)"
[[ -n "$postgres_container" ]] || die "PostgreSQL container is not running"

psql_owner() {
  docker exec -i "$postgres_container" sh -eu -c '
    export PGPASSWORD="$(tr -d "\r\n" </run/secrets/postgres_superuser_password)"
    exec psql -X -v ON_ERROR_STOP=1 -U huahai_owner -d huahai_iot "$@"
  ' sh "$@"
}

before_counts="$(psql_owner -At -F '|' -c \
  'SELECT (SELECT count(*) FROM iot.stations),
          (SELECT count(*) FROM iot.gateways),
          (SELECT count(*) FROM iot.sensors),
          (SELECT count(*) FROM iot.ingest_messages)')"
[[ -n "$before_counts" ]] || die "could not capture pre-migration counts"

for migration in "${MIGRATIONS[@]}"; do
  migration_path="$RELEASE_ROOT/sql/postgresql/migrations/$migration"
  [[ -f "$migration_path" ]] || die "missing migration: $migration"
  psql_owner < "$migration_path"
done

applied_count="$(psql_owner -At -c \
  "SELECT count(*) FROM iam.schema_migrations
   WHERE migration_key IN (
     '004_admin_foundation','005_admin_rpc_rls','006_admin_phase3_rpc',
     '007_admin_phase4_rpc','008_admin_phase5_rpc','009_admin_iam_management',
     '010_admin_operations_readonly','011_admin_mfa_lifecycle',
     '012_admin_calibration_write','013_admin_operations_bounded',
     '014_admin_ingest_scope_projection') AND status='APPLIED'")"
[[ "$applied_count" == "11" ]] || die "not all administration migrations are APPLIED"

after_counts="$(psql_owner -At -F '|' -c \
  'SELECT (SELECT count(*) FROM iot.stations),
          (SELECT count(*) FROM iot.gateways),
          (SELECT count(*) FROM iot.sensors),
          (SELECT count(*) FROM iot.ingest_messages)')"
[[ "$after_counts" == "$before_counts" ]] ||
  die "business row counts changed during administration migration"

install -d -o root -g root -m 0700 "$BACKUP_ROOT"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
code_backup="$BACKUP_ROOT/code_before_admin_${stamp}.tar.gz"
backup_members=(src pyproject.toml deploy scripts sql)
if [[ -d "$PROJECT_ROOT/admin-web/dist/api" ]]; then
  backup_members+=(admin-web/dist/api)
fi
tar -czf "$code_backup" -C "$PROJECT_ROOT" "${backup_members[@]}"
[[ -s "$code_backup" ]] || die "code preimage backup is empty"
sha256sum "$code_backup" > "$code_backup.sha256"
tar -tzf "$code_backup" >/dev/null

tar -xzf "$RELEASE_ARCHIVE" -C "$PROJECT_ROOT" \
  --no-same-owner --no-same-permissions

for readable_tree in src deploy sql admin-web/dist/api; do
  find "$PROJECT_ROOT/$readable_tree" -type d -exec chmod 0755 {} +
  find "$PROJECT_ROOT/$readable_tree" -type f -exec chmod 0644 {} +
done
find "$PROJECT_ROOT/scripts" -type d -exec chmod 0755 {} +
find "$PROJECT_ROOT/scripts" -type f -exec chmod 0755 {} +
chmod 0644 "$PROJECT_ROOT/pyproject.toml"

while IFS= read -r released_path; do
  [[ -f "$RELEASE_ROOT/$released_path" ]] || continue
  cmp --silent "$RELEASE_ROOT/$released_path" "$PROJECT_ROOT/$released_path" ||
    die "deployed file mismatch: $released_path"
done < <(tar -tzf "$RELEASE_ARCHIVE")

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PROJECT_ROOT/src" \
  "$PROJECT_ROOT/.venv/bin/python" - <<'PY'
from argon2 import PasswordHasher
import huahai_iot_admin.production

probe = PasswordHasher().hash("release-probe")
assert PasswordHasher().verify(probe, "release-probe")
PY

printf 'HUAI_ADMIN_RELEASE_004_014_APPLIED\n'
printf 'business_counts=%s\n' "$after_counts"
printf 'code_backup=%s\n' "$code_backup"
printf 'migration_count=%s\n' "$applied_count"
