#!/usr/bin/env bash
# Install the candidate admin API unit only.  It never enables, starts, or
# reloads a service; activation is a separate, manually approved gate.
set -Eeuo pipefail

umask 077

readonly SCRIPT_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
readonly PROJECT_ROOT="/opt/huahai-iot-platform"
readonly UNIT_SOURCE="$SCRIPT_ROOT/deploy/huahai-iot-admin.service.example"
readonly NGINX_HTTP_CONTEXT_SOURCE="$SCRIPT_ROOT/deploy/nginx-admin-http-context.conf.example"
readonly NGINX_EDGE_SOURCE="$SCRIPT_ROOT/deploy/nginx-admin-edge-vhost.conf.example"
readonly NGINX_RELAY_SOURCE="$SCRIPT_ROOT/deploy/nginx-admin-relay-vhost.conf.example"
readonly NGINX_ROUTE_MAP_SOURCE="$SCRIPT_ROOT/deploy/nginx-admin-route-map.conf.example"
readonly NGINX_DEPRECATED_SOURCE="$SCRIPT_ROOT/deploy/nginx-admin-vhost.conf.example"
readonly UNIT_TARGET="/etc/systemd/system/huahai-iot-admin.service"
readonly SERVICE_USER="huahai-iot-admin"
readonly SERVICE_GROUP="huahai-iot-admin"
readonly ADMIN_ETC_DIR="/etc/huahai-iot-admin"
readonly ADMIN_ENV_FILE="$ADMIN_ETC_DIR/admin.env"
readonly ADMIN_STATIC_BUILD="$SCRIPT_ROOT/admin-web/dist/api"
readonly BACKUP_ROOT="/var/backups/huahai-iot-admin"
readonly LOCK_FILE="/run/lock/huahai-iot-admin-install.lock"
readonly ADMIN_HOSTNAME="iot-admin.huahainongke.com"

confirmation="${CONFIRM_HUAHAI_ADMIN_INSTALL:-}"
created_user=0
backup_path=""
target_had_file=0
write_armed=0

die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

warn() {
  printf 'DRY-RUN: %s\n' "$*"
}

validate_build() {
  local build_root="${1:?build path required}"
  [[ "$build_root" == */dist/api ]] || die "API build must end in admin-web/dist/api"
  [[ "$build_root" != */demo/* && "$build_root" != */demo ]] || die "demo build is forbidden"
  [[ -f "$build_root/index.html" ]] || die "API build index.html is missing: $build_root"
  grep -Fq '<meta name="huahai-admin-mode" content="api"' "$build_root/index.html" ||
    die "API build must declare meta huahai-admin-mode=api"
  ! grep -Fq '<meta name="huahai-admin-mode" content="demo"' "$build_root/index.html" ||
    die "demo artifact detected in API build"
  if grep -RIl --exclude='*.map' 'huahai-admin-mode" content="demo' "$build_root" | grep -q .; then
    die "demo artifact detected under API build"
  fi
}

validate_unit_source() {
  [[ -f "$UNIT_SOURCE" ]] || die "unit source is missing"
  grep -Fq 'User=huahai-iot-admin' "$UNIT_SOURCE" || die "unit is not isolated to the admin user"
  grep -Fq 'Group=huahai-iot-admin' "$UNIT_SOURCE" || die "unit is not isolated to the admin group"
  grep -Fq -- '--host 127.0.0.1 --port 8081' "$UNIT_SOURCE" || die "admin API must bind to 127.0.0.1:8081"
  grep -Fq 'HUAI_ADMIN_REPOSITORY=postgresql' "$UNIT_SOURCE" ||
    die "production repository mode is not fail-closed"
  grep -Fq 'huahai_iot_admin.production:create_production_admin_app' "$UNIT_SOURCE" ||
    die "unit must use the fail-closed production factory"
  ! grep -Eiq '(^|[[:space:]])(0\.0\.0\.0|\[::\])(:|[[:space:]])' "$UNIT_SOURCE" ||
    die "wildcard service bind is forbidden"
  ! grep -Eiq 'Environment=.*(PASSWORD|TOKEN|PRIVATE_KEY)=' "$UNIT_SOURCE" ||
    die "plaintext secret environment assignment is forbidden"
}

