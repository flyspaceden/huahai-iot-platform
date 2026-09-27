#!/usr/bin/env bash
# Read-only production verification after migration 023.
set -euo pipefail
test "$(id -u)" -eq 0
test "$(systemctl is-active huahai-iot-admin.service)" = active
test "$(systemctl is-active huahai-iot.service)" = active
test "$(docker inspect huahai-iot-postgres-1 --format '{{.State.Health.Status}}')" = healthy

docker exec -i huahai-iot-postgres-1 sh -euc '
  export PGPASSWORD="$(tr -d "\r\n" </run/secrets/postgres_superuser_password)"
  exec psql -X -v ON_ERROR_STOP=1 -A -t -F "|" -U huahai_owner -d huahai_iot
' <<'SQL'
SELECT 'migration', migration_key, status, contract_checksum
FROM iam.schema_migrations WHERE migration_key='023_admin_self_approval';
SELECT 'admin_self_approval', users.login_name,
  iam.admin_can_self_approve(users.user_id),
  admin_rpc.phase5_select_checker(users.user_id, NULL, NULL, 'metric.change.review', true)=users.user_id
FROM iam.admin_users AS users WHERE lower(users.login_name)='admin';
SELECT 'other_account_self_approval_count', count(*)
FROM iam.admin_users AS users
WHERE lower(users.login_name)<>'admin' AND iam.admin_can_self_approve(users.user_id);
SELECT 'business_counts',
  (SELECT count(*) FROM iot.stations),
  (SELECT count(*) FROM iot.gateways),
  (SELECT count(*) FROM iot.sensors),
  (SELECT count(*) FROM iot.ingest_messages);
SQL
