#!/bin/bash
# Apply only the reviewed screen catalog read fix and monotonic session RPCs.
set -euo pipefail
umask 077

STAGE=/data/releases/huahai-screen-504-fix-20260924
BACKUP=/data/backups/huahai-screen-504-fix-20260924
RUNTIME=/opt/huahai-iot-platform/src/huahai_iot_admin/screens.py
RUNTIME_DIR=/opt/huahai-iot-platform/src/huahai_iot_admin
LOCK=/run/huahai-aquaculture-release.lock
FORWARD="$STAGE/sql/003_session_activity_monotonic.sql"
REVERSE="$STAGE/sql/003_session_activity_monotonic_rollback.sql"
CANDIDATE="$STAGE/src/screens.py"
BEFORE=f99d861c1b92d3eac8fe8455136703def82b4ce924385841b7a0fa06edb5629a
AFTER=1c6c898096a47a10755a17e2e7886ec31170be8ce7680d3ef6b4f0ebd05ef3c4
SQL_SHA=8e7d115d7d78b229d78f27dfc96174db296cafffd57003b7d656c08fcbed7954
REVERSE_SHA=04df5c968988cd40ab465ce3b18db5a89c6e2c1cd33f05130df810cbc7c8dd32
OLD_FUNCTIONS=rotate_session:b990e0a7bda18a926dc66431d6e5aacf,touch_session:66d0ba8174d4a382e19c87aa3ed95dd2

sha() { sha256sum "$1" | cut -d' ' -f1; }
pg() {
  docker exec -i huahai-iot-postgres-1 sh -eu -c \
    'export PGPASSWORD="$(tr -d "\r\n" </run/secrets/postgres_superuser_password)"; exec psql -X -v ON_ERROR_STOP=1 -U huahai_owner -d huahai_iot -At'
}
wait_ready() {
  for attempt in {1..60}; do
    if curl --fail --silent --output /dev/null --max-time 2 http://127.0.0.1:8081/readyz; then
      return 0
    fi
    sleep 1
  done
  return 1
}
functions_digest() {
  pg <<'SQL'
SELECT string_agg(p.proname||':'||md5(pg_get_functiondef(p.oid)),',' ORDER BY p.proname)
FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
WHERE n.nspname='admin_rpc' AND p.proname IN ('touch_session','rotate_session');
SQL
}
security_contract() {
  pg <<'SQL'
SELECT count(*)=2 AND bool_and(p.prosecdef AND pg_get_userbyid(p.proowner)='huahai_admin_rpc_owner')
FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
WHERE n.nspname='admin_rpc' AND p.proname IN ('touch_session','rotate_session');
SELECT has_function_privilege('huahai_admin_login',
  'admin_rpc.touch_session(uuid,timestamptz,timestamptz)', 'EXECUTE')
  AND has_function_privilege('huahai_admin_login',
  'admin_rpc.rotate_session(character,jsonb,timestamptz)', 'EXECUTE');
SELECT count(*)=1 FROM pg_trigger WHERE tgrelid='iam.admin_sessions'::regclass
  AND tgname='admin_sessions_update_guard' AND tgenabled='O';
SELECT usesuper FROM pg_user WHERE usename='huahai_owner';
SQL
}

test "$#" -eq 1
test "$1" = --check || test "$1" = --apply
test "$(id -u)" -eq 0
test -d "$STAGE" && test ! -L "$STAGE"
test "$(stat -c '%u:%a' "$STAGE")" = 0:700
test ! -e "$BACKUP"
for file in "$FORWARD" "$REVERSE" "$CANDIDATE"; do
  test -f "$file" && test ! -L "$file"
  test "$(stat -c '%u:%h' "$file")" = 0:1
