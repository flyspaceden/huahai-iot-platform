#!/bin/bash
set -Eeuo pipefail
umask 077

if [ "${CONFIRM_DEMO_GENERATOR_UPDATE:-}" != "ENABLE_PROTOCOL_TEST_GENERATOR" ]; then
  echo "set CONFIRM_DEMO_GENERATOR_UPDATE=ENABLE_PROTOCOL_TEST_GENERATOR" >&2
  exit 64
fi
if [ "$(id -u)" -ne 0 ]; then
  echo "run as root" >&2
  exit 77
fi

root=/opt/huahai-iot-platform
env_file="$root/deploy/.env"
archive=${1:-/tmp/huahai-demo-generator-update-20260901.tar.gz}
expected_sha=${HUAI_UPDATE_SHA256:?set HUAI_UPDATE_SHA256}
python="$root/.venv/bin/python"
started_at=$(date +%s)
audit_dir="/data/audit/demo-generator-update-$(date -u +%Y%m%dT%H%M%SZ)"
work_dir=$(mktemp -d /tmp/huahai-demo-generator-update.XXXXXX)
rollback_required=0

files=(
  src/huahai_iot/config.py
  src/huahai_iot/service.py
  src/huahai_iot/demo_generator.py
  src/huahai_iot/api.py
  src/huahai_iot/cli.py
  deploy/.env.example
  deploy/nginx-api-locations.conf.example
  dashboard/huahai-dashboard-client.js
  scripts/deploy_demo_generator_update.sh
)
existing_files=()
new_files=()
for file in "${files[@]}"; do
  if [ -e "$root/$file" ]; then
    existing_files+=("$file")
  else
    new_files+=("$file")
  fi
done

cleanup() {
  local status=$?
  if [ "$status" -ne 0 ] && [ "$rollback_required" -eq 1 ]; then
    tar -xzf "$audit_dir/before-source.tar.gz" -C "$root" || true
    for file in "${new_files[@]}"; do
      unlink "$root/$file" 2>/dev/null || true
    done
    install -o root -g root -m 0600 "$audit_dir/before.env" "$env_file" || true
    systemctl restart huahai-iot.service || true
  fi
  find "$work_dir" -depth -delete 2>/dev/null || true
  exit "$status"
}
trap cleanup EXIT

test -d "$root"
test -s "$env_file"
test -x "$python"
test -s "$archive"
test "$(sha256sum "$archive" | awk '{print $1}')" = "$expected_sha"
test "$(systemctl is-active huahai-iot.service)" = active
curl --fail --silent --show-error http://127.0.0.1:8080/readyz >/dev/null

mkdir -p "$audit_dir"
chmod 0700 "$audit_dir"
test "${#existing_files[@]}" -gt 0
tar -C "$root" -czf "$audit_dir/before-source.tar.gz" "${existing_files[@]}"
printf '%s\n' "${existing_files[@]}" > "$audit_dir/EXISTING_FILES"
printf '%s\n' "${new_files[@]}" > "$audit_dir/NEW_FILES"
install -o root -g root -m 0600 "$env_file" "$audit_dir/before.env"
sha256sum "$audit_dir/before-source.tar.gz" "$audit_dir/before.env" \
  "$audit_dir/EXISTING_FILES" "$audit_dir/NEW_FILES" > "$audit_dir/BEFORE_SHA256SUMS"
rollback_required=1

tar -xzf "$archive" -C "$work_dir"
for file in "${files[@]}"; do
  test -s "$work_dir/$file"
done
"$python" -m compileall -q "$work_dir/src"

for file in "${files[@]}"; do
  mode=0644
  [ "$file" = scripts/deploy_demo_generator_update.sh ] && mode=0755
  install -o root -g root -m "$mode" "$work_dir/$file" "$root/$file"
done

upsert_env() {
  local key=$1 value=$2 target=$3 temporary
  temporary=$(mktemp "$target.XXXXXX")
  awk -v key="$key" -v value="$value" '
    BEGIN { found = 0 }
    index($0, key "=") == 1 { print key "=" value; found = 1; next }
    { print }
    END { if (!found) print key "=" value }
  ' "$target" > "$temporary"
  install -o root -g root -m 0600 "$temporary" "$target"
  unlink "$temporary"
}

