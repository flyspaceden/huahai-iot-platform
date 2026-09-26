#!/bin/bash
# Install the reviewed screen UI as immutable assets and one atomic HTML switch.
set -euo pipefail
umask 077

ROOT=/var/www/huahai-iot-admin/dist/api
BASE=/var/backups/huahai-screen-unified-display-20260926
STAGE="$BASE/stage"
ARCHIVE="$BASE/release.tar.gz"
BACKUP="$BASE/index-before.html"
VHOST=/www/server/panel/vhost/nginx/iot-admin.huahainongke.com.conf
HOST=iot-admin.huahainongke.com
BEFORE=79d343aea6aeb8272e5622a2ddf47acd65291bba1ee2cc7115535b13b80142e5
AFTER=0c6a2e215229b1473adf3b3f1078393eeb69b54da77632b00f0d94bb2cb12ea2
VHOST_SHA=f6422bb858fea77156df71dbae4aef9d2de53180663f340f4a8e7b0e874fe673
ARCHIVE_SHA=44e6dc94ff4430090198ec20454e5b18e12c653bce5e9483ff0394e107247f5d
ASSETS=(RealAquacultureWorkspace-B607onCI.js RealAquacultureWorkspace-DGsHhifN.css ScreenMapGeo-D_gGsTXw.js china-provinces-CxOP5e91.geojson index-DF28gmZy.css index-zxFGL9NX.js)
ASSET_SHA=(
  04b89308302ec8f9877f97127592ca1081e4cef73d7dff89f928d883b892c9ef
  906b5bd5905f9024216c0b07d638ad36877c4889b77e277b6952d8cfaf01e781
  4524ef1417f699c8d35cedc8c0127fec23b8fb9f80eaa70662bb1d26ee3fbd6b
  99adfeded5223848bbe37a0a12f8023e11ee12161c7800521c27db42fdeac275
  812dcdd13d6e8177b4e24f57d3d928b191262dc84a1c22f3bcd6b3a382e94504
  94a5c1c8e99a63fc31d2ae4e8fef0366a2358abf675e79367699f88d744aeb2c
)

test "$#" -eq 1
case "$1" in --stage|--check|--apply) ;; *) exit 2;; esac
test "$(id -u)" -eq 0
sha() { sha256sum "$1" | cut -d' ' -f1; }

if test "$1" = --stage; then
  test -f "$ARCHIVE" && test ! -L "$ARCHIVE"
  test "$(sha "$ARCHIVE")" = "$ARCHIVE_SHA"
  test ! -e "$STAGE"
  actual=$(tar -tzf "$ARCHIVE" | LC_ALL=C sort)
  expected=$(printf '%s\n' index.html "${ASSETS[@]/#/assets/}" | LC_ALL=C sort)
  test "$actual" = "$expected"
  mkdir -m 700 "$STAGE"
  tar -xzf "$ARCHIVE" -C "$STAGE" --no-same-owner --no-same-permissions
  chmod 700 "$STAGE/assets"
  bash "$0" --check
  printf 'status=STAGED archive_sha=%s\n' "$(sha "$ARCHIVE")"
  exit 0
fi

test -d "$STAGE" && test ! -L "$STAGE"
test "$(stat -c '%u:%a' "$STAGE")" = 0:700
test "$(find "$STAGE" -type f | wc -l | tr -d ' ')" = 7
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
test "$(find "$STAGE" -name '*.geojson' | wc -l | tr -d ' ')" = 1
nginx -t >/dev/null 2>&1

if test "$1" = --check; then
  printf 'status=DRY_RUN_READY assets=6 map_boundary=existing\n'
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
    cp -p "$BACKUP" "$ROOT/.index.html.map-restore-rollback" && mv -f "$ROOT/.index.html.map-restore-rollback" "$ROOT/index.html" || status=REQUIRES_ATTENTION
  fi
  printf 'status=%s backup=%s\n' "$status" "$BACKUP"
  exit 1
}
trap rollback ERR
for i in "${!ASSETS[@]}"; do
  name=${ASSETS[$i]}
  if test ! -e "$ROOT/assets/$name"; then
    install -m 0644 -o 0 -g 0 "$STAGE/assets/$name" "$ROOT/assets/.$name.map-restore-new"
    mv -f "$ROOT/assets/.$name.map-restore-new" "$ROOT/assets/$name"
  fi
done
uid=$(stat -c '%u' "$ROOT/index.html")
gid=$(stat -c '%g' "$ROOT/index.html")
mode=$(stat -c '%a' "$ROOT/index.html")
install -m "$mode" -o "$uid" -g "$gid" "$STAGE/index.html" "$ROOT/.index.html.map-restore-new"
mv -f "$ROOT/.index.html.map-restore-new" "$ROOT/index.html"
switched=1
nginx -t >/dev/null 2>&1
test "$(curl --silent --show-error --fail --max-time 10 --resolve "$HOST:443:127.0.0.1" "https://$HOST/screens/overview" | sha256sum | cut -d' ' -f1)" = "$AFTER"
test "$(curl --silent --show-error --output /dev/null --write-out '%{http_code}' --max-time 10 --resolve "$HOST:443:127.0.0.1" "https://$HOST/api/iot/admin/v1/screens")" = 401
test "$(sha "$VHOST")" = "$VHOST_SHA"
trap - ERR
printf 'status=APPLIED index_sha=%s backup=%s assets=6\n' "$(sha "$ROOT/index.html")" "$BACKUP"