done
test "$(sha "$FORWARD")" = "$SQL_SHA"
test "$(sha "$REVERSE")" = "$REVERSE_SHA"
test "$(sha "$CANDIDATE")" = "$AFTER"
test -f "$RUNTIME" && test ! -L "$RUNTIME"
test "$(sha "$RUNTIME")" = "$BEFORE"
test "$(functions_digest)" = "$OLD_FUNCTIONS"
test "$(security_contract)" = $'t\nt\nt\nt'
test "$(systemctl is-active huahai-iot-admin.service)" = active
wait_ready
python3 - "$CANDIDATE" <<'PY'
import pathlib, sys
source = pathlib.Path(sys.argv[1]).read_bytes()
compile(source, sys.argv[1], 'exec')
PY
if test "$1" = --check; then
  printf 'status=DRY_RUN_READY file=1 functions=2 trigger=preserved\n'
  exit 0
fi

test -f "$LOCK" && test ! -L "$LOCK"
exec 9<>"$LOCK"
flock -n 9
test "$(sha "$RUNTIME")" = "$BEFORE"
test "$(functions_digest)" = "$OLD_FUNCTIONS"
test ! -e "$BACKUP"
mkdir -m 700 "$BACKUP"
cp -p "$RUNTIME" "$BACKUP/screens-before.py"
test "$(sha "$BACKUP/screens-before.py")" = "$BEFORE"
pg <<'SQL' >"$BACKUP/touch-session-before.sql"
SELECT pg_get_functiondef(p.oid) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
WHERE n.nspname='admin_rpc' AND p.proname='touch_session';
SQL
pg <<'SQL' >"$BACKUP/rotate-session-before.sql"
SELECT pg_get_functiondef(p.oid) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
WHERE n.nspname='admin_rpc' AND p.proname='rotate_session';
SQL
test -s "$BACKUP/touch-session-before.sql" && test -s "$BACKUP/rotate-session-before.sql"
docker exec -i huahai-iot-postgres-1 sh -eu -c \
  'export PGPASSWORD="$(tr -d "\r\n" </run/secrets/postgres_superuser_password)"; exec pg_dump -Fc -U huahai_owner -d huahai_iot' \
  >"$BACKUP/huahai_iot_before.dump"
test -s "$BACKUP/huahai_iot_before.dump"
docker exec -i huahai-iot-postgres-1 pg_restore -l <"$BACKUP/huahai_iot_before.dump" >/dev/null
printf 'backup_sha=%s\n' "$(sha "$BACKUP/huahai_iot_before.dump")"

db_applied=0
file_installed=0
rollback() {
  status=ROLLED_BACK
  trap - ERR
  set +e
  if test "$file_installed" -eq 1; then
    cp -p "$BACKUP/screens-before.py" "$RUNTIME_DIR/.screens.py.504-restore" &&
      mv -f "$RUNTIME_DIR/.screens.py.504-restore" "$RUNTIME" || status=REQUIRES_ATTENTION
  fi
  if test "$db_applied" -eq 1; then
    pg <"$REVERSE" >/dev/null || status=REQUIRES_ATTENTION
  fi
  if test "$file_installed" -eq 1; then
    systemctl restart huahai-iot-admin.service || status=REQUIRES_ATTENTION
    wait_ready || status=REQUIRES_ATTENTION
  fi
  printf 'status=%s backup=%s\n' "$status" "$BACKUP"
  exit 1
}
trap rollback ERR
pg <"$FORWARD" >/dev/null
db_applied=1
test "$(security_contract)" = $'t\nt\nt\nt'
test "$(functions_digest)" != "$OLD_FUNCTIONS"
group=$(stat -c '%g' "$RUNTIME")
mode=$(stat -c '%a' "$RUNTIME")
install -m "$mode" -o 0 -g "$group" "$CANDIDATE" "$RUNTIME_DIR/.screens.py.504-new"
mv -f "$RUNTIME_DIR/.screens.py.504-new" "$RUNTIME"
file_installed=1
systemctl restart huahai-iot-admin.service
test "$(systemctl is-active huahai-iot-admin.service)" = active
wait_ready
test "$(sha "$RUNTIME")" = "$AFTER"
test "$(curl --silent --show-error --output /dev/null --write-out '%{http_code}' --max-time 5 \
  http://127.0.0.1:8081/api/iot/admin/v1/screens/74cf36b1-516a-4568-a526-6023bb8d7807/bootstrap)" = 401
trap - ERR
printf 'status=APPLIED backup=%s file_sha=%s\n' "$BACKUP" "$(sha "$RUNTIME")"
