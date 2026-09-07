#!/bin/bash
set -Eeuo pipefail
umask 077

if [ "${CONFIRM_SCREEN_API_STAGE:-}" != "DEPLOY_PRIVATE_DATA_STAGE" ]; then
  echo "set CONFIRM_SCREEN_API_STAGE=DEPLOY_PRIVATE_DATA_STAGE" >&2
  exit 64
fi
if [ "$(id -u)" -ne 0 ]; then
  echo "run as root" >&2
  exit 77
fi

exec 9>/run/lock/huahai-screen-api-stage.lock
flock -n 9 || { echo "screen-api deployment is already running" >&2; exit 75; }

site_root=/www/wwwroot/huahainongke.com
stage_dir="$site_root/screen-api"
archive=${1:-/tmp/huahai-screen-api-20260901.tar.gz}
expected_sha=${HUAI_SCREEN_API_SHA256:?set HUAI_SCREEN_API_SHA256}
nginx_bin=/www/server/nginx/sbin/nginx
extension_dir=/www/server/panel/vhost/nginx/extension/huahainongke.com
proxy_config="$extension_dir/huahai-iot-api.conf"
zones_config=/www/server/panel/vhost/nginx/00-huahai-iot-zones.conf
deploy_id=$(date -u +%Y%m%dT%H%M%SZ)-$$-$RANDOM
work_dir=$(mktemp -d /root/huahai-screen-api-work.XXXXXX)
backup_root=/root/huahai-screen-api-backups
backup_dir="$backup_root/screen-api.old.$deploy_id"
failed_dir="$backup_root/screen-api.failed.$deploy_id"
audit_dir=/root/huahai-screen-api-audit/$deploy_id
trusted_archive="$audit_dir/archive.snapshot.tar.gz"
proxy_existed=0
zones_existed=0
stage_existed=0
stage_swapped=0
rollback_required=0

cleanup() {
  local status=$?
  if [ "$status" -ne 0 ] && [ "$rollback_required" -eq 1 ]; then
    if [ "$stage_swapped" -eq 1 ]; then
      [ -d "$stage_dir" ] && mv "$stage_dir" "$failed_dir" || true
      [ "$stage_existed" -eq 1 ] && [ -d "$backup_dir" ] && mv "$backup_dir" "$stage_dir" || true
    fi
    if [ "$proxy_existed" -eq 1 ]; then
      install -o root -g root -m 0644 "$audit_dir/proxy.before.conf" "$proxy_config" || true
    else
      unlink "$proxy_config" 2>/dev/null || true
    fi
    if [ "$zones_existed" -eq 1 ]; then
      install -o root -g root -m 0644 "$audit_dir/zones.before.conf" "$zones_config" || true
    else
      unlink "$zones_config" 2>/dev/null || true
    fi
    "$nginx_bin" -t >/dev/null 2>&1 && "$nginx_bin" -s reload || true
  fi
  [ -d "$work_dir" ] && find "$work_dir" -depth -delete 2>/dev/null || true
  exit "$status"
}
trap cleanup EXIT

test -d "$site_root"
test -x "$nginx_bin"
test -d "$extension_dir"
test -s "$archive"
test "$(curl --silent --output /dev/null --write-out '%{http_code}' --connect-timeout 3 --max-time 5 http://172.17.228.115:18080/readyz)" = 200

mkdir -p "$audit_dir" "$backup_root"
chmod 0700 "$audit_dir" "$backup_root" "$work_dir"
install -o root -g root -m 0600 "$archive" "$trusted_archive"
test "$(sha256sum "$trusted_archive" | awk '{print $1}')" = "$expected_sha"
if [ -e "$proxy_config" ]; then
  proxy_existed=1
  install -o root -g root -m 0600 "$proxy_config" "$audit_dir/proxy.before.conf"
