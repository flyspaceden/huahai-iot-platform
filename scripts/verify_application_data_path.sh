#!/usr/bin/env bash
set -Eeuo pipefail

umask 077

PROJECT_ROOT="${PROJECT_ROOT:-/opt/huahai-iot-platform}"
ENV_FILE="$PROJECT_ROOT/deploy/.env"
CLI="$PROJECT_ROOT/.venv/bin/huahai-iot"
PYTHON="$PROJECT_ROOT/.venv/bin/python"
AUDIT_DIR="${AUDIT_DIR:-/data/audit/application-data-path-20260901}"
CONFIRMATION="${CONFIRM_TEST_DATA_PATH:-}"

die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

[[ "$CONFIRMATION" == "INGEST_TEST_DATA" ]] || die "set CONFIRM_TEST_DATA_PATH=INGEST_TEST_DATA"
[[ "${EUID:-$(id -u)}" -eq 0 ]] || die "run as root"
[[ -x "$CLI" && -x "$PYTHON" ]] || die "application runtime is missing"
[[ -f "$ENV_FILE" ]] || die "application environment file is missing"
[[ ! -e "$AUDIT_DIR" ]] || die "acceptance audit directory already exists"
[[ "$(systemctl is-active huahai-iot.service)" == "active" ]] || die "application service is not active"

ready_json="$(curl --fail --silent --show-error http://127.0.0.1:8080/readyz)"
printf '%s' "$ready_json" | "$PYTHON" -c '
import json, sys
data = json.load(sys.stdin)
assert data["status"] == "ready"
assert data["storage_backend"] == "database"
assert data["dependencies"] == {"postgres": True, "tdengine": True}
assert data["worker"]["running"] is True
assert data["worker"]["last_error_type"] is None
' || die "ready response is invalid"
unset ready_json

install -d -o root -g root -m 0700 "$AUDIT_DIR"
started_at="$(date +%s)"
receipts="$($CLI seed-demo --base-url http://127.0.0.1:8080 \
  --token-file /opt/huahai-iot/app-secrets/test_ingest_token)"
printf '%s\n' "$receipts" > "$AUDIT_DIR/receipts.json"
chmod 0600 "$AUDIT_DIR/receipts.json"
printf '%s' "$receipts" | "$PYTHON" -c '
import json, sys, uuid
rows = json.load(sys.stdin)
assert len(rows) == 10
assert all(row["status"] == "QUEUED" for row in rows)
assert len({uuid.UUID(row["message_id"]) for row in rows}) == 10
' || die "ingest receipts are invalid"
unset receipts

latest_json=""
for _attempt in $(seq 1 60); do
  latest_json="$(curl --fail --silent --show-error \
    'http://127.0.0.1:8080/api/iot/v1/stations/aquaculture_station_01/latest?codes=41206')"
  if printf '%s' "$latest_json" | "$PYTHON" -c '
import json, sys
rows = json.load(sys.stdin)
assert len(rows) == 1
row = rows[0]
assert row["code"] == 41206
assert row["value"] == 6.8
assert row["source_type"] == "TEST_GENERATOR"
assert row["quality"] == "GOOD"
' 2>/dev/null; then
    break
  fi
  sleep 1
done
[[ -n "$latest_json" ]] || die "latest telemetry response is empty"
printf '%s' "$latest_json" | "$PYTHON" -c '
import json, sys
rows = json.load(sys.stdin)
assert len(rows) == 1 and rows[0]["value"] == 6.8
' || die "worker did not publish latest telemetry"
printf '%s\n' "$latest_json" > "$AUDIT_DIR/latest-41206.json"
chmod 0600 "$AUDIT_DIR/latest-41206.json"
unset latest_json

compose() {
  docker compose --env-file "$ENV_FILE" -f "$PROJECT_ROOT/deploy/docker-compose.yml" "$@"
}

inbox_result="$(compose exec -T postgres sh -ceu "
  password=\"\$(cat /run/secrets/postgres_superuser_password)\"
  PGPASSWORD=\"\$password\" psql -h 127.0.0.1 -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" \\
    --set=ON_ERROR_STOP=1 --tuples-only --no-align --command \\
    \"SELECT count(*), bool_and(status = 'PROCESSED') FROM (SELECT status FROM iot.ingest_messages WHERE source_type = 'TEST_GENERATOR' AND received_at >= to_timestamp($started_at) ORDER BY received_at DESC LIMIT 10) AS accepted;\"
  unset password
")"
[[ "$inbox_result" == "10|t" ]] || die "PostgreSQL inbox did not process all ten messages"
unset inbox_result

netrc_file="$(mktemp /tmp/huahai-data-path.XXXXXX.netrc)"
cleanup_netrc() {
  [[ ! -e "$netrc_file" ]] || unlink "$netrc_file"
}
trap cleanup_netrc EXIT INT TERM
td_password="$(tr -d '\r\n' < /opt/huahai-iot/secrets/tdengine_root_password)"
printf 'machine 127.0.0.1 login root password %s\n' "$td_password" > "$netrc_file"
unset td_password
chmod 0600 "$netrc_file"
td_count_json="$(curl --fail --silent --show-error --netrc-file "$netrc_file" \
  --data 'SELECT COUNT(*) FROM telemetry_numeric' \
  http://127.0.0.1:6041/rest/sql/huahai_telemetry)"
printf '%s' "$td_count_json" | "$PYTHON" -c '
import json, sys
data = json.load(sys.stdin)
assert data["code"] == 0
assert data["data"][0][0] >= 10
' || die "TDengine telemetry row count is too small"
unset td_count_json

for port in 5432 6030 6041 8080 10010; do
  ss -lnt | grep -Eq "127\\.0\\.0\\.1:$port[[:space:]]" || die "loopback listener missing: $port"
done
if ss -lnt | grep -Eq '(^|[[:space:]])(0\.0\.0\.0|\[::\]):(5432|6030|6041|8080|10010)[[:space:]]'; then
  die "service or database listener is wildcard-bound"
fi

(cd "$AUDIT_DIR" && sha256sum receipts.json latest-41206.json > SHA256SUMS)
chmod 0600 "$AUDIT_DIR/SHA256SUMS"
printf 'HUAI_APPLICATION_DATA_PATH_VERIFIED\n'
