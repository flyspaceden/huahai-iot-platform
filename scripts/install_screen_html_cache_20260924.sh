#!/bin/bash
# Require revalidation of SPA HTML while preserving immutable asset and API routes.
set -euo pipefail
umask 077

ROOT=/var/www/huahai-iot-admin/dist/api
VHOST=/www/server/panel/vhost/nginx/iot-admin.huahainongke.com.conf
BASE=/var/backups/huahai-screen-html-cache-20260924
STAGE="$BASE/vhost-after.conf"
BACKUP="$BASE/vhost-before.conf"
BEFORE=b9243e53b2ece13fe8826ef7fdd80babfbe08f2e831a4355ae98380f212e608b
AFTER=f6422bb858fea77156df71dbae4aef9d2de53180663f340f4a8e7b0e874fe673
INDEX=21040243ca752c4b4556d2cdeb36a56a4ed5445b4d1ae847d9ce21c95d4f1925
HOST=iot-admin.huahainongke.com
sha() { sha256sum "$1" | cut -d' ' -f1; }

test "$#" -eq 1
case "$1" in --check|--apply) ;; *) exit 2;; esac
test "$(id -u)" -eq 0
test -f "$STAGE" && test ! -L "$STAGE"
test -f "$BACKUP" && test ! -L "$BACKUP"
test "$(sha "$STAGE")" = "$AFTER"
test "$(sha "$BACKUP")" = "$BEFORE"
test "$(sha "$VHOST")" = "$BEFORE"
test "$(sha "$ROOT/index.html")" = "$INDEX"
nginx -t >/dev/null 2>&1

if test "$1" = --check; then
  printf 'status=DRY_RUN_READY vhost_before=%s vhost_after=%s\n' "$BEFORE" "$AFTER"
  exit 0
fi

exec 9>/run/huahai-screen-static-release.lock
flock -n 9
test "$(sha "$VHOST")" = "$BEFORE"
uid=$(stat -c '%u' "$VHOST")
gid=$(stat -c '%g' "$VHOST")
mode=$(stat -c '%a' "$VHOST")
install -m "$mode" -o "$uid" -g "$gid" "$STAGE" "${VHOST}.ux-new"
mv -f "${VHOST}.ux-new" "$VHOST"
rollback() {
  trap - ERR
  set +e
  status=ROLLED_BACK
  cp -p "$BACKUP" "${VHOST}.ux-restore" && mv -f "${VHOST}.ux-restore" "$VHOST" && nginx -t >/dev/null 2>&1 && nginx -s reload >/dev/null 2>&1 || status=REQUIRES_ATTENTION
  printf 'status=%s vhost_sha=%s\n' "$status" "$(sha "$VHOST")"
  exit 1
}
trap rollback ERR
nginx -t >/dev/null 2>&1
nginx -s reload >/dev/null 2>&1
test "$(sha "$VHOST")" = "$AFTER"
for path in / /screens /screens/overview /screens/base/74cf36b1-516a-4568-a526-6023bb8d7807; do
  ready=0
  for attempt in 1 2 3 4 5 6; do
    headers=$(curl -sSI --max-time 3 --resolve "$HOST:443:127.0.0.1" "https://$HOST$path" || true)
    if printf '%s\n' "$headers" | grep -qi '^cache-control: no-cache' &&
       printf '%s\n' "$headers" | grep -qi '^content-security-policy:' &&
       printf '%s\n' "$headers" | grep -qi '^x-frame-options: DENY'; then
      ready=1
      break
    fi
    sleep 1
  done
  if test "$ready" -ne 1; then printf 'cache_header_check_failed path=%s\n' "$path"; false; fi
done
test "$(curl -sS -o /dev/null -w '%{http_code}' --max-time 10 --resolve "$HOST:443:127.0.0.1" "https://$HOST/api/iot/admin/v1/screens")" = 401
test "$(curl -sS -o /dev/null -w '%{http_code}' --max-time 10 --resolve "$HOST:443:127.0.0.1" "https://$HOST/assets/index-BaaZ2nPD.js")" = 200
trap - ERR
printf 'status=APPLIED vhost_sha=%s cache=html-revalidate\n' "$(sha "$VHOST")"
