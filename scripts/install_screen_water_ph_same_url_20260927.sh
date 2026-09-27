#!/bin/bash
# Patch one label in the live entry asset without changing its URL/module identity.
set -euo pipefail
umask 077

ROOT=/var/www/huahai-iot-admin/dist/api
BASE=/var/backups/huahai-screen-water-ph-20260927-retry1
STAGE="$BASE/stage"
BACKUP_INDEX="$BASE/index-before.html"
BACKUP_JS="$BASE/index-js-before.js"
VHOST=/www/server/panel/vhost/nginx/iot-admin.huahainongke.com.conf
HOST=iot-admin.huahainongke.com
BEFORE=d101f0f31efa1f11c47cfdb02864577c55124e462f6317215307640df3ca1b67
BEFORE_JS=dbfc85b5d5b956a39a649b1aa3e7645bb07365cc7a5aafebc4790ececea34379
AFTER=0fcd1668eb9ded8d2eb152c29a0e5cc5c9325aedbe80c8156b9a30153210ee1f
VHOST_SHA=f6422bb858fea77156df71dbae4aef9d2de53180663f340f4a8e7b0e874fe673
ASSET=index-D1Uf7UBw.js
ASSET_SHA=4826258402fff378cc1381ebf51f31c7382aca9b186836038720a88f99327552
EXISTING_ASSETS=(RealAquacultureWorkspace-DGsHhifN.css RealAquacultureWorkspace-DJiguvh3.js ScreenMapGeo-C0_Cly0F.js china-provinces-CxOP5e91.geojson index-CfagI4LF.css)

test "$#" -eq 1
case "$1" in --stage|--check|--apply) ;; *) exit 2;; esac
test "$(id -u)" -eq 0
sha() { sha256sum "$1" | cut -d' ' -f1; }

if test "$1" = --stage; then
  test ! -e "$BASE"
  test "$(sha "$ROOT/index.html")" = "$BEFORE"
  test "$(sha "$ROOT/assets/$ASSET")" = "$BEFORE_JS"
  test "$(sha "$VHOST")" = "$VHOST_SHA"
  for name in "${EXISTING_ASSETS[@]}"; do test -s "$ROOT/assets/$name"; done
  mkdir -m 700 "$BASE"
  mkdir -m 700 "$STAGE" "$STAGE/assets"
  python3 - "$ROOT" "$STAGE" "$ASSET" <<'PY'
from pathlib import Path
import hashlib
import sys

root, stage = Path(sys.argv[1]), Path(sys.argv[2])
asset = sys.argv[3]
sha = lambda b: hashlib.sha256(b).hexdigest()
old_index = (root / 'index.html').read_bytes()
old_js = (root / 'assets' / asset).read_bytes()
assert sha(old_index) == 'd101f0f31efa1f11c47cfdb02864577c55124e462f6317215307640df3ca1b67'
assert sha(old_js) == 'dbfc85b5d5b956a39a649b1aa3e7645bb07365cc7a5aafebc4790ececea34379'
needle = '水温 · 溶氧 · 氨氮'.encode()
replacement = '水温 · 水质PH · 溶氧 · 氨氮'.encode()
assert old_js.count(needle) == 1 and replacement not in old_js
new_js = old_js.replace(needle, replacement, 1)
assert sha(new_js) == '4826258402fff378cc1381ebf51f31c7382aca9b186836038720a88f99327552'
marker = b'<meta name="huahai-admin-mode" content="api" />'
revision = marker + b'\n    <meta name="huahai-screen-revision" content="water-ph-20260927" />'
assert old_index.count(marker) == 1 and b'huahai-screen-revision' not in old_index
new_index = old_index.replace(marker, revision, 1)
assert sha(new_index) == '0fcd1668eb9ded8d2eb152c29a0e5cc5c9325aedbe80c8156b9a30153210ee1f'
(stage / 'assets' / asset).write_bytes(new_js)
(stage / 'index.html').write_bytes(new_index)
PY
  chmod 0644 "$STAGE/index.html" "$STAGE/assets/$ASSET"
  test "$(sha "$STAGE/index.html")" = "$AFTER"
  test "$(sha "$STAGE/assets/$ASSET")" = "$ASSET_SHA"
  printf 'status=STAGED index_sha=%s asset_sha=%s asset_url_preserved=1\n' "$(sha "$STAGE/index.html")" "$(sha "$STAGE/assets/$ASSET")"
  exit 0
fi

