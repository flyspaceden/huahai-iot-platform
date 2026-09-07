#!/usr/bin/env bash
set -Eeuo pipefail

umask 077

PROJECT_ROOT="${PROJECT_ROOT:-/opt/huahai-iot-platform}"
ENV_FILE="$PROJECT_ROOT/deploy/.env"
UNIT_SOURCE="$PROJECT_ROOT/deploy/huahai-iot.service.example"
UNIT_TARGET="/etc/systemd/system/huahai-iot.service"
SERVICE_USER="huahai-iot"
APP_SECRET_DIR="${APP_SECRET_DIR:-/opt/huahai-iot/app-secrets}"
AUDIT_DIR="${AUDIT_DIR:-/data/audit/huahai-service-install-20260831}"
CONFIRMATION="${CONFIRM_HUAHAI_SERVICE_INSTALL:-}"

die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

require_preconditions() {
  [[ "$CONFIRMATION" == "CREATE_USER_AND_START_LOOPBACK_SERVICE" ]] ||
    die "set CONFIRM_HUAHAI_SERVICE_INSTALL=CREATE_USER_AND_START_LOOPBACK_SERVICE"
  [[ "${EUID:-$(id -u)}" -eq 0 ]] || die "run as root"
  [[ -x "$PROJECT_ROOT/.venv/bin/huahai-iot" ]] || die "application runtime is missing"
  [[ -f "$ENV_FILE" && -f "$UNIT_SOURCE" ]] || die "service deployment files are missing"
  ! getent passwd "$SERVICE_USER" >/dev/null || die "service user already exists"
  [[ ! -e "$UNIT_TARGET" ]] || die "systemd unit already exists"
  [[ ! -e "$AUDIT_DIR" ]] || die "service audit directory already exists"

  grep -Fxq 'HUAI_API_HOST=127.0.0.1' "$ENV_FILE" || die "API host is not explicit loopback"
  grep -Fxq 'HUAI_API_PORT=8080' "$ENV_FILE" || die "API port is not fixed"
  grep -Fxq 'HUAI_TCP_HOST=127.0.0.1' "$ENV_FILE" || die "TCP host is not explicit loopback"
  grep -Fxq 'HUAI_TCP_PORT=10010' "$ENV_FILE" || die "TCP port is not fixed"
  grep -Fxq 'HUAI_ENABLE_CONTROL_API=false' "$ENV_FILE" || die "control API is not disabled"

  [[ "$(docker inspect huahai-iot-postgres-1 --format '{{.State.Health.Status}}')" == "healthy" ]] ||
    die "PostgreSQL is not healthy"
  [[ "$(docker inspect huahai-iot-tdengine-1 --format '{{.State.Health.Status}}')" == "healthy" ]] ||
    die "TDengine is not healthy"
  if ss -lnt | grep -Eq ':(8080|10010)[[:space:]]'; then
    die "application listener already exists"
  fi
}

archive_preinstall_metadata() {
  install -d -o root -g root -m 0700 "$AUDIT_DIR"
  stat -c '%n %U:%G %a %s bytes' \
    /opt/huahai-iot/secrets/postgres_superuser_password \
    /opt/huahai-iot/secrets/postgres_runtime_password \
    /opt/huahai-iot/secrets/tdengine_root_password \
    /opt/huahai-iot/secrets/test_ingest_token \
    > "$AUDIT_DIR/secret-metadata-before.txt"
  sha256sum "$UNIT_SOURCE" "$ENV_FILE" > "$AUDIT_DIR/deployment-files-before.sha256"
  chmod 0600 "$AUDIT_DIR/secret-metadata-before.txt" "$AUDIT_DIR/deployment-files-before.sha256"
}

create_service_identity() {
  useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin "$SERVICE_USER"
  install -d -o "$SERVICE_USER" -g "$SERVICE_USER" -m 0700 "$APP_SECRET_DIR"
  install -o "$SERVICE_USER" -g "$SERVICE_USER" -m 0600 \
    /opt/huahai-iot/secrets/postgres_runtime_password \
    "$APP_SECRET_DIR/postgres_runtime_password"
  install -o "$SERVICE_USER" -g "$SERVICE_USER" -m 0600 \
    /opt/huahai-iot/secrets/tdengine_root_password \
    "$APP_SECRET_DIR/tdengine_root_password"
  install -o "$SERVICE_USER" -g "$SERVICE_USER" -m 0600 \
    /opt/huahai-iot/secrets/test_ingest_token \
    "$APP_SECRET_DIR/test_ingest_token"
  local canonical
  for canonical in postgres_superuser_password postgres_runtime_password tdengine_root_password test_ingest_token; do
    [[ "$(stat -c '%U:%G:%a' "/opt/huahai-iot/secrets/$canonical")" == "root:root:600" ]] ||
      die "canonical secret metadata changed: $canonical"
  done
}

install_and_start_service() {
  install -o root -g root -m 0644 "$UNIT_SOURCE" "$UNIT_TARGET"
  systemd-analyze verify "$UNIT_TARGET"
  systemctl daemon-reload
  systemctl enable --now huahai-iot.service

  local active=""
  for _attempt in $(seq 1 60); do
    active="$(systemctl is-active huahai-iot.service || true)"
    [[ "$active" == "active" ]] && break
    [[ "$active" == "failed" ]] && {
      journalctl -u huahai-iot.service -n 120 --no-pager >&2 || true
      die "huahai-iot service failed"
    }
    sleep 1
  done
  [[ "$active" == "active" ]] || die "huahai-iot service activation timeout"

  local endpoints_ready=0
  for _attempt in $(seq 1 60); do
    if curl --fail --silent --show-error http://127.0.0.1:8080/healthz >/dev/null 2>&1 &&
       curl --fail --silent --show-error http://127.0.0.1:8080/readyz >/dev/null 2>&1; then
      endpoints_ready=1
      break
    fi
    [[ "$(systemctl is-active huahai-iot.service || true)" != "failed" ]] || {
      journalctl -u huahai-iot.service -n 120 --no-pager >&2 || true
      die "huahai-iot service failed before endpoints became ready"
    }
    sleep 1
  done
  [[ "$endpoints_ready" -eq 1 ]] || die "health and readiness endpoint timeout"
  ss -lnt | grep -Eq '127\.0\.0\.1:8080[[:space:]]' || die "API loopback listener missing"
  ss -lnt | grep -Eq '127\.0\.0\.1:10010[[:space:]]' || die "test TCP loopback listener missing"
  if ss -lnt | grep -Eq '(^|[[:space:]])(0\.0\.0\.0|\[::\]):(8080|10010)[[:space:]]'; then
    die "application listener is wildcard-bound"
  fi
}

require_preconditions
archive_preinstall_metadata
create_service_identity
install_and_start_service
printf 'HUAI_LOOPBACK_APPLICATION_SERVICE_STARTED\n'
