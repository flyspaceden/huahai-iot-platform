#!/bin/bash
# Install the reviewed screen UI as immutable assets and one atomic HTML switch.
set -euo pipefail
umask 077

ROOT=/var/www/huahai-iot-admin/dist/api
BASE=/var/backups/huahai-screen-device-trend-row-20260926
STAGE="$BASE/stage"
ARCHIVE="$BASE/release.tar.gz"
BACKUP="$BASE/index-before.html"
VHOST=/www/server/panel/vhost/nginx/iot-admin.huahainongke.com.conf
HOST=iot-admin.huahainongke.com
BEFORE=65835c3f6293901db52030c57bb5e2b439581c3dfc890823a92f3747afc28387
AFTER=881277868adf10c8fb91c957aa9180f62e14f018b8bd669c1eab414f213fdef7
VHOST_SHA=f6422bb858fea77156df71dbae4aef9d2de53180663f340f4a8e7b0e874fe673
ARCHIVE_SHA=fd8ff4f15f9c4827883db66f59c0f997803a63d66fac53deafd76c02318b0720
ASSETS=(RealAquacultureWorkspace-DGsHhifN.css RealAquacultureWorkspace-DNGis3k6.js ScreenMapGeo-B0jzmQ1Y.js china-provinces-CxOP5e91.geojson index-DZsKlgB4.js index-lIpwKB7o.css)
ASSET_SHA=(
  906b5bd5905f9024216c0b07d638ad36877c4889b77e277b6952d8cfaf01e781
  976f70c003556834a6b5844864150032a5930dfdad7c8d2f1e5f2082c7c84de0
  0f0641a0e2abb3009d462bfba672b9d060822c3ca6bc364662a7409dd1b9fe72
  99adfeded5223848bbe37a0a12f8023e11ee12161c7800521c27db42fdeac275
  31d068445d1c52388ce4cef59ed7cd6269c29b4538e969d03651bcac473dd092
  27ec9652004fa6a3e0dce67b6a199c276e141d9e23604e4ee90b8e3b251c9b9b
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
