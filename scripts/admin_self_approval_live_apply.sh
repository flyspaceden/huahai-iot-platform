#!/usr/bin/env bash
# Apply exactly migration 023 to the existing production PostgreSQL container.
# Both SQL files must have been staged in /tmp via the approved SSH path.
set -euo pipefail
umask 077

test "$(id -u)" -eq 0
test "$(docker inspect huahai-iot-postgres-1 --format '{{.State.Health.Status}}')" = healthy

source_sql=/tmp/huahai-admin-self-approval-20260927-023.sql
rollback_sql=/tmp/huahai-admin-self-approval-20260927-023-rollback.sql
expected_source=23f855a01391a0d7c4e158f240e472ffc9fd30fcd301046cf6755405c7de8493
expected_rollback=11163699ce9b8702232367dd2ba971649da5c64762a8acbd66e65890d12f9a58

test -f "$source_sql" && test -f "$rollback_sql"
test "$(sha256sum "$source_sql" | cut -d' ' -f1)" = "$expected_source"
test "$(sha256sum "$rollback_sql" | cut -d' ' -f1)" = "$expected_rollback"

psql_owner() {
  docker exec -i huahai-iot-postgres-1 sh -euc '
    export PGPASSWORD="$(tr -d "\r\n" </run/secrets/postgres_superuser_password)"
    exec psql -X -v ON_ERROR_STOP=1 -U huahai_owner -d huahai_iot "$@"
  ' sh "$@"
}

test "$(psql_owner -At -c "SELECT count(*) FROM iam.schema_migrations WHERE migration_key='023_admin_self_approval'")" = 0
test "$(psql_owner -At -c "SELECT count(*) FROM iam.admin_users WHERE lower(login_name)='admin' AND status='ACTIVE' AND mfa_status='ENROLLED'")" = 1

before_counts="$(psql_owner -At -F '|' -c 'SELECT (SELECT count(*) FROM iot.stations), (SELECT count(*) FROM iot.gateways), (SELECT count(*) FROM iot.sensors)')"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
backup_dir="/data/backups/huahai-admin-self-approval-20260927/$stamp"
install -d -o root -g root -m 0700 "$backup_dir"
install -o root -g root -m 0600 "$source_sql" "$backup_dir/023_admin_self_approval.sql"
install -o root -g root -m 0600 "$rollback_sql" "$backup_dir/023_admin_self_approval_rollback.sql"
test "$(sha256sum "$backup_dir/023_admin_self_approval.sql" | cut -d' ' -f1)" = "$expected_source"
test "$(sha256sum "$backup_dir/023_admin_self_approval_rollback.sql" | cut -d' ' -f1)" = "$expected_rollback"

docker exec huahai-iot-postgres-1 sh -euc '
  export PGPASSWORD="$(tr -d "\r\n" </run/secrets/postgres_superuser_password)"
  exec pg_dump -Fc -U huahai_owner -d huahai_iot
' > "$backup_dir/huahai_iot-before-023.dump"
test -s "$backup_dir/huahai_iot-before-023.dump"
docker exec -i huahai-iot-postgres-1 pg_restore --list \
  < "$backup_dir/huahai_iot-before-023.dump" > /dev/null
sha256sum "$backup_dir/huahai_iot-before-023.dump" \
  > "$backup_dir/huahai_iot-before-023.dump.sha256"
echo "BACKUP_VERIFIED $backup_dir"

psql_owner < "$backup_dir/023_admin_self_approval.sql" \
  > "$backup_dir/023_apply.log"

test "$(psql_owner -At -c "SELECT count(*) FROM iam.schema_migrations WHERE migration_key='023_admin_self_approval' AND status='APPLIED'")" = 1
test "$(psql_owner -At -c "SELECT iam.admin_can_self_approve(user_id) FROM iam.admin_users WHERE lower(login_name)='admin'")" = t
after_counts="$(psql_owner -At -F '|' -c 'SELECT (SELECT count(*) FROM iot.stations), (SELECT count(*) FROM iot.gateways), (SELECT count(*) FROM iot.sensors)')"
test "$before_counts" = "$after_counts"
echo "MIGRATION_023_APPLIED admin_self_approval=t business_counts=$after_counts"