upsert_env HUAI_DEMO_GENERATOR_ENABLED true "$env_file"
upsert_env HUAI_DEMO_GENERATOR_PROFILE aquaculture "$env_file"
upsert_env HUAI_DEMO_GENERATOR_TICK_SECONDS 5 "$env_file"

set -a
# shellcheck disable=SC1090
source "$env_file"
set +a
config_json=$("$python" -m huahai_iot.cli show-config)
printf '%s' "$config_json" | "$python" -c '
import json, sys
data = json.load(sys.stdin)
assert data["environment"] == "demo"
assert data["storage_backend"] == "database"
assert data["allow_test_source"] is True
assert data["demo_generator_enabled"] is True
assert data["demo_generator_profile"] == "aquaculture"
'
unset config_json

systemctl restart huahai-iot.service

ready_json=
for _ in $(seq 1 30); do
  if ready_json=$(curl --fail --silent http://127.0.0.1:8080/readyz 2>/dev/null); then
    if printf '%s' "$ready_json" | "$python" -c '
import json, sys
data = json.load(sys.stdin)
generator = data["test_generator"]
worker = data["worker"]
assert generator["enabled"] is True
assert generator["running"] is True
assert generator["last_error_type"] is None
assert generator["accepted_total"] >= 20
assert worker["running"] is True
assert worker["last_error_type"] is None
'; then
      break
    fi
  fi
  ready_json=
  sleep 1
done
test -n "$ready_json"
unset ready_json

compose() {
  docker compose --env-file "$env_file" -f "$root/deploy/docker-compose.yml" "$@"
}

inbox_state=
for _ in $(seq 1 30); do
  inbox_state=$(compose exec -T -e STARTED_AT="$started_at" postgres sh -ceu '
    password="$(cat /run/secrets/postgres_superuser_password)"
    PGPASSWORD="$password" psql -h 127.0.0.1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
      --tuples-only --no-align --field-separator="|" \
      --command "SELECT count(*), count(*) FILTER (WHERE status = '\''PROCESSED'\''), count(*) FILTER (WHERE status IN ('\''RETRY'\'', '\''DEAD'\'')) FROM iot.ingest_messages WHERE source_type = '\''TEST_GENERATOR'\'' AND received_at >= to_timestamp($STARTED_AT);"
    unset password
  ')
  total=${inbox_state%%|*}
  remainder=${inbox_state#*|}
  processed=${remainder%%|*}
  failed=${inbox_state##*|}
  if [ "$total" -ge 20 ] && [ "$processed" -eq "$total" ] && [ "$failed" -eq 0 ]; then
    break
  fi
  sleep 1
done
test "$total" -ge 20
test "$processed" -eq "$total"
test "$failed" -eq 0

latest_json=$(curl --fail --silent --show-error \
  'http://127.0.0.1:8080/api/iot/v1/stations/aquaculture_station_01/latest?codes=41206,41201,41202')
printf '%s' "$latest_json" | "$python" -c '
import json, sys
rows = json.load(sys.stdin)
assert {row["code"] for row in rows} == {41201, 41202, 41206}
assert {row["source_type"] for row in rows} == {"TEST_GENERATOR"}
assert {row["time_source"] for row in rows} == {"SERVER_RECEIVE"}
assert all(row["freshness"] == "FRESH" for row in rows)
'
unset latest_json

test "$(systemctl is-active huahai-iot.service)" = active
test "$(docker inspect huahai-iot-postgres-1 --format '{{.State.Health.Status}}')" = healthy
test "$(docker inspect huahai-iot-tdengine-1 --format '{{.State.Health.Status}}')" = healthy
sha256sum "$archive" > "$audit_dir/UPDATE_SHA256SUM"
printf '%s\n' "$started_at" > "$audit_dir/STARTED_AT"
printf '%s\n' "$inbox_state" > "$audit_dir/INBOX_STATE"
chmod 0600 "$audit_dir"/*

rollback_required=0
echo HUAI_PROTOCOL_CADENCE_TEST_GENERATOR_DEPLOYED
