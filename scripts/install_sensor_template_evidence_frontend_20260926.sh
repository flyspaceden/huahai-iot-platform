#!/bin/bash
# Release the template-editor fix and its referenced immutable JS chunks.
set -euo pipefail
umask 077

ROOT=/var/www/huahai-iot-admin/dist/api
BASE=/var/backups/huahai-sensor-template-evidence-20260926-retry1
ARCHIVE="$BASE/release.tar.gz"
STAGE="$BASE/stage"
BACKUP="$BASE/index-before.html"
HOST=iot-admin.huahainongke.com
VHOST=/www/server/panel/vhost/nginx/iot-admin.huahainongke.com.conf
BEFORE=d513f853807b27732ac06f45a7a51067daa796a5039b68fa405bc5c1adc46d3a
AFTER=7e08b838f1aa96d9a7a669b075f12261b2704b492596c0e1d8a8d98be06ba31b
ARCHIVE_SHA=b724c6d0044cd0cca98976e4086d6b0a80d973623f30e288ce03d3547719a4bb
ASSETS=(index-Dr0ZLBvq.js ScreenMapGeo-BGuLJEPH.js RealAquacultureWorkspace-DZxIyest.js)
ASSET_SHA=(
  8329c178ef5babc7ac39a138a7550bcff0556b8d598bcebce9a6d8667fa49d78
  70cd5ff8e87c144fb1311fe49a77b57a2cfa37081ce325cc6c56d93cd0a9880b
  87b4e7020b5f6c76d1b261a0fcbf3b3a58f2d9ea68e0f3713b76ffc56f92cb5e
)
VHOST_SHA=f6422bb858fea77156df71dbae4aef9d2de53180663f340f4a8e7b0e874fe673

test "$#" -eq 1
case "$1" in --stage|--check|--apply|--rollback) ;; *) exit 2 ;; esac
test "$(id -u)" -eq 0
sha() { sha256sum "$1" | cut -d' ' -f1; }
test -f "$ARCHIVE" && test ! -L "$ARCHIVE"
test "$(sha "$ARCHIVE")" = "$ARCHIVE_SHA"
test "$(sha "$VHOST")" = "$VHOST_SHA"

if test "$1" = --stage; then
  test ! -e "$STAGE"
  actual=$(tar -tzf "$ARCHIVE" | LC_ALL=C sort)
  expected=$(printf '%s\n' index.html "${ASSETS[@]/#/assets/}" | LC_ALL=C sort)
  test "$actual" = "$expected"
  mkdir -m 700 "$STAGE"
  tar -xzf "$ARCHIVE" -C "$STAGE" --no-same-owner --no-same-permissions
  chmod 700 "$STAGE/assets"
  bash "$0" --check
  printf 'status=STAGED archive_sha=%s\n' "$ARCHIVE_SHA"
  exit 0
fi

test -d "$STAGE" && test ! -L "$STAGE"
test "$(find "$STAGE" -type f | wc -l | tr -d ' ')" = 4
test "$(find "$STAGE" -type l | wc -l | tr -d ' ')" = 0
test "$(sha "$STAGE/index.html")" = "$AFTER"
for i in "${!ASSETS[@]}"; do
  test "$(sha "$STAGE/assets/${ASSETS[$i]}")" = "${ASSET_SHA[$i]}"
done
test -f "$ROOT/assets/china-provinces-CxOP5e91.geojson"
nginx -t >/dev/null 2>&1

if test "$1" = --rollback; then
  test -f "$BACKUP" && test ! -L "$BACKUP"
  test "$(sha "$BACKUP")" = "$BEFORE"
  test "$(sha "$ROOT/index.html")" = "$AFTER"
  cp -p "$BACKUP" "$ROOT/.index.html.evidence-restore"
  mv -f "$ROOT/.index.html.evidence-restore" "$ROOT/index.html"
  test "$(sha "$ROOT/index.html")" = "$BEFORE"
  printf 'status=ROLLED_BACK backup=%s\n' "$BACKUP"
  exit 0
fi

test ! -e "$BACKUP"
test "$(sha "$ROOT/index.html")" = "$BEFORE"
if test "$1" = --check; then
  printf 'status=DRY_RUN_READY changed_assets=3 map_boundary=preserved\n'
  exit 0
fi

exec 9>/run/huahai-screen-static-release.lock
flock -n 9
test "$(sha "$ROOT/index.html")" = "$BEFORE"
cp -p "$ROOT/index.html" "$BACKUP"
switched=0
rollback_on_error() {
  status=ROLLED_BACK
  trap - ERR
  set +e
  if test "$switched" -eq 1; then
    cp -p "$BACKUP" "$ROOT/.index.html.evidence-restore" &&
      mv -f "$ROOT/.index.html.evidence-restore" "$ROOT/index.html" || status=REQUIRES_ATTENTION
  fi
  printf 'status=%s backup=%s\n' "$status" "$BACKUP"
  exit 1
}
trap rollback_on_error ERR
for i in "${!ASSETS[@]}"; do
  name=${ASSETS[$i]}
  if test ! -e "$ROOT/assets/$name"; then
    install -m 0644 -o 0 -g 0 "$STAGE/assets/$name" "$ROOT/assets/.$name.evidence-new"
    mv -f "$ROOT/assets/.$name.evidence-new" "$ROOT/assets/$name"
  else
    test "$(sha "$ROOT/assets/$name")" = "${ASSET_SHA[$i]}"
  fi
done
uid=$(stat -c '%u' "$ROOT/index.html")
gid=$(stat -c '%g' "$ROOT/index.html")
mode=$(stat -c '%a' "$ROOT/index.html")
install -m "$mode" -o "$uid" -g "$gid" "$STAGE/index.html" "$ROOT/.index.html.evidence-new"
mv -f "$ROOT/.index.html.evidence-new" "$ROOT/index.html"
switched=1
nginx -t >/dev/null 2>&1
test "$(curl --silent --show-error --fail --max-time 10 --resolve "$HOST:443:127.0.0.1" "https://$HOST/screens/base/74cf36b1-516a-4568-a526-6023bb8d7807" | sha256sum | cut -d' ' -f1)" = "$AFTER"
test "$(curl --silent --show-error --output /dev/null --write-out '%{http_code}' --max-time 10 --resolve "$HOST:443:127.0.0.1" "https://$HOST/api/iot/admin/v1/screens")" = 401
test "$(sha "$VHOST")" = "$VHOST_SHA"
trap - ERR
printf 'status=APPLIED index_sha=%s backup=%s changed_assets=3\n' "$(sha "$ROOT/index.html")" "$BACKUP"
