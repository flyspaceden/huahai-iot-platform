#!/bin/bash
# Replace only the admin static entrypoint after immutable assets are staged.
set -euo pipefail
umask 077

ROOT=/var/www/huahai-iot-admin/dist/api
STAGE=/var/backups/huahai-screen-rich-trend-20260924/stage
ARCHIVE=/var/backups/huahai-screen-rich-trend-20260924/release.tar.gz
BACKUP=/var/backups/huahai-screen-rich-trend-20260924/index-before.html
VHOST=/www/server/panel/vhost/nginx/iot-admin.huahainongke.com.conf
LOCK=/run/huahai-screen-static-release.lock
HOST=iot-admin.huahainongke.com
ASSETS=(
  RealAquacultureWorkspace-B1ILPU54.js
  RealAquacultureWorkspace-DGsHhifN.css
  index-C4qB-Aej.js
  index-DkK6Hf1i.css
)
ASSET_SHA=(
  afae90349516c9efbac9a16fc3562083deaaf843436b1226c533c2f2301751fd
  906b5bd5905f9024216c0b07d638ad36877c4889b77e277b6952d8cfaf01e781
  6579fee2a626f0f3c124d0293aa56be6a85c1efd1abb5e19249d374364640178
  f513bde805a018ebece65032ed31ee45a2e6a0a7196130dca39dd7acdfcfa3e9
)

test "$#" -eq 1
test "$1" = --stage || test "$1" = --check || test "$1" = --apply
test "$(id -u)" -eq 0
sha() { sha256sum "$1" | cut -d' ' -f1; }
if test "$1" = --stage; then
  test -f "$ARCHIVE" && test ! -L "$ARCHIVE"
  test "$(sha "$ARCHIVE")" = ec67dc7321af4cfdb5a6fa2b280b448c82294f1367884298733d2449d06961cc
  test ! -e "$STAGE"
  actual=$(tar -tzf "$ARCHIVE" | LC_ALL=C sort)
  expected=$(printf '%s\n' index.html assets/RealAquacultureWorkspace-B1ILPU54.js assets/RealAquacultureWorkspace-DGsHhifN.css assets/index-C4qB-Aej.js assets/index-DkK6Hf1i.css | LC_ALL=C sort)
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
test "$(find "$STAGE" -type f | wc -l | tr -d ' ')" = 5
test "$(find "$STAGE" -type l | wc -l | tr -d ' ')" = 0
test ! -e "$BACKUP"
test "$(sha "$ROOT/index.html")" = 38fc7cf6ade269146b514d9234f41b10bd8d6378e5472bfa8f57a0cdee1e527a
test "$(sha "$VHOST")" = b9243e53b2ece13fe8826ef7fdd80babfbe08f2e831a4355ae98380f212e608b
test "$(sha "$STAGE/index.html")" = b8116b5aac0e665b1941b4475236b0bb9faadcc674e0fd297ce11691a290f5c0
for i in "${!ASSETS[@]}"; do
  name=${ASSETS[$i]}
  test "$(sha "$STAGE/assets/$name")" = "${ASSET_SHA[$i]}"
  test ! -e "$ROOT/assets/$name" || test "$(sha "$ROOT/assets/$name")" = "${ASSET_SHA[$i]}"
done
test "$(find "$STAGE" -name '*.geojson' | wc -l | tr -d ' ')" = 0
nginx -t >/dev/null 2>&1

if test "$1" = --check; then
  printf 'status=DRY_RUN_READY assets=4 map_boundary=excluded\n'
  exit 0
fi

exec 9>"$LOCK"
flock -n 9
test "$(sha "$ROOT/index.html")" = 38fc7cf6ade269146b514d9234f41b10bd8d6378e5472bfa8f57a0cdee1e527a
test "$(sha "$VHOST")" = b9243e53b2ece13fe8826ef7fdd80babfbe08f2e831a4355ae98380f212e608b
cp -p "$ROOT/index.html" "$BACKUP"
switched=0
rollback() {
  status=ROLLED_BACK
  trap - ERR
  set +e
  if test "$switched" -eq 1; then
    cp -p "$BACKUP" "$ROOT/.index.html.trend-restore" && mv -f "$ROOT/.index.html.trend-restore" "$ROOT/index.html" || status=REQUIRES_ATTENTION
  fi
  printf 'status=%s backup=%s\n' "$status" "$BACKUP"
  exit 1
}
trap rollback ERR
for i in "${!ASSETS[@]}"; do
  name=${ASSETS[$i]}
  if test ! -e "$ROOT/assets/$name"; then
    install -m 0644 -o 0 -g 0 "$STAGE/assets/$name" "$ROOT/assets/.$name.trend-new"
    mv -f "$ROOT/assets/.$name.trend-new" "$ROOT/assets/$name"
  fi
done
uid=$(stat -c '%u' "$ROOT/index.html")
gid=$(stat -c '%g' "$ROOT/index.html")
mode=$(stat -c '%a' "$ROOT/index.html")
install -m "$mode" -o "$uid" -g "$gid" "$STAGE/index.html" "$ROOT/.index.html.trend-new"
mv -f "$ROOT/.index.html.trend-new" "$ROOT/index.html"
switched=1
nginx -t >/dev/null 2>&1
test "$(curl --silent --show-error --fail --max-time 10 --resolve "$HOST:443:127.0.0.1" "https://$HOST/screens" | sha256sum | cut -d' ' -f1)" = b8116b5aac0e665b1941b4475236b0bb9faadcc674e0fd297ce11691a290f5c0
test "$(curl --silent --show-error --output /dev/null --write-out '%{http_code}' --max-time 10 --resolve "$HOST:443:127.0.0.1" "https://$HOST/api/iot/admin/v1/screens")" = 401
test "$(sha "$VHOST")" = b9243e53b2ece13fe8826ef7fdd80babfbe08f2e831a4355ae98380f212e608b
trap - ERR
printf 'status=APPLIED index_sha=%s assets=4 map_boundary=excluded\n' "$(sha "$ROOT/index.html")"
