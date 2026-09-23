#!/bin/bash
set -euo pipefail
umask 077
ROOT=/data/backups/huahai-screen-trend-20260923T195148Z
BACKUP="$ROOT/huahai_iot.dump"
MIG="$ROOT/002_channel_trend_summary.sql"
LOG="$ROOT/002-migration-apply.log"
query() {
  docker exec -i huahai-iot-postgres-1 sh -eu -c 'export PGPASSWORD="$(tr -d "\r\n" </run/secrets/postgres_superuser_password)"; exec psql -X -v ON_ERROR_STOP=1 -U huahai_owner -d huahai_iot -At -F "|"'
}
test -s "$BACKUP"
test "$(sha256sum "$BACKUP" | cut -d' ' -f1)" = "5527f48edcba6cab84050c53ea68a3efa72b53f0d7da36d88ea8313610df0400"
test -s "$MIG"
test "$(sha256sum "$MIG" | cut -d' ' -f1)" = "29aba0c2886b86014462f0dd71a23b3b71617bbf2146a9a0ced958395e14c43b"
test ! -e "$LOG"
BEFORE=$(query <<'SQL'
SELECT (SELECT count(*) FROM iot.organizations),(SELECT count(*) FROM iot.stations),(SELECT count(*) FROM iot.gateways),(SELECT count(*) FROM iot.sensors),(SELECT count(*) FROM iot.screen_configuration_state);
SQL
)
PRESENT=$(query <<'SQL'
SELECT to_regprocedure('admin_rpc.screen_channel_summary(uuid,uuid,text,bigint,bigint,integer)') IS NOT NULL;
SQL
)
test "$PRESENT" = f
query < "$MIG" > "$LOG" 2>&1
AFTER=$(query <<'SQL'
SELECT (SELECT count(*) FROM iot.organizations),(SELECT count(*) FROM iot.stations),(SELECT count(*) FROM iot.gateways),(SELECT count(*) FROM iot.sensors),(SELECT count(*) FROM iot.screen_configuration_state);
SQL
)
test "$BEFORE" = "$AFTER"
VERIFY=$(query <<'SQL'
SELECT to_regprocedure('admin_rpc.screen_channel_summary(uuid,uuid,text,bigint,bigint,integer)') IS NOT NULL,has_function_privilege('huahai_admin_login','admin_rpc.screen_channel_summary(uuid,uuid,text,bigint,bigint,integer)','EXECUTE');
SQL
)
test "$VERIFY" = 't|t'
printf 'status=MIGRATION_002_APPLIED\n'
printf 'business_counts=%s\n' "$AFTER"
printf 'execute_grant=%s\n' "$VERIFY"
sha256sum "$LOG"
systemctl is-active huahai-iot-admin.service
