#!/bin/bash
# Install the reviewed screen UI as immutable assets and one atomic HTML switch.
set -euo pipefail
umask 077

ROOT=/var/www/huahai-iot-admin/dist/api
BASE=/var/backups/huahai-screen-platform-command-queue-20260925
STAGE="$BASE/stage"
ARCHIVE="$BASE/release.tar.gz"
BACKUP="$BASE/index-before.html"
VHOST=/www/server/panel/vhost/nginx/iot-admin.huahainongke.com.conf
HOST=iot-admin.huahainongke.com
BEFORE=b057bd6f0789773f6caf0782afae65e9f28142d9aa77ec961ce761f3be4a7d1e
AFTER=53d0b56083e6b5976f8eb09f0e1e3481936dc817ace5120ab9d53e66254bf97a
VHOST_SHA=f6422bb858fea77156df71dbae4aef9d2de53180663f340f4a8e7b0e874fe673
ARCHIVE_SHA=aa5b3fd468ac7a6f753042cc7f89e8747d6c40b0035e1fd47a5380ff1c074210
ASSETS=(RealAquacultureWorkspace-B4IJ4Yw5.js RealAquacultureWorkspace-DGsHhifN.css ScreenMapGeo-Dm7k5CXd.js china-provinces-CxOP5e91.geojson index-AcE-HPgk.css index-BBuylFjv.js)
ASSET_SHA=(
  0cc7fc9f66f19e5e79607fd736d5c5f6a55f75bbdc257ddd25d791df1fe3b741
  906b5bd5905f9024216c0b07d638ad36877c4889b77e277b6952d8cfaf01e781
  b9d9fdf9314e23a8617f16b5c0800b2db7eb2cee9c160d7fe0043b653825f129
  99adfeded5223848bbe37a0a12f8023e11ee12161c7800521c27db42fdeac275
  4d3ca4826be6f36f97fe5fc7275754d0fe9f7844350022a8d33db0ec76b25e4a
  c4d9e7eff3d530dd33191cada4b7a6bbe46e4e1587228d44892f088db8ab0325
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
