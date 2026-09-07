#!/bin/bash
set -Eeuo pipefail
umask 077

if [ "${CONFIRM_SCREEN_API_HARDENING:-}" != "HARDEN_PUBLIC_STAGE" ]; then
  echo "set CONFIRM_SCREEN_API_HARDENING=HARDEN_PUBLIC_STAGE" >&2
  exit 64
fi
if [ "$(id -u)" -ne 0 ]; then
  echo "run as root" >&2
  exit 77
fi

exec 9>/run/lock/huahai-screen-api-stage.lock
flock -n 9 || { echo "screen-api deployment is already running" >&2; exit 75; }

site=/www/wwwroot/huahainongke.com/screen-api
archive=${1:-/tmp/huahai-screen-api-hardening.tar.gz}
expected_sha=${HUAI_SCREEN_API_HARDENING_SHA256:?set HUAI_SCREEN_API_HARDENING_SHA256}
nginx=/www/server/nginx/sbin/nginx
proxy=/www/server/panel/vhost/nginx/extension/huahainongke.com/huahai-iot-api.conf
zones=/www/server/panel/vhost/nginx/00-huahai-iot-zones.conf
audit_root=/root/huahai-screen-api-audit
mkdir -p "$audit_root"
audit=$(mktemp -d "$audit_root"/hardening.XXXXXX)
trusted_archive="$audit/archive.snapshot.tar.gz"
backup_root=/root/huahai-screen-api-backups
work=$(mktemp -d /root/huahai-screen-api-hardening.XXXXXX)
armed=0
zones_existed=0

cleanup() {
  local status=$?
  if [ "$status" -ne 0 ] && [ "$armed" -eq 1 ]; then
    install -o root -g root -m 0644 "$audit/app.before.js" "$site/app.js" || true
    install -o root -g root -m 0644 "$audit/client.before.js" "$site/huahai-dashboard-client.js" || true
    install -o root -g root -m 0644 "$audit/SHA256SUMS.before" "$site/SHA256SUMS" || true
    install -o root -g root -m 0644 "$audit/proxy.before.conf" "$proxy" || true
    if [ "$zones_existed" -eq 1 ]; then
      install -o root -g root -m 0644 "$audit/zones.before.conf" "$zones" || true
    else
      unlink "$zones" 2>/dev/null || true
    fi
    "$nginx" -t >/dev/null 2>&1 && "$nginx" -s reload || true
  fi
  find "$work" -depth -delete 2>/dev/null || true
  exit "$status"
}
trap cleanup EXIT

test -d "$site"
test -s "$site/SHA256SUMS"
test -s "$proxy"
test -x "$nginx"
test -s "$archive"
test "$(curl --silent --output /dev/null --write-out '%{http_code}' http://172.17.228.115:18080/readyz)" = 200

mkdir -p "$backup_root"
chmod 0700 "$audit" "$backup_root" "$work"
install -o root -g root -m 0600 "$archive" "$trusted_archive"
test "$(sha256sum "$trusted_archive" | awk '{print $1}')" = "$expected_sha"
install -o root -g root -m 0600 "$site/app.js" "$audit/app.before.js"
install -o root -g root -m 0600 "$site/huahai-dashboard-client.js" "$audit/client.before.js"
install -o root -g root -m 0600 "$site/SHA256SUMS" "$audit/SHA256SUMS.before"
install -o root -g root -m 0600 "$proxy" "$audit/proxy.before.conf"
if [ -e "$zones" ]; then
  zones_existed=1
  install -o root -g root -m 0600 "$zones" "$audit/zones.before.conf"
fi
armed=1

entries=$(tar -tzf "$trusted_archive")
test "$(printf '%s\n' "$entries" | sort)" = "$(printf '%s\n' app.js huahai-dashboard-client.js | sort)"
test "$(gzip -l "$trusted_archive" | awk 'NR==2 {print $2}')" -le 524288
test -z "$(tar -tvzf "$trusted_archive" | awk 'substr($1,1,1) != "-" {print; exit}')"
tar --no-same-owner --no-same-permissions -xzf "$trusted_archive" -C "$work"
grep -Fq 'scheduleLiveRetry' "$work/app.js"
grep -Fq 'handleLiveConnection' "$work/app.js"
grep -Fq 'this.socket.onopen' "$work/huahai-dashboard-client.js"
grep -Fq 'channel: "websocket"' "$work/huahai-dashboard-client.js"
! grep -Rq 'Math[.]random' "$work"

proxy_tmp=$(mktemp /www/server/panel/vhost/nginx/extension/huahainongke.com/.huahai-iot-api.XXXXXX)
zones_tmp=$(mktemp /www/server/panel/vhost/nginx/.huahai-iot-zones.XXXXXX)
cat > "$zones_tmp" <<'EOF'
limit_req_zone $binary_remote_addr zone=huahai_public_iot_rest:10m rate=5r/s;
limit_conn_zone $binary_remote_addr zone=huahai_public_iot_ws:10m;
EOF
cat > "$proxy_tmp" <<'EOF'
limit_req_status 429;
limit_conn_status 429;

