#!/bin/bash
set -Eeuo pipefail
umask 077

if [ "${CONFIRM_PRIVATE_API_RELAY:-}" != "INSTALL_PRIVATE_NGINX_RELAY" ]; then
  echo "set CONFIRM_PRIVATE_API_RELAY=INSTALL_PRIVATE_NGINX_RELAY" >&2
  exit 64
fi
if [ "$(id -u)" -ne 0 ]; then
  echo "run as root" >&2
  exit 77
fi

exec 9>/run/lock/huahai-private-api-relay.lock
flock -n 9 || { echo "private relay deployment is already running" >&2; exit 75; }

iot_ip=${HUAI_IOT_PRIVATE_IP:-172.17.228.115}
website_ip=${HUAI_WEBSITE_PRIVATE_IP:-172.17.228.114}
relay_port=${HUAI_PRIVATE_RELAY_PORT:-18080}
config=/etc/nginx/conf.d/huahai-iot-private-relay.conf
default_site=/etc/nginx/sites-enabled/default
policy=/usr/sbin/policy-rc.d
audit=$(mktemp -d /data/audit/private-api-relay.XXXXXX)
nginx_was_installed=0
policy_existed=0
config_existed=0
default_existed=0
policy_touched=0
rollback_required=0

chmod 0700 "$audit"

restore_policy() {
  [ "$policy_touched" -eq 1 ] || return 0
  if [ "$policy_existed" -eq 1 ]; then
    install -o root -g root -m 0755 "$audit/policy-rc.d.before" "$policy"
  else
    unlink "$policy" 2>/dev/null || true
  fi
  policy_touched=0
}

cleanup() {
  local status=$?
  restore_policy || true
  if [ "$status" -ne 0 ] && [ "$rollback_required" -eq 1 ]; then
    if [ "$config_existed" -eq 1 ]; then
      install -o root -g root -m 0644 "$audit/relay.conf.before" "$config" || true
    else
      unlink "$config" 2>/dev/null || true
    fi
    if [ "$nginx_was_installed" -eq 1 ] && [ "$default_existed" -eq 1 ] && [ ! -e "$default_site" ]; then
      mv "$audit/default-site.before" "$default_site" || true
    fi
    if command -v nginx >/dev/null 2>&1; then
      if [ "$nginx_was_installed" -eq 1 ]; then
        nginx -t >/dev/null 2>&1 && systemctl restart nginx.service || true
      else
        systemctl disable --now nginx.service >/dev/null 2>&1 || true
      fi
    fi
  fi
  exit "$status"
}
trap cleanup EXIT

test "$iot_ip" = 172.17.228.115
test "$website_ip" = 172.17.228.114
test "$relay_port" = 18080
test "$(hostname -I | tr ' ' '\n' | grep -Fx "$iot_ip" | wc -l)" -eq 1
curl --fail --silent --show-error http://127.0.0.1:8080/readyz >/dev/null

if command -v nginx >/dev/null 2>&1; then
  nginx_was_installed=1
fi
if [ -e "$policy" ]; then
  policy_existed=1
  install -o root -g root -m 0700 "$policy" "$audit/policy-rc.d.before"
fi
if [ -e "$config" ]; then
  config_existed=1
  install -o root -g root -m 0600 "$config" "$audit/relay.conf.before"
fi
if [ -e "$default_site" ] || [ -L "$default_site" ]; then
  default_existed=1
fi

rollback_required=1
policy_touched=1
printf '#!/bin/sh\nexit 101\n' > "$policy"
chmod 0755 "$policy"

if [ "$nginx_was_installed" -eq 0 ]; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -o Acquire::Retries=3
  apt-get install -y --no-install-recommends nginx-core
fi
restore_policy

if [ -e "$default_site" ] || [ -L "$default_site" ]; then
  mv "$default_site" "$audit/default-site.before"
fi

cat > "$config" <<EOF
limit_req_zone \$binary_remote_addr zone=huahai_iot_rest:1m rate=20r/s;
limit_conn_zone \$binary_remote_addr zone=huahai_iot_ws:1m;

