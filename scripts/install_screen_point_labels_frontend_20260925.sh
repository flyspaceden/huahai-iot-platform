#!/bin/bash
# Publish a reviewed five-file screen bundle with an exact-hash HTML switch.
set -euo pipefail
umask 077

ROOT=/var/www/huahai-iot-admin/dist/api
BASE=/var/backups/huahai-screen-point-labels-frontend-20260925
STAGE="$BASE/stage"
ARCHIVE="$BASE/release.tar.gz"
BACKUP="$BASE/index-before.html"
VHOST=/www/server/panel/vhost/nginx/iot-admin.huahainongke.com.conf
HOST=iot-admin.huahainongke.com
BEFORE=099cfef0e65b9dee43d39967415a21fd0e94c9e25037d71370d4a3b184c810de
AFTER=d00fdaca5b47f54fff177a5ac3707c1c8733ca640bb49471b815c7311eb0a280
VHOST_SHA=f6422bb858fea77156df71dbae4aef9d2de53180663f340f4a8e7b0e874fe673
ARCHIVE_SHA=502e7486e4550d2fd8ec51fd7cf5d6bfd2d12d4d772bacc227c39954f721b51c
ASSETS=(index-CEweTi1i.js index-DXEchL1w.css RealAquacultureWorkspace-BCCYtupx.js RealAquacultureWorkspace-DGsHhifN.css)
ASSET_SHA=(
  c78fb48520c3d8d14f802d6730947dbaa5be0f9269add3df8acf58c8c8848604
  1dda404a072230b6a12b59c44568655f461c82874d30091fb6e55b8dc43982f0
  47181c609b1422800b416c8c7194e540aff739d7cc08791721996d2e9b61a74d
  906b5bd5905f9024216c0b07d638ad36877c4889b77e277b6952d8cfaf01e781
)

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
test "$(find "$STAGE" -type f | wc -l | tr -d ' ')" = 5
test "$(find "$STAGE" -type l | wc -l | tr -d ' ')" = 0
test "$(sha "$STAGE/index.html")" = "$AFTER"
for i in "${!ASSETS[@]}"; do
  test "$(sha "$STAGE/assets/${ASSETS[$i]}")" = "${ASSET_SHA[$i]}"
done
test "$(find "$STAGE" -name '*.geojson' | wc -l | tr -d ' ')" = 0
nginx -t >/dev/null 2>&1

if test "$1" = --rollback; then
  test -f "$BACKUP" && test ! -L "$BACKUP"
  test "$(sha "$BACKUP")" = "$BEFORE"
  test "$(sha "$ROOT/index.html")" = "$AFTER"
  cp -p "$BACKUP" "$ROOT/.index.html.point-label-restore"
  mv -f "$ROOT/.index.html.point-label-restore" "$ROOT/index.html"
  test "$(sha "$ROOT/index.html")" = "$BEFORE"
  printf 'status=ROLLED_BACK backup=%s\n' "$BACKUP"
  exit 0
fi

test ! -e "$BACKUP"
test "$(sha "$ROOT/index.html")" = "$BEFORE"
if test "$1" = --check; then
  printf 'status=DRY_RUN_READY assets=4 map_boundary=excluded\n'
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
    cp -p "$BACKUP" "$ROOT/.index.html.point-label-restore" &&
      mv -f "$ROOT/.index.html.point-label-restore" "$ROOT/index.html" || status=REQUIRES_ATTENTION
  fi
  printf 'status=%s backup=%s\n' "$status" "$BACKUP"
  exit 1
}
trap rollback_on_error ERR
for i in "${!ASSETS[@]}"; do
  name=${ASSETS[$i]}
  if test ! -e "$ROOT/assets/$name"; then
    install -m 0644 -o 0 -g 0 "$STAGE/assets/$name" "$ROOT/assets/.$name.point-label-new"
    mv -f "$ROOT/assets/.$name.point-label-new" "$ROOT/assets/$name"
  else
    test "$(sha "$ROOT/assets/$name")" = "${ASSET_SHA[$i]}"
  fi
done
uid=$(stat -c '%u' "$ROOT/index.html")
gid=$(stat -c '%g' "$ROOT/index.html")
mode=$(stat -c '%a' "$ROOT/index.html")
install -m "$mode" -o "$uid" -g "$gid" "$STAGE/index.html" "$ROOT/.index.html.point-label-new"
mv -f "$ROOT/.index.html.point-label-new" "$ROOT/index.html"
switched=1
nginx -t >/dev/null 2>&1
test "$(curl --silent --show-error --fail --max-time 10 --resolve "$HOST:443:127.0.0.1" "https://$HOST/screens/base/74cf36b1-516a-4568-a526-6023bb8d7807" | sha256sum | cut -d' ' -f1)" = "$AFTER"
test "$(curl --silent --show-error --output /dev/null --write-out '%{http_code}' --max-time 10 --resolve "$HOST:443:127.0.0.1" "https://$HOST/api/iot/admin/v1/screens")" = 401
test "$(sha "$VHOST")" = "$VHOST_SHA"
trap - ERR
printf 'status=APPLIED index_sha=%s backup=%s assets=4\n' "$(sha "$ROOT/index.html")" "$BACKUP"
