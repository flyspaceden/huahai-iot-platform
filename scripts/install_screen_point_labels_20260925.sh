#!/bin/bash
# Install one reviewed admin API module; preserve the previous file for rollback.
set -euo pipefail
umask 077

STAGE=/tmp/huahai-screen-point-labels-20260925
TARGET=/opt/huahai-iot-platform/src/huahai_iot_admin/screens_channels.py
BACKUP=/data/backups/huahai-screen-point-labels-20260925
LOCK=/run/huahai-aquaculture-release.lock
BEFORE=641193b9884f9d03e13f1901ab651e708256e5e9df319f493159f912beb0f442
AFTER=1da2a451c9418d7d7b2b389d6e7ec1eae38d44614a26dbda1137c9e2150301bb

test "$#" -eq 1
case "$1" in --check|--apply|--rollback) ;; *) exit 2 ;; esac
test "$(id -u)" -eq 0
sha() { sha256sum "$1" | cut -d' ' -f1; }
ready() {
  for attempt in {1..30}; do
    if curl --fail --silent --output /dev/null --max-time 2 http://127.0.0.1:8081/readyz; then return 0; fi
    sleep 1
  done
  return 1
}
test -f "$LOCK" && test ! -L "$LOCK"
exec 9<>"$LOCK"
flock -n 9
test -f "$TARGET" && test ! -L "$TARGET"
test -d "$STAGE" && test ! -L "$STAGE"
test -f "$STAGE/screens_channels.py" && test ! -L "$STAGE/screens_channels.py"
test "$(sha "$STAGE/screens_channels.py")" = "$AFTER"

if test "$1" = --rollback; then
  test -f "$BACKUP/screens_channels.py" && test ! -L "$BACKUP/screens_channels.py"
  test "$(sha "$BACKUP/screens_channels.py")" = "$BEFORE"
  test "$(sha "$TARGET")" = "$AFTER"
  cp -p "$BACKUP/screens_channels.py" "${TARGET}.point-label-restore"
  mv -f "${TARGET}.point-label-restore" "$TARGET"
  systemctl restart huahai-iot-admin.service
  ready
  test "$(sha "$TARGET")" = "$BEFORE"
  printf 'status=ROLLED_BACK backup=%s\n' "$BACKUP"
  exit 0
fi

test "$(sha "$TARGET")" = "$BEFORE"
test ! -e "$BACKUP"
test "$(systemctl is-active huahai-iot-admin.service)" = active
test "$(docker exec -i huahai-iot-postgres-1 sh -eu -c 'export PGPASSWORD="$(tr -d "\r\n" </run/secrets/postgres_superuser_password)"; exec psql -X -v ON_ERROR_STOP=1 -U huahai_owner -d huahai_iot -At' <<'SQL'
SELECT to_regprocedure('admin_rpc.measurement_points(uuid)') IS NOT NULL
AND has_function_privilege('huahai_admin_login','admin_rpc.measurement_points(uuid)','EXECUTE');
SQL
)" = t
if test "$1" = --check; then
  printf 'status=DRY_RUN_READY file=screens_channels.py\n'
  exit 0
fi

mkdir -m 700 "$BACKUP"
cp -p "$TARGET" "$BACKUP/screens_channels.py"
switched=0
rollback_on_error() {
  status=ROLLED_BACK
  trap - ERR
  set +e
  if test "$switched" -eq 1; then
    cp -p "$BACKUP/screens_channels.py" "${TARGET}.point-label-restore" &&
      mv -f "${TARGET}.point-label-restore" "$TARGET" || status=REQUIRES_ATTENTION
    systemctl restart huahai-iot-admin.service || status=REQUIRES_ATTENTION
    ready || status=REQUIRES_ATTENTION
  fi
  printf 'status=%s backup=%s\n' "$status" "$BACKUP"
  exit 1
}
trap rollback_on_error ERR
mode=$(stat -c '%a' "$TARGET")
uid=$(stat -c '%u' "$TARGET")
gid=$(stat -c '%g' "$TARGET")
install -m "$mode" -o "$uid" -g "$gid" "$STAGE/screens_channels.py" "${TARGET}.point-label-new"
mv -f "${TARGET}.point-label-new" "$TARGET"
switched=1
systemctl restart huahai-iot-admin.service
test "$(systemctl is-active huahai-iot-admin.service)" = active
ready
test "$(sha "$TARGET")" = "$AFTER"
trap - ERR
printf 'status=APPLIED file=screens_channels.py backup=%s\n' "$BACKUP"