test -d "$STAGE" && test ! -L "$STAGE"
test "$(stat -c '%u:%a' "$BASE")" = 0:700
test "$(stat -c '%u:%a' "$STAGE")" = 0:700
test "$(find "$STAGE" -type f | wc -l | tr -d ' ')" = 2
test "$(find "$STAGE" -type l | wc -l | tr -d ' ')" = 0
test ! -e "$BACKUP_INDEX" && test ! -e "$BACKUP_JS"
test "$(sha "$ROOT/index.html")" = "$BEFORE"
test "$(sha "$ROOT/assets/$ASSET")" = "$BEFORE_JS"
test "$(sha "$VHOST")" = "$VHOST_SHA"
test "$(sha "$STAGE/index.html")" = "$AFTER"
test "$(sha "$STAGE/assets/$ASSET")" = "$ASSET_SHA"
for name in "${EXISTING_ASSETS[@]}"; do test -s "$ROOT/assets/$name"; done
nginx -t >/dev/null 2>&1

if test "$1" = --check; then
  printf 'status=DRY_RUN_READY assets=1 scope=water-capability-label asset_url_preserved=1\n'
  exit 0
fi

exec 9>/run/huahai-screen-static-release.lock
flock -n 9
test "$(sha "$ROOT/index.html")" = "$BEFORE"
test "$(sha "$ROOT/assets/$ASSET")" = "$BEFORE_JS"
test "$(sha "$VHOST")" = "$VHOST_SHA"
cp -p "$ROOT/index.html" "$BACKUP_INDEX"
cp -p "$ROOT/assets/$ASSET" "$BACKUP_JS"
switched=1
rollback() {
  status=ROLLED_BACK
  trap - ERR
  set +e
  if test "$switched" -eq 1; then
    cp -p "$BACKUP_JS" "$ROOT/.$ASSET.water-ph-rollback" && mv -f "$ROOT/.$ASSET.water-ph-rollback" "$ROOT/assets/$ASSET" || status=REQUIRES_ATTENTION
    cp -p "$BACKUP_INDEX" "$ROOT/.index.html.water-ph-rollback" && mv -f "$ROOT/.index.html.water-ph-rollback" "$ROOT/index.html" || status=REQUIRES_ATTENTION
  fi
  printf 'status=%s backup_index=%s backup_js=%s\n' "$status" "$BACKUP_INDEX" "$BACKUP_JS"
  exit 1
}
trap rollback ERR
js_uid=$(stat -c '%u' "$ROOT/assets/$ASSET")
js_gid=$(stat -c '%g' "$ROOT/assets/$ASSET")
js_mode=$(stat -c '%a' "$ROOT/assets/$ASSET")
install -m "$js_mode" -o "$js_uid" -g "$js_gid" "$STAGE/assets/$ASSET" "$ROOT/.$ASSET.water-ph-new"
mv -f "$ROOT/.$ASSET.water-ph-new" "$ROOT/assets/$ASSET"
index_uid=$(stat -c '%u' "$ROOT/index.html")
index_gid=$(stat -c '%g' "$ROOT/index.html")
index_mode=$(stat -c '%a' "$ROOT/index.html")
install -m "$index_mode" -o "$index_uid" -g "$index_gid" "$STAGE/index.html" "$ROOT/.index.html.water-ph-new"
mv -f "$ROOT/.index.html.water-ph-new" "$ROOT/index.html"
nginx -t >/dev/null 2>&1
test "$(curl --silent --show-error --fail --max-time 10 --resolve "$HOST:443:127.0.0.1" "https://$HOST/screens/overview" | sha256sum | cut -d' ' -f1)" = "$AFTER"
test "$(curl --silent --show-error --fail --max-time 10 --resolve "$HOST:443:127.0.0.1" "https://$HOST/assets/$ASSET" | sha256sum | cut -d' ' -f1)" = "$ASSET_SHA"
test "$(curl --silent --show-error --output /dev/null --write-out '%{http_code}' --max-time 10 --resolve "$HOST:443:127.0.0.1" "https://$HOST/api/iot/admin/v1/screens")" = 401
test "$(sha "$VHOST")" = "$VHOST_SHA"
trap - ERR
printf 'status=APPLIED index_sha=%s asset_sha=%s backup_index=%s backup_js=%s asset_url_preserved=1\n' "$(sha "$ROOT/index.html")" "$(sha "$ROOT/assets/$ASSET")" "$BACKUP_INDEX" "$BACKUP_JS"
