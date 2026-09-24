#!/bin/bash
set -euo pipefail
umask 077
ROOT=/var/www/huahai-iot-admin/dist/api
BASE=/var/backups/huahai-screen-region-fix-20260924
STAGE="$BASE/stage"
ARCHIVE="$BASE/release.tar.gz"
BACKUP="$BASE/index-before.html"
VHOST=/www/server/panel/vhost/nginx/iot-admin.huahainongke.com.conf
HOST=iot-admin.huahainongke.com
BEFORE=b8116b5aac0e665b1941b4475236b0bb9faadcc674e0fd297ce11691a290f5c0
AFTER=4dcbb7adde0a4795ec70ca5e68ccedc39b004d1062aa96bdec68423fe4db89c3
VHOST_SHA=b9243e53b2ece13fe8826ef7fdd80babfbe08f2e831a4355ae98380f212e608b
JS=(RealAquacultureWorkspace-nhqPiydh.js index--l025zNq.js)
JS_SHA=(693fd77ac6823d61fdd001c1c04af05459afc81aaf93bba3bfadd3e000db5627 8e94d20e4058e8b176921f7447058f49e3d1302f51548b4a66e4926878faae3e)
sha() { sha256sum "$1" | cut -d' ' -f1; }
test "$#" -eq 1
test "$1" = --stage || test "$1" = --check || test "$1" = --apply
test "$(id -u)" -eq 0
if test "$1" = --stage; then
  test -f "$ARCHIVE" && test ! -L "$ARCHIVE"
  test "$(sha "$ARCHIVE")" = 401c61bcf5153cf6c5d3df3ca67af5d1dad64dc5e566561d445ac5102fe88ec8
  test ! -e "$STAGE"
  actual=$(tar -tzf "$ARCHIVE" | LC_ALL=C sort)
  expected=$(printf '%s\n' index.html assets/RealAquacultureWorkspace-nhqPiydh.js assets/index--l025zNq.js | LC_ALL=C sort)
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
test "$(find "$STAGE" -type f | wc -l | tr -d ' ')" = 3
test "$(find "$STAGE" -type l | wc -l | tr -d ' ')" = 0
test ! -e "$BACKUP"
test "$(sha "$ROOT/index.html")" = "$BEFORE"
test "$(sha "$VHOST")" = "$VHOST_SHA"
test "$(sha "$STAGE/index.html")" = "$AFTER"
test "$(sha "$ROOT/assets/index-DkK6Hf1i.css")" = f513bde805a018ebece65032ed31ee45a2e6a0a7196130dca39dd7acdfcfa3e9
test "$(sha "$ROOT/assets/RealAquacultureWorkspace-DGsHhifN.css")" = 906b5bd5905f9024216c0b07d638ad36877c4889b77e277b6952d8cfaf01e781
for i in "${!JS[@]}"; do
  name=${JS[$i]}
  test "$(sha "$STAGE/assets/$name")" = "${JS_SHA[$i]}"
  test ! -e "$ROOT/assets/$name" || test "$(sha "$ROOT/assets/$name")" = "${JS_SHA[$i]}"
done
nginx -t >/dev/null 2>&1
if test "$1" = --check; then
  printf 'status=DRY_RUN_READY assets=2 map_boundary=excluded\n'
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
    cp -p "$BACKUP" "$ROOT/.index.html.region-restore" && mv -f "$ROOT/.index.html.region-restore" "$ROOT/index.html" || status=REQUIRES_ATTENTION
  fi
  printf 'status=%s backup=%s\n' "$status" "$BACKUP"
  exit 1
}
trap rollback ERR
for i in "${!JS[@]}"; do
  name=${JS[$i]}
  if test ! -e "$ROOT/assets/$name"; then
    install -m 0644 -o 0 -g 0 "$STAGE/assets/$name" "$ROOT/assets/.$name.region-new"
    mv -f "$ROOT/assets/.$name.region-new" "$ROOT/assets/$name"
  fi
done
uid=$(stat -c '%u' "$ROOT/index.html")
gid=$(stat -c '%g' "$ROOT/index.html")
mode=$(stat -c '%a' "$ROOT/index.html")
install -m "$mode" -o "$uid" -g "$gid" "$STAGE/index.html" "$ROOT/.index.html.region-new"
mv -f "$ROOT/.index.html.region-new" "$ROOT/index.html"
switched=1
nginx -t >/dev/null 2>&1
test "$(curl --silent --show-error --fail --max-time 10 --resolve "$HOST:443:127.0.0.1" "https://$HOST/screens/overview" | sha256sum | cut -d' ' -f1)" = "$AFTER"
test "$(curl --silent --show-error --output /dev/null --write-out '%{http_code}' --max-time 10 --resolve "$HOST:443:127.0.0.1" "https://$HOST/api/iot/admin/v1/screens")" = 401
test "$(sha "$VHOST")" = "$VHOST_SHA"
trap - ERR
printf 'status=APPLIED index_sha=%s\n' "$(sha "$ROOT/index.html")"