validate_nginx_source() {
  [[ -f "$NGINX_HTTP_CONTEXT_SOURCE" ]] || die "admin Nginx http-context limits file is missing"
  [[ -f "$NGINX_EDGE_SOURCE" ]] || die "admin Nginx edge vhost is missing"
  [[ -f "$NGINX_RELAY_SOURCE" ]] || die "admin Nginx relay vhost is missing"
  [[ -f "$NGINX_ROUTE_MAP_SOURCE" ]] || die "admin Nginx route map is missing"
  [[ -f "$NGINX_DEPRECATED_SOURCE" ]] || die "deprecated combined Nginx file is missing"
  grep -Fq 'limit_req_zone $binary_remote_addr zone=huahai_admin_requests:10m rate=10r/s;' "$NGINX_HTTP_CONTEXT_SOURCE" || die "admin request limit zone is missing"
  grep -Fq 'limit_conn_zone $binary_remote_addr zone=huahai_admin_connections:10m;' "$NGINX_HTTP_CONTEXT_SOURCE" || die "admin connection limit zone is missing"
  ! grep -Eq '^[[:space:]]*(server|listen)[[:space:]]' "$NGINX_HTTP_CONTEXT_SOURCE" || die "http-context file must not contain a server block"
  grep -Fq "server_name $ADMIN_HOSTNAME;" "$NGINX_EDGE_SOURCE" || die "admin hostname is not exact in edge vhost"
  grep -Fq 'listen 443 ssl;' "$NGINX_EDGE_SOURCE" || die "edge TLS listener is missing"
  grep -Fq 'proxy_pass http://172.17.228.115:18081;' "$NGINX_EDGE_SOURCE" || die "edge private relay target is missing"
  grep -Fq 'Content-Security-Policy' "$NGINX_EDGE_SOURCE" || die "CSP header is missing"
  grep -Fq 'Referrer-Policy' "$NGINX_EDGE_SOURCE" || die "referrer policy is missing"
  grep -Fq 'X-Frame-Options' "$NGINX_EDGE_SOURCE" || die "frame policy is missing"
  ! grep -Fq 'listen 172.17.228.115:18081;' "$NGINX_EDGE_SOURCE" || die "edge vhost must not bind relay listener"
  ! grep -Fq 'proxy_pass http://127.0.0.1:8081;' "$NGINX_EDGE_SOURCE" || die "edge vhost must not target API loopback"
  ! grep -Fq 'server_name huahainongke.com;' "$NGINX_EDGE_SOURCE" || die "formal website hostname is forbidden"
  grep -Fq 'listen 172.17.228.115:18081;' "$NGINX_RELAY_SOURCE" || die "private relay listener is not fixed"
  grep -Fq 'allow 172.17.228.114;' "$NGINX_RELAY_SOURCE" || die "relay source allowlist is missing"
  grep -Fq 'proxy_pass http://127.0.0.1:8081;' "$NGINX_RELAY_SOURCE" || die "relay target is not admin loopback"
  ! grep -Fq 'ssl_certificate' "$NGINX_RELAY_SOURCE" || die "relay vhost must not contain TLS"
  ! grep -Fq 'root /var/www/huahai-iot-admin' "$NGINX_RELAY_SOURCE" || die "relay vhost must not serve static files"
  ! grep -Fq "server_name $ADMIN_HOSTNAME;" "$NGINX_RELAY_SOURCE" || die "relay vhost must not be public admin hostname"
  ! grep -Eq '^[[:space:]]*(server|listen)[[:space:]]' "$NGINX_DEPRECATED_SOURCE" || die "deprecated combined vhost must remain non-installable"
  grep -Fq 'map "$request_method:$uri" $huahai_admin_route_allowed' "$NGINX_ROUTE_MAP_SOURCE" ||
    die "admin route map key is invalid"
  ! grep -Eq '~\^DELETE:' "$NGINX_ROUTE_MAP_SOURCE" || die "DELETE is forbidden in the admin route map"
}

validate_network_boundary() {
  command -v ss >/dev/null 2>&1 || return 0
  local line
  while IFS= read -r line; do
    case "$line" in
      *:5432\ *|*:6030\ *|*:6041\ *)
        case "$line" in
          *127.0.0.1:*|*\[::1\]:*) ;;
          *) die "database listener is not loopback-only: $line" ;;
        esac
        ;;
    esac
  done < <(ss -lntH 2>/dev/null || true)
}

validate_runtime_paths() {
  [[ -x "$PROJECT_ROOT/.venv/bin/uvicorn" ]] || die "uvicorn runtime is missing at $PROJECT_ROOT/.venv/bin/uvicorn"
  [[ -d "$PROJECT_ROOT/src/huahai_iot_admin" ]] || die "admin API package is missing from exact project root"
}

ensure_service_identity() {
  if getent passwd "$SERVICE_USER" >/dev/null; then
    local shell
    shell="$(getent passwd "$SERVICE_USER" | cut -d: -f7)"
    [[ "$shell" == "/usr/sbin/nologin" ]] || die "existing admin service user must be nologin"
    [[ "$(id -u "$SERVICE_USER")" -ne 0 ]] || die "admin service identity cannot be root"
    [[ "$(id -gn "$SERVICE_USER")" == "$SERVICE_GROUP" ]] ||
      die "existing admin service user must have its independent primary group"
    return 0
  fi
  useradd --system --user-group --home-dir /nonexistent --shell /usr/sbin/nologin "$SERVICE_USER"
  created_user=1
}

