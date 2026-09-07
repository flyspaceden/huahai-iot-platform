#!/usr/bin/env bash
set -Eeuo pipefail

umask 077

PROJECT_ROOT="${PROJECT_ROOT:-/opt/huahai-iot-platform}"
PYTHON_ROOT="${PYTHON_ROOT:-/opt/huahai-python-3.12.14}"
VENV_ROOT="$PROJECT_ROOT/.venv"
AUDIT_DIR="${AUDIT_DIR:-/data/audit/huahai-service-install-20260831}"
CONFIRMATION="${CONFIRM_RUNTIME_PERMISSION_REMEDIATION:-}"

die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

[[ "$CONFIRMATION" == "FIX_AND_RESTART_SERVICE" ]] ||
  die "set CONFIRM_RUNTIME_PERMISSION_REMEDIATION=FIX_AND_RESTART_SERVICE"
[[ "${EUID:-$(id -u)}" -eq 0 ]] || die "run as root"
getent passwd huahai-iot >/dev/null || die "service user is missing"
[[ -f /etc/systemd/system/huahai-iot.service ]] || die "systemd unit is missing"
[[ -d "$PYTHON_ROOT" && -d "$VENV_ROOT" ]] || die "runtime directories are missing"
[[ -d "$AUDIT_DIR" ]] || die "service audit directory is missing"
[[ "$(systemctl is-active huahai-iot.service || true)" == "inactive" ]] ||
  die "service must be stopped before permission remediation"

{
  namei -l "$VENV_ROOT/bin/huahai-iot"
  namei -l "$VENV_ROOT/bin/python"
  stat -c '%n %U:%G %a %A' "$PYTHON_ROOT" "$PYTHON_ROOT/bin" \
    "$PYTHON_ROOT/bin/python3.12" "$VENV_ROOT" "$VENV_ROOT/bin" "$VENV_ROOT/bin/huahai-iot"
} > "$AUDIT_DIR/runtime-permissions-before.txt"
chmod 0600 "$AUDIT_DIR/runtime-permissions-before.txt"

find "$PYTHON_ROOT" -type d -exec chmod 0555 {} +
find "$PYTHON_ROOT" -type f -perm /u=x -exec chmod 0555 {} +
find "$PYTHON_ROOT" -type f ! -perm /u=x -exec chmod 0444 {} +
find "$VENV_ROOT" -type d -exec chmod 0755 {} +
find "$VENV_ROOT" -type f -perm /u=x -exec chmod 0755 {} +
find "$VENV_ROOT" -type f ! -perm /u=x -exec chmod 0644 {} +

runuser -u huahai-iot -- "$VENV_ROOT/bin/python" --version >/dev/null
runuser -u huahai-iot -- "$VENV_ROOT/bin/huahai-iot" --help >/dev/null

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
    die "service failed after runtime permission remediation"
  fi
  sleep 1
done
[[ "$ready" -eq 1 ]] || die "service endpoints did not become ready"

ss -lnt | grep -Eq '127\.0\.0\.1:8080[[:space:]]' || die "API loopback listener missing"
ss -lnt | grep -Eq '127\.0\.0\.1:10010[[:space:]]' || die "test TCP loopback listener missing"
if ss -lnt | grep -Eq '(^|[[:space:]])(0\.0\.0\.0|\[::\]):(8080|10010)[[:space:]]'; then
  die "application listener is wildcard-bound"
fi

printf 'HUAI_RUNTIME_PERMISSIONS_FIXED_SERVICE_READY\n'