fi
if [ -e "$zones_config" ]; then
  zones_existed=1
  install -o root -g root -m 0600 "$zones_config" "$audit_dir/zones.before.conf"
fi
if [ -d "$stage_dir" ]; then
  stage_existed=1
fi

screen_before=$(find "$site_root/screen" -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum | awk '{print $1}')
printf '%s\n' "$screen_before" > "$audit_dir/FORMAL_SCREEN_BEFORE"
rollback_required=1

archive_entries=$(tar -tzf "$trusted_archive")
expected_entries=$(printf '%s\n' app.js china-provinces.geojson huahai-dashboard-client.js index.html styles.css | sort)
test "$(printf '%s\n' "$archive_entries" | sort)" = "$expected_entries"
test "$(gzip -l "$trusted_archive" | awk 'NR==2 {print $2}')" -le 2097152
test -z "$(tar -tvzf "$trusted_archive" | awk 'substr($1,1,1) != "-" {print; exit}')"
tar --no-same-owner --no-same-permissions -xzf "$trusted_archive" -C "$work_dir"
for file in index.html styles.css app.js huahai-dashboard-client.js china-provinces.geojson; do
  test -s "$work_dir/$file"
done
test -z "$(find "$work_dir" \( -type l -o -type b -o -type c -o -type p -o -type s \) -print -quit)"
grep -Fq '华海AI农业指挥大屏' "$work_dir/index.html"
grep -Fq 'app.js?v=20260901-api1' "$work_dir/index.html"
grep -Fq 'window.location.pathname.startsWith("/screen-api/")' "$work_dir/app.js"
grep -Fq '/api/iot/v1/dashboard/stream' "$work_dir/huahai-dashboard-client.js"
! grep -Rq 'Math[.]random' "$work_dir"

find "$work_dir" -type d -exec chmod 0755 {} +
find "$work_dir" -type f -exec chmod 0644 {} +
chown -R root:root "$work_dir"
(cd "$work_dir" && sha256sum index.html styles.css app.js huahai-dashboard-client.js china-provinces.geojson > SHA256SUMS)
chmod 0644 "$work_dir/SHA256SUMS"

proxy_tmp=$(mktemp "$extension_dir/.huahai-iot-api.conf.XXXXXX")
zones_tmp=$(mktemp /www/server/panel/vhost/nginx/.huahai-iot-zones.XXXXXX)
cat > "$zones_tmp" <<'EOF'
limit_req_zone $binary_remote_addr zone=huahai_public_iot_rest:10m rate=5r/s;
limit_conn_zone $binary_remote_addr zone=huahai_public_iot_ws:10m;
EOF
cat > "$proxy_tmp" <<'EOF'
# Huahai IoT read-only public dashboard proxy.
# Upstream is the dedicated private relay on the IoT ECS.
limit_req_status 429;
limit_conn_status 429;

