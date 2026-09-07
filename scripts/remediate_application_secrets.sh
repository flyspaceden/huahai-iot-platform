#!/usr/bin/env bash
set -Eeuo pipefail

umask 077

PROJECT_ROOT="${PROJECT_ROOT:-/opt/huahai-iot-platform}"
ENV_FILE="$PROJECT_ROOT/deploy/.env"
SERVICE_USER="huahai-iot"
CANONICAL_DIR="${CANONICAL_DIR:-/opt/huahai-iot/secrets}"
APP_SECRET_DIR="${APP_SECRET_DIR:-/opt/huahai-iot/app-secrets}"
AUDIT_DIR="${AUDIT_DIR:-/data/audit/huahai-service-install-20260831}"
CONFIRMATION="${CONFIRM_APPLICATION_SECRET_REMEDIATION:-}"

die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

[[ "$CONFIRMATION" == "CREATE_APP_COPIES_AND_RESTART" ]] ||
  die "set CONFIRM_APPLICATION_SECRET_REMEDIATION=CREATE_APP_COPIES_AND_RESTART"
[[ "${EUID:-$(id -u)}" -eq 0 ]] || die "run as root"
getent passwd "$SERVICE_USER" >/dev/null || die "service user is missing"
[[ -f /etc/systemd/system/huahai-iot.service ]] || die "systemd unit is missing"
[[ -f "$ENV_FILE" ]] || die "environment file is missing"
[[ -d "$AUDIT_DIR" ]] || die "service audit directory is missing"
[[ ! -e "$APP_SECRET_DIR" ]] || die "application secret directory already exists"
[[ "$(systemctl is-active huahai-iot.service || true)" == "inactive" ]] ||
  die "service must be stopped before secret remediation"

for secret in postgres_superuser_password postgres_runtime_password tdengine_root_password test_ingest_token; do
  [[ -s "$CANONICAL_DIR/$secret" ]] || die "canonical secret is missing: $secret"
done

stat -c '%n %U:%G %a %s bytes' "$CANONICAL_DIR" "$CANONICAL_DIR"/* \
  > "$AUDIT_DIR/secret-metadata-before-app-copy.txt"
chmod 0600 "$AUDIT_DIR/secret-metadata-before-app-copy.txt"

install -d -o "$SERVICE_USER" -g "$SERVICE_USER" -m 0700 "$APP_SECRET_DIR"
for secret in postgres_runtime_password tdengine_root_password test_ingest_token; do
  install -o "$SERVICE_USER" -g "$SERVICE_USER" -m 0600 \
    "$CANONICAL_DIR/$secret" "$APP_SECRET_DIR/$secret"
done
chown root:root "$CANONICAL_DIR/postgres_runtime_password" \
  "$CANONICAL_DIR/tdengine_root_password" "$CANONICAL_DIR/test_ingest_token"
chmod 0600 "$CANONICAL_DIR/postgres_runtime_password" \
  "$CANONICAL_DIR/tdengine_root_password" "$CANONICAL_DIR/test_ingest_token"

for secret in postgres_superuser_password postgres_runtime_password tdengine_root_password test_ingest_token; do
  [[ "$(stat -c '%U:%G:%a' "$CANONICAL_DIR/$secret")" == "root:root:600" ]] ||
    die "canonical secret metadata mismatch: $secret"
done
for secret in postgres_runtime_password tdengine_root_password test_ingest_token; do
  [[ "$(stat -c '%U:%G:%a' "$APP_SECRET_DIR/$secret")" == "$SERVICE_USER:$SERVICE_USER:600" ]] ||
    die "application secret metadata mismatch: $secret"
done

env_tmp="$(mktemp /tmp/huahai-app-secret-env.XXXXXX)"
cleanup_env_tmp() {
  [[ ! -e "$env_tmp" ]] || unlink "$env_tmp"
}
trap cleanup_env_tmp EXIT INT TERM
awk '
  /^HUAI_POSTGRES_PASSWORD_FILE=/ {print "HUAI_POSTGRES_PASSWORD_FILE=/opt/huahai-iot/app-secrets/postgres_runtime_password"; next}
  /^HUAI_TDENGINE_PASSWORD_FILE=/ {print "HUAI_TDENGINE_PASSWORD_FILE=/opt/huahai-iot/app-secrets/tdengine_root_password"; next}
  /^HUAI_TEST_INGEST_TOKEN_FILE=/ {print "HUAI_TEST_INGEST_TOKEN_FILE=/opt/huahai-iot/app-secrets/test_ingest_token"; next}
  {print}
' "$ENV_FILE" > "$env_tmp"
for expected in \
  HUAI_POSTGRES_PASSWORD_FILE=/opt/huahai-iot/app-secrets/postgres_runtime_password \
  HUAI_TDENGINE_PASSWORD_FILE=/opt/huahai-iot/app-secrets/tdengine_root_password \
  HUAI_TEST_INGEST_TOKEN_FILE=/opt/huahai-iot/app-secrets/test_ingest_token; do
  grep -Fxq "$expected" "$env_tmp" || die "application secret path migration failed"
done
install -o root -g root -m 0600 "$env_tmp" "$ENV_FILE.new"
mv -f "$ENV_FILE.new" "$ENV_FILE"

td_healthy=0
for _attempt in $(seq 1 30); do
  if [[ "$(docker inspect huahai-iot-tdengine-1 --format '{{.State.Health.Status}}')" == "healthy" ]]; then
    td_healthy=1
    break
  fi
  sleep 2
done
[[ "$td_healthy" -eq 1 ]] || die "TDengine health did not recover after canonical ownership restore"

systemctl reset-failed huahai-iot.service
systemctl start huahai-iot.service
ready=0
for _attempt in $(seq 1 90); do
  if curl --fail --silent --show-error http://127.0.0.1:8080/healthz >/dev/null 2>&1 &&
     curl --fail --silent --show-error http://127.0.0.1:8080/readyz >/dev/null 2>&1; then
    ready=1
    break
  fi
  if [[ "$(systemctl is-active huahai-iot.service || true)" == "failed" ]]; then
    journalctl -u huahai-iot.service -n 160 --no-pager >&2 || true
    die "service failed after application secret remediation"
  fi
  sleep 1
done
[[ "$ready" -eq 1 ]] || die "service endpoints did not become ready"

ss -lnt | grep -Eq '127\.0\.0\.1:8080[[:space:]]' || die "API listener missing"
ss -lnt | grep -Eq '127\.0\.0\.1:10010[[:space:]]' || die "test TCP listener missing"
if ss -lnt | grep -Eq '(^|[[:space:]])(0\.0\.0\.0|\[::\]):(8080|10010)[[:space:]]'; then
  die "application listener is wildcard-bound"
fi

printf 'HUAI_APPLICATION_SECRETS_ISOLATED_SERVICE_READY\n'