server {
    listen ${iot_ip}:${relay_port};
    server_name _;

    allow ${website_ip};
    allow ${iot_ip};
    deny all;

    access_log /var/log/nginx/huahai-iot-private-access.log;
    error_log /var/log/nginx/huahai-iot-private-error.log warn;
    limit_req_status 429;
    limit_conn_status 429;

    location = /readyz {
        proxy_pass http://127.0.0.1:8080;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_connect_timeout 3s;
        proxy_read_timeout 15s;
    }

    location = /api/iot/v1/dashboard/stream {
        limit_except GET {
            deny all;
        }
        limit_conn huahai_iot_ws 100;
        proxy_pass http://127.0.0.1:8080;
        proxy_http_version 1.1;
        proxy_set_header Upgrade \$http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host huahainongke.com;
        proxy_set_header X-Forwarded-For \$http_x_forwarded_for;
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
        limit_req zone=huahai_iot_rest burst=40 nodelay;
        proxy_pass http://127.0.0.1:8080;
        proxy_http_version 1.1;
        proxy_set_header Host huahainongke.com;
        proxy_set_header X-Forwarded-For \$http_x_forwarded_for;
        proxy_connect_timeout 3s;
        proxy_read_timeout 15s;
        proxy_send_timeout 15s;
    }

    location = /api/iot/v1/dashboard/overview {
        limit_except GET { deny all; }
        limit_req zone=huahai_iot_rest burst=40 nodelay;
        proxy_pass http://127.0.0.1:8080;
        proxy_http_version 1.1;
        proxy_set_header Host huahainongke.com;
        proxy_set_header X-Forwarded-For \$http_x_forwarded_for;
    }

    location = /api/iot/v1/stations {
        limit_except GET { deny all; }
        limit_req zone=huahai_iot_rest burst=40 nodelay;
        proxy_pass http://127.0.0.1:8080;
        proxy_http_version 1.1;
        proxy_set_header Host huahainongke.com;
        proxy_set_header X-Forwarded-For \$http_x_forwarded_for;
    }

    location ~ "^/api/iot/v1/stations/[A-Za-z0-9_-]{1,128}/(latest|series|inspections|decision-advice)$" {
        limit_except GET { deny all; }
        limit_req zone=huahai_iot_rest burst=40 nodelay;
        proxy_pass http://127.0.0.1:8080;
        proxy_http_version 1.1;
        proxy_set_header Host huahainongke.com;
        proxy_set_header X-Forwarded-For \$http_x_forwarded_for;
        proxy_connect_timeout 3s;
        proxy_read_timeout 15s;
        proxy_send_timeout 15s;
    }

    location /api/iot/ {
        return 404;
    }

    location / {
        return 404;
    }
}
EOF
chown root:root "$config"
chmod 0644 "$config"

nginx -t
systemctl unmask nginx.service >/dev/null 2>&1 || true
systemctl enable --now nginx.service
systemctl reload nginx.service

test "$(systemctl is-active nginx.service)" = active
addresses=$(ss -lntH "sport = :$relay_port" | awk '{print $4}')
test "$addresses" = "${iot_ip}:${relay_port}"
nginx_addresses=$(ss -lntpH | awk '$0 ~ /nginx/ {print $4}' | sort -u)
test "$nginx_addresses" = "${iot_ip}:${relay_port}"
relay_codes=
for _ in $(seq 1 20); do
  ready_code=$(curl --silent --output /dev/null --write-out '%{http_code}' "http://${iot_ip}:${relay_port}/readyz")
  ingest_code=$(curl --silent --output /dev/null --write-out '%{http_code}' "http://${iot_ip}:${relay_port}/api/iot/v1/ingest/test")
  stations_post=$(curl --silent --output /dev/null --write-out '%{http_code}' -X POST "http://${iot_ip}:${relay_port}/api/iot/v1/stations")
  stream_post=$(curl --silent --output /dev/null --write-out '%{http_code}' -X POST "http://${iot_ip}:${relay_port}/api/iot/v1/dashboard/stream")
  admin_code=$(curl --silent --output /dev/null --write-out '%{http_code}' "http://${iot_ip}:${relay_port}/api/iot/v1/admin/stations")
  relay_codes="$ready_code|$ingest_code|$stations_post|$stream_post|$admin_code"
  [ "$relay_codes" = "200|404|403|403|404" ] && break
  sleep 0.5
done
test "$relay_codes" = "200|404|403|403|404"

sha256sum "$config" > "$audit/RELAY_SHA256SUM"
nginx -T 2>/dev/null | awk '/listen 172[.]17[.]228[.]115:18080/,/^}/' > "$audit/ACTIVE_RELAY_CONFIG"
chmod 0600 "$audit"/*
rollback_required=0
echo HUAI_PRIVATE_API_RELAY_INSTALLED