validate_existing_configuration() {
  [[ -f "$ADMIN_ENV_FILE" ]] || die "create the non-secret admin env file first: $ADMIN_ENV_FILE"
  local key value required_key metadata
  while IFS='=' read -r key value; do
    [[ -z "$key" || "$key" == \#* ]] && continue
    case "$key" in
      *PASSWORD*|*TOKEN*|*SECRET*)
        [[ "$key" == *_FILE ]] || die "admin.env may contain secret file paths, not secret values: $key"
        ;;
    esac
  done < "$ADMIN_ENV_FILE"
  for required_key in \
    HUAI_ADMIN_POSTGRES_DSN_FILE \
    HUAI_ADMIN_POSTGRES_PASSWORD_FILE \
    HUAI_ADMIN_TOTP_KEYS_FILE
  do
    value="$(sed -n "s|^${required_key}=||p" "$ADMIN_ENV_FILE")"
    [[ -n "$value" && "$value" == "$ADMIN_ETC_DIR"/* && "$value" != *..* ]] ||
      die "$required_key must reference an exact file below $ADMIN_ETC_DIR"
    [[ "$(readlink -f -- "$value")" == "$value" ]] || die "$required_key must not use a symlink"
    [[ -f "$value" ]] || die "$required_key file is missing"
    metadata="$(stat -c '%U:%G:%a' "$value" 2>/dev/null || true)"
    [[ "$metadata" == "$SERVICE_USER:$SERVICE_GROUP:400" ]] ||
      die "$required_key must be owned by $SERVICE_USER:$SERVICE_GROUP with mode 0400"
  done
}

preflight() {
  [[ "${HUAI_ADMIN_HOSTNAME:-$ADMIN_HOSTNAME}" == "$ADMIN_HOSTNAME" ]] ||
    die "only the exact admin hostname is accepted: $ADMIN_HOSTNAME"
  validate_unit_source
  validate_nginx_source
  validate_build "$ADMIN_STATIC_BUILD"
  validate_network_boundary
}

rollback() {
  local status=$?
  if [[ "$status" -ne 0 && "$write_armed" -eq 1 ]]; then
    if [[ "$target_had_file" -eq 1 && -n "$backup_path" && -f "$backup_path" ]]; then
      install -o root -g root -m 0644 "$backup_path" "$UNIT_TARGET" || true
    else
      unlink "$UNIT_TARGET" 2>/dev/null || true
    fi
  fi
  if [[ "$status" -ne 0 && "$created_user" -eq 1 ]]; then
    userdel "$SERVICE_USER" >/dev/null 2>&1 || true
  fi
  exit "$status"
}

dry_run() {
  printf 'HUAHAI_ADMIN_SERVICE_DRY_RUN\n'
  warn "would validate API-only build: $ADMIN_STATIC_BUILD"
  warn "would validate Nginx http-context limits, route map, edge vhost and relay vhost"
  warn "would write: $UNIT_TARGET"
  warn "would use restricted identity: $SERVICE_USER:$SERVICE_GROUP"
  warn "would not enable/start/reload systemd or modify Nginx/DNS/TLS/database"
}

install_unit() {
  [[ "${EUID:-$(id -u)}" -eq 0 ]] || die "run as root for an explicit install"
  [[ "$SCRIPT_ROOT" == "$PROJECT_ROOT" ]] || die "run the exact release tree at $PROJECT_ROOT"
  validate_runtime_paths

  install -d -o root -g root -m 0755 /run/lock
  exec 9>"$LOCK_FILE"
  flock -n 9 || die "admin service installation is already running"
  ensure_service_identity
  validate_existing_configuration

  install -d -o root -g root -m 0700 "$BACKUP_ROOT"
  local stamp
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  if [[ -e "$UNIT_TARGET" ]]; then
    target_had_file=1
    backup_path="$(mktemp "$BACKUP_ROOT/huahai-iot-admin.service.$stamp.XXXXXX.before")"
    install -o root -g root -m 0644 "$UNIT_TARGET" "$backup_path"
  fi

  local tmp_unit
  tmp_unit="$(mktemp "$(dirname -- "$UNIT_TARGET")/.huahai-iot-admin.service.XXXXXX")"
  trap 'unlink "$tmp_unit" 2>/dev/null || true' RETURN
  install -o root -g root -m 0644 "$UNIT_SOURCE" "$tmp_unit"
  write_armed=1
  mv -f -- "$tmp_unit" "$UNIT_TARGET"
  trap - RETURN
  printf 'HUAHAI_ADMIN_SERVICE_UNIT_WRITTEN\n'
  printf 'Next gate is manual: systemd-analyze verify %s; then obtain separate approval before daemon-reload/enable/start.\n' "$UNIT_TARGET"
}

preflight
if [[ "$confirmation" != "INSTALL_HUAHAI_ADMIN_SERVICE" ]]; then
  dry_run
  exit 0
fi

trap rollback EXIT
install_unit
