#!/bin/bash
# Install only the reviewed screen frontend bundle; retain an atomic entrypoint rollback.
set -euo pipefail
umask 077

ROOT=/var/www/huahai-iot-admin/dist/api
BASE=/var/backups/huahai-screen-quality-hide-20260927
STAGE="$BASE/stage"
ARCHIVE="$BASE/release.tar.gz"
BACKUP="$BASE/index-before.html"
VHOST=/www/server/panel/vhost/nginx/iot-admin.huahainongke.com.conf
HOST=iot-admin.huahainongke.com
BEFORE=cfa180ec8445d923fe993c46590843549b51a0a930e32f69f95f03d01663e418
AFTER=d101f0f31efa1f11c47cfdb02864577c55124e462f6317215307640df3ca1b67
VHOST_SHA=f6422bb858fea77156df71dbae4aef9d2de53180663f340f4a8e7b0e874fe673
ARCHIVE_SHA=5c268131b25560ddd084d5ccb4ac37470140d014a84329e2c184eb7aad470359
ASSETS=(RealAquacultureWorkspace-DGsHhifN.css RealAquacultureWorkspace-DJiguvh3.js ScreenMapGeo-C0_Cly0F.js china-provinces-CxOP5e91.geojson index-CfagI4LF.css index-D1Uf7UBw.js)
ASSET_SHA=(
  906b5bd5905f9024216c0b07d638ad36877c4889b77e277b6952d8cfaf01e781
  59940b25ceb950ced0f64e99b93b41f2173e640cfb2b90b275add67e38805e29
  921a3ca4c425a56cb33c5568df39ae0d958dfeda57840807033e6018198a30cb
  99adfeded5223848bbe37a0a12f8023e11ee12161c7800521c27db42fdeac275
  760809e75c9b74df56e4f29b9e9e11e02cfa9a9915d134db61f3ba67296e3d45
  dbfc85b5d5b956a39a649b1aa3e7645bb07365cc7a5aafebc4790ececea34379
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
    cp -p "$BACKUP" "$ROOT/.index.html.quality-restore" && mv -f "$ROOT/.index.html.quality-restore" "$ROOT/index.html" || status=REQUIRES_ATTENTION
  fi
  printf 'status=%s backup=%s\n' "$status" "$BACKUP"
  exit 1
}
trap rollback ERR
for i in "${!ASSETS[@]}"; do
  name=${ASSETS[$i]}
  if test ! -e "$ROOT/assets/$name"; then
    install -m 0644 -o 0 -g 0 "$STAGE/assets/$name" "$ROOT/assets/.$name.quality-new"
    mv -f "$ROOT/assets/.$name.quality-new" "$ROOT/assets/$name"
  fi
done
uid=$(stat -c '%u' "$ROOT/index.html")
gid=$(stat -c '%g' "$ROOT/index.html")
mode=$(stat -c '%a' "$ROOT/index.html")
install -m "$mode" -o "$uid" -g "$gid" "$STAGE/index.html" "$ROOT/.index.html.quality-new"
mv -f "$ROOT/.index.html.quality-new" "$ROOT/index.html"
switched=1
nginx -t >/dev/null 2>&1
test "$(curl --silent --show-error --fail --max-time 10 --resolve "$HOST:443:127.0.0.1" "https://$HOST/screens/overview" | sha256sum | cut -d' ' -f1)" = "$AFTER"
test "$(curl --silent --show-error --output /dev/null --write-out '%{http_code}' --max-time 10 --resolve "$HOST:443:127.0.0.1" "https://$HOST/api/iot/admin/v1/screens")" = 401
test "$(sha "$VHOST")" = "$VHOST_SHA"
trap - ERR
printf 'status=APPLIED index_sha=%s backup=%s assets=6\n' "$(sha "$ROOT/index.html")" "$BACKUP"