location = /api/iot/v1/dashboard/stream {
    limit_except GET {
        deny all;
    }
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

location = /api/iot/v1/ingest/test {
    return 404;
}

location = /api/iot/v1/metrics {
    limit_except GET {
        deny all;
    }
    limit_req zone=huahai_public_iot_rest burst=20 nodelay;
    proxy_pass http://172.17.228.115:18080;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_connect_timeout 3s;
    proxy_read_timeout 15s;
    proxy_send_timeout 15s;
}

location = /api/iot/v1/dashboard/overview {
    limit_except GET { deny all; }
    limit_req zone=huahai_public_iot_rest burst=20 nodelay;
    proxy_pass http://172.17.228.115:18080;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $remote_addr;
}

location = /api/iot/v1/stations {
    limit_except GET { deny all; }
    limit_req zone=huahai_public_iot_rest burst=20 nodelay;
    proxy_pass http://172.17.228.115:18080;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $remote_addr;
}

location ~ "^/api/iot/v1/stations/[A-Za-z0-9_-]{1,128}/(latest|series|inspections|decision-advice)$" {
    limit_except GET { deny all; }
    limit_req zone=huahai_public_iot_rest burst=20 nodelay;
    proxy_pass http://172.17.228.115:18080;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_connect_timeout 3s;
    proxy_read_timeout 15s;
    proxy_send_timeout 15s;
}

location /api/iot/ {
    return 404;
}
EOF
chown root:root "$proxy_tmp"
chmod 0644 "$proxy_tmp"
chown root:root "$zones_tmp"
chmod 0644 "$zones_tmp"
install -o root -g root -m 0644 "$zones_tmp" "$zones_config"
install -o root -g root -m 0644 "$proxy_tmp" "$proxy_config"
unlink "$proxy_tmp"
unlink "$zones_tmp"
"$nginx_bin" -t

if [ "$stage_existed" -eq 1 ]; then
  mv "$stage_dir" "$backup_dir"
fi
mv "$work_dir" "$stage_dir"
stage_swapped=1
"$nginx_bin" -s reload

screen_code= metrics_code= ingest_code= post_code= ws_post_code= admin_code=
for _ in $(seq 1 20); do
  screen_code=$(curl --silent --resolve huahainongke.com:443:127.0.0.1 --output /dev/null --write-out '%{http_code}' https://huahainongke.com/screen-api/)
  metrics_code=$(curl --silent --resolve huahainongke.com:443:127.0.0.1 --output /dev/null --write-out '%{http_code}' https://huahainongke.com/api/iot/v1/metrics)
  ingest_code=$(curl --silent --resolve huahainongke.com:443:127.0.0.1 --output /dev/null --write-out '%{http_code}' https://huahainongke.com/api/iot/v1/ingest/test)
  post_code=$(curl --silent --resolve huahainongke.com:443:127.0.0.1 --request POST --output /dev/null --write-out '%{http_code}' https://huahainongke.com/api/iot/v1/stations)
  ws_post_code=$(curl --silent --resolve huahainongke.com:443:127.0.0.1 --request POST --output /dev/null --write-out '%{http_code}' https://huahainongke.com/api/iot/v1/dashboard/stream)
  admin_code=$(curl --silent --resolve huahainongke.com:443:127.0.0.1 --output /dev/null --write-out '%{http_code}' https://huahainongke.com/api/iot/v1/admin/stations)
  if [ "$screen_code|$metrics_code|$ingest_code|$post_code|$ws_post_code|$admin_code" = "200|200|404|403|403|404" ]; then
    break
  fi
  sleep 0.5
done
test "$screen_code|$metrics_code|$ingest_code|$post_code|$ws_post_code|$admin_code" = "200|200|404|403|403|404"
curl --fail --silent --show-error --resolve huahainongke.com:443:127.0.0.1 \
  https://huahainongke.com/screen-api/ > "$audit_dir/SERVED_INDEX"
curl --fail --silent --show-error --resolve huahainongke.com:443:127.0.0.1 \
  'https://huahainongke.com/screen-api/app.js?v=20260901-api1' > "$audit_dir/SERVED_APP"
cmp "$audit_dir/SERVED_INDEX" "$stage_dir/index.html"
cmp "$audit_dir/SERVED_APP" "$stage_dir/app.js"

screen_after=$(find "$site_root/screen" -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum | awk '{print $1}')
test "$screen_after" = "$screen_before"
printf '%s\n' "$screen_after" > "$audit_dir/FORMAL_SCREEN_AFTER"
sha256sum "$proxy_config" "$zones_config" "$stage_dir/SHA256SUMS" > "$audit_dir/DEPLOYMENT_SHA256SUMS"
printf '%s\n' "$expected_sha" > "$audit_dir/ARCHIVE_SHA256"
chmod 0600 "$audit_dir"/*
rollback_required=0
echo HUAI_SCREEN_API_STAGE_DEPLOYED_FORMAL_SCREEN_UNCHANGED