location = /api/iot/v1/dashboard/stream {
    limit_except GET { deny all; }
    limit_conn huahai_public_iot_ws 5;
    proxy_pass http://172.17.228.115:18080;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_connect_timeout 3s;
    proxy_read_timeout 65s;
    proxy_send_timeout 15s;
}

location = /api/iot/v1/ingest/test { return 404; }

location = /api/iot/v1/metrics {
    limit_except GET { deny all; }
    limit_req zone=huahai_public_iot_rest burst=20 nodelay;
    proxy_pass http://172.17.228.115:18080;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $remote_addr;
}

location = /api/iot/v1/dashboard/overview {
    limit_except GET { deny all; }
    limit_req zone=huahai_public_iot_rest burst=20 nodelay;
    proxy_pass http://172.17.228.115:18080;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $remote_addr;
}

location = /api/iot/v1/stations {
    limit_except GET { deny all; }
    limit_req zone=huahai_public_iot_rest burst=20 nodelay;
    proxy_pass http://172.17.228.115:18080;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $remote_addr;
}

location ~ "^/api/iot/v1/stations/[A-Za-z0-9_-]{1,128}/(latest|series|inspections|decision-advice)$" {
    limit_except GET { deny all; }
    limit_req zone=huahai_public_iot_rest burst=20 nodelay;
    proxy_pass http://172.17.228.115:18080;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_connect_timeout 3s;
    proxy_read_timeout 15s;
    proxy_send_timeout 15s;
}

location /api/iot/ { return 404; }
EOF
chmod 0644 "$proxy_tmp"
chown root:root "$proxy_tmp"
chmod 0644 "$zones_tmp"
chown root:root "$zones_tmp"

install -o root -g root -m 0644 "$work/app.js" "$site/app.js"
install -o root -g root -m 0644 "$work/huahai-dashboard-client.js" "$site/huahai-dashboard-client.js"
install -o root -g root -m 0644 "$zones_tmp" "$zones"
install -o root -g root -m 0644 "$proxy_tmp" "$proxy"
unlink "$proxy_tmp"
unlink "$zones_tmp"
(cd "$site" && sha256sum index.html styles.css app.js huahai-dashboard-client.js china-provinces.geojson > SHA256SUMS)
chmod 0644 "$site/SHA256SUMS"

"$nginx" -t
"$nginx" -s reload

codes=
for _ in $(seq 1 20); do
  get_metrics=$(curl --silent --resolve huahainongke.com:443:127.0.0.1 --output /dev/null --write-out '%{http_code}' https://huahainongke.com/api/iot/v1/metrics)
  post_stations=$(curl --silent --resolve huahainongke.com:443:127.0.0.1 --request POST --output /dev/null --write-out '%{http_code}' https://huahainongke.com/api/iot/v1/stations)
  post_stream=$(curl --silent --resolve huahainongke.com:443:127.0.0.1 --request POST --output /dev/null --write-out '%{http_code}' https://huahainongke.com/api/iot/v1/dashboard/stream)
  get_admin=$(curl --silent --resolve huahainongke.com:443:127.0.0.1 --output /dev/null --write-out '%{http_code}' https://huahainongke.com/api/iot/v1/admin/stations)
  codes="$get_metrics|$post_stations|$post_stream|$get_admin"
  [ "$codes" = "200|403|403|404" ] && break
  sleep 0.5
done
test "$codes" = "200|403|403|404"
curl --fail --silent --show-error --resolve huahainongke.com:443:127.0.0.1 \
  'https://huahainongke.com/screen-api/app.js?v=20260901-api1' > "$audit/SERVED_APP"
cmp "$audit/SERVED_APP" "$site/app.js"

mkdir -p "$backup_root/legacy-document-root-artifacts"
find /www/wwwroot/huahainongke.com -maxdepth 1 -type d \
  \( -name '.screen-api.failed.*' -o -name '.screen-api.old.*' \) \
  -exec mv -t "$backup_root/legacy-document-root-artifacts" {} +
find /www/server/panel/vhost/nginx/extension/huahainongke.com -maxdepth 1 \
  -type f -name '.huahai-iot-api.*' -delete
find /www/server/panel/vhost/nginx -maxdepth 1 \
  -type f -name '.huahai-iot-zones.*' -delete

sha256sum "$site/app.js" "$site/huahai-dashboard-client.js" "$proxy" "$zones" > "$audit/HARDENING_SHA256SUMS"
chmod 0600 "$audit"/*
armed=0
echo HUAI_SCREEN_API_STAGE_HARDENED
