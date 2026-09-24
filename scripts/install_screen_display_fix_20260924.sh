#!/bin/bash
set -euo pipefail
umask 077
ROOT=/var/www/huahai-iot-admin/dist/api
BASE=/var/backups/huahai-screen-display-fix-20260924
STAGE="$BASE/stage"
ARCHIVE="$BASE/release.tar.gz"
BACKUP="$BASE/index-before.html"
VHOST=/www/server/panel/vhost/nginx/iot-admin.huahainongke.com.conf
HOST=iot-admin.huahainongke.com
BEFORE=4dcbb7adde0a4795ec70ca5e68ccedc39b004d1062aa96bdec68423fe4db89c3
AFTER=8f5fe5273b0c557efd4cd9796e81872fa5329e60fdc7ab7582a1b458418689ee
VHOST_SHA=b9243e53b2ece13fe8826ef7fdd80babfbe08f2e831a4355ae98380f212e608b
ASSETS=(index-CdkvxXIS.css index-BYcP__V-.js RealAquacultureWorkspace-DTXpHkhg.js)
ASSET_SHA=(40a92d40c92acc5f315fd5009907f7bedba542a240ee0559e7e2aa1e2b6c83dc 3a91c201ae0f6d419131f91fa03fc36983b57658d09371f6b878cd0e3a3bdcb7 e1d9d5b9f64fd15f993a2f27a3e44c143e827a43ba62087e584b8b86cbb3516b)
sha() { sha256sum "$1" | cut -d' ' -f1; }
test "$#" -eq 1
test "$1" = --stage || test "$1" = --check || test "$1" = --apply
test "$(id -u)" -eq 0
if test "$1" = --stage; then
  test -f "$ARCHIVE" && test ! -L "$ARCHIVE"
  test "$(sha "$ARCHIVE")" = 026958475111deb74fcaae69b17e8bdf84737846dcf9e5893f59978028ef88cc
  test ! -e "$STAGE"
  actual=$(tar -tzf "$ARCHIVE" | LC_ALL=C sort)
  expected=$(printf '%s\n' index.html "${ASSETS[@]/#/assets/}" | LC_ALL=C sort)
  test "$actual" = "$expected"
  mkdir -m700 "$STAGE"
  tar -xzf "$ARCHIVE" -C "$STAGE" --no-same-owner --no-same-permissions
  chmod 700 "$STAGE/assets"
  bash "$0" --check
  printf 'status=STAGED archive_sha=%s\n' "$(sha "$ARCHIVE")"
  exit 0
fi
test -d "$STAGE" && test ! -L "$STAGE"
test "$(stat -c '%u:%a' "$STAGE")" = 0:700
test "$(find "$STAGE" -type f | wc -l | tr -d ' ')" = 4
test "$(find "$STAGE" -type l | wc -l | tr -d ' ')" = 0
test ! -e "$BACKUP"
test "$(sha "$ROOT/index.html")" = "$BEFORE"
test "$(sha "$VHOST")" = "$VHOST_SHA"
test "$(sha "$STAGE/index.html")" = "$AFTER"
for i in "${!ASSETS[@]}"; do
  name=${ASSETS[$i]}
  test "$(sha "$STAGE/assets/$name")" = "${ASSET_SHA[$i]}"
  test ! -e "$ROOT/assets/$name" || test "$(sha "$ROOT/assets/$name")" = "${ASSET_SHA[$i]}"
done
nginx -t >/dev/null 2>&1
if test "$1" = --check; then
  printf 'status=DRY_RUN_READY assets=3 map_boundary=excluded\n'
  exit 0
fi
exec 9>/run/huahai-screen-static-release.lock
flock -n 9
test "$(sha "$ROOT/index.html")" = "$BEFORE"
test "$(sha "$VHOST")" = "$VHOST_SHA"
cp -p "$ROOT/index.html" "$BACKUP"
switched=0
rollback() {
  status=ROLLED_BACK
  trap - ERR
  set +e
  if test "$switched" -eq 1; then
    cp -p "$BACKUP" "$ROOT/.index.html.display-restore" && mv -f "$ROOT/.index.html.display-restore" "$ROOT/index.html" || status=REQUIRES_ATTENTION
  fi
  printf 'status=%s backup=%s\n' "$status" "$BACKUP"
  exit 1
}
trap rollback ERR
for i in "${!ASSETS[@]}"; do
  name=${ASSETS[$i]}
  if test ! -e "$ROOT/assets/$name"; then
    install -m 0644 -o 0 -g 0 "$STAGE/assets/$name" "$ROOT/assets/.$name.display-new"
    mv -f "$ROOT/assets/.$name.display-new" "$ROOT/assets/$name"
  fi
done
uid=$(stat -c '%u' "$ROOT/index.html")
gid=$(stat -c '%g' "$ROOT/index.html")
mode=$(stat -c '%a' "$ROOT/index.html")
install -m "$mode" -o "$uid" -g "$gid" "$STAGE/index.html" "$ROOT/.index.html.display-new"
mv -f "$ROOT/.index.html.display-new" "$ROOT/index.html"
switched=1
nginx -t >/dev/null 2>&1
test "$(curl --silent --show-error --fail --max-time 10 --resolve "$HOST:443:127.0.0.1" "https://$HOST/screens/base/74cf36b1-516a-4568-a526-6023bb8d7807" | sha256sum | cut -d' ' -f1)" = "$AFTER"
test "$(curl --silent --show-error --output /dev/null --write-out '%{http_code}' --max-time 10 --resolve "$HOST:443:127.0.0.1" "https://$HOST/api/iot/admin/v1/screens")" = 401
test "$(sha "$VHOST")" = "$VHOST_SHA"
trap - ERR
printf 'status=APPLIED index_sha=%s backup=%s\n' "$(sha "$ROOT/index.html")" "$BACKUP"
