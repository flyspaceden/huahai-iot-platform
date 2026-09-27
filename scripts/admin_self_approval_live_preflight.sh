#!/usr/bin/env bash
# Read-only preflight for migration 023. Run as root on the Huahai IoT host.
set -euo pipefail

test "$(id -u)" -eq 0
test "$(docker inspect huahai-iot-postgres-1 --format '{{.State.Health.Status}}')" = healthy

docker exec -i huahai-iot-postgres-1 sh -euc '
  export PGPASSWORD="$(tr -d "\r\n" </run/secrets/postgres_superuser_password)"
  exec psql -X -v ON_ERROR_STOP=1 -A -t -F "|" -U huahai_owner -d huahai_iot
' <<'SQL'
SELECT 'database', current_database(), current_user;
SELECT 'migration', migration_key, status, contract_checksum
FROM iam.schema_migrations
WHERE migration_key IN ('012_admin_calibration_write', '023_admin_self_approval')
ORDER BY migration_key;
SELECT 'admin_prerequisite', users.login_name, users.status, users.mfa_status,
  EXISTS (SELECT 1 FROM iam.admin_mfa_credentials AS credential
    WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
      AND credential.revoked_at IS NULL),
  EXISTS (SELECT 1 FROM iam.user_roles AS binding
    JOIN iam.roles AS role ON role.role_id=binding.role_id
    WHERE binding.user_id=users.user_id AND role.role_code='PLATFORM_SUPER_ADMIN'
      AND role.status='ACTIVE' AND binding.valid_from<=now()
      AND (binding.valid_until IS NULL OR binding.valid_until>now()))
FROM iam.admin_users AS users WHERE lower(users.login_name)='admin';
SELECT 'business_counts',
  (SELECT count(*) FROM iot.stations),
  (SELECT count(*) FROM iot.gateways),
  (SELECT count(*) FROM iot.sensors),
  (SELECT count(*) FROM iot.ingest_messages);
SQL
