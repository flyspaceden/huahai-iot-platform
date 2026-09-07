#!/bin/bash
set -Eeuo pipefail
umask 077

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname -- "$SCRIPT_DIR")"
COMPOSE_FILE="$PROJECT_ROOT/deploy/docker-compose.yml"
PYTHON_BIN="${PYTHON_BIN:-$PROJECT_ROOT/.venv/bin/python}"
POSTGRES_HOST_PORT="${SMOKE_POSTGRES_PORT:-15432}"
TDENGINE_NATIVE_HOST_PORT="${SMOKE_TD_NATIVE_PORT:-16030}"
TDENGINE_REST_HOST_PORT="${SMOKE_TD_REST_PORT:-16041}"
COMPOSE_PROJECT_NAME="huahai-iot-smoke-$$"
SMOKE_DIR="$(mktemp -d /tmp/huahai-iot-smoke.XXXXXX)"

case "$SMOKE_DIR" in
  /tmp/huahai-iot-smoke.*) ;;
  *) printf 'unsafe temporary path\n' >&2; exit 90 ;;
esac

cleanup() {
  COMPOSE_PROJECT_NAME="$COMPOSE_PROJECT_NAME" \
  POSTGRES_PASSWORD_FILE="$SMOKE_DIR/pg-super" \
  POSTGRES_RUNTIME_PASSWORD_FILE="$SMOKE_DIR/pg-runtime" \
  POSTGRES_CONTAINER_PASSWORD_FILE="$SMOKE_DIR/pg-super-container" \
  POSTGRES_RUNTIME_CONTAINER_PASSWORD_FILE="$SMOKE_DIR/pg-runtime-container" \
  TDENGINE_ROOT_PASSWORD_FILE="$SMOKE_DIR/td-root" \
  POSTGRES_DATA_DIR="$SMOKE_DIR/postgresql" \
  TDENGINE_DATA_DIR="$SMOKE_DIR/td-data" \
  TDENGINE_LOG_DIR="$SMOKE_DIR/td-log" \
  TDENGINE_BACKUP_DIR="$SMOKE_DIR/td-backup" \
  POSTGRES_HOST_PORT="$POSTGRES_HOST_PORT" \
  TDENGINE_NATIVE_HOST_PORT="$TDENGINE_NATIVE_HOST_PORT" \
  TDENGINE_REST_HOST_PORT="$TDENGINE_REST_HOST_PORT" \
    docker compose -f "$COMPOSE_FILE" down >/dev/null 2>&1 || true
  find "$SMOKE_DIR" -depth -delete
}
trap cleanup EXIT INT TERM

for command_name in docker; do
  command -v "$command_name" >/dev/null 2>&1 || {
    printf 'required command not found: %s\n' "$command_name" >&2
    exit 1
  }
done
[[ -x "$PYTHON_BIN" ]] || { printf 'Python venv not found: %s\n' "$PYTHON_BIN" >&2; exit 1; }

printf 'PgSuper1!0123456789abcdef0123456789abcdef' > "$SMOKE_DIR/pg-super"
printf 'Rt1!0123456789abcdef0123456789abcdef01234567' > "$SMOKE_DIR/pg-runtime"
printf 'Aa1!0123456789abcdef0123456789abcdef01234567' > "$SMOKE_DIR/td-root"
printf 'Test1!0123456789abcdef0123456789abcdef012345' > "$SMOKE_DIR/test-ingest"
cp "$SMOKE_DIR/pg-super" "$SMOKE_DIR/pg-super-container"
cp "$SMOKE_DIR/pg-runtime" "$SMOKE_DIR/pg-runtime-container"
chmod 0600 "$SMOKE_DIR/pg-super" "$SMOKE_DIR/pg-runtime" "$SMOKE_DIR/td-root" "$SMOKE_DIR/test-ingest"
chmod 0444 "$SMOKE_DIR/pg-super-container" "$SMOKE_DIR/pg-runtime-container"
mkdir "$SMOKE_DIR/postgresql" "$SMOKE_DIR/td-data" "$SMOKE_DIR/td-log" "$SMOKE_DIR/td-backup"
chmod 0777 "$SMOKE_DIR/postgresql" "$SMOKE_DIR/td-data" "$SMOKE_DIR/td-log" "$SMOKE_DIR/td-backup"

COMPOSE_PROJECT_NAME="$COMPOSE_PROJECT_NAME" \
POSTGRES_PASSWORD_FILE="$SMOKE_DIR/pg-super" \
POSTGRES_RUNTIME_PASSWORD_FILE="$SMOKE_DIR/pg-runtime" \
POSTGRES_CONTAINER_PASSWORD_FILE="$SMOKE_DIR/pg-super-container" \
POSTGRES_RUNTIME_CONTAINER_PASSWORD_FILE="$SMOKE_DIR/pg-runtime-container" \
TDENGINE_ROOT_PASSWORD_FILE="$SMOKE_DIR/td-root" \
POSTGRES_DATA_DIR="$SMOKE_DIR/postgresql" \
TDENGINE_DATA_DIR="$SMOKE_DIR/td-data" \
TDENGINE_LOG_DIR="$SMOKE_DIR/td-log" \
TDENGINE_BACKUP_DIR="$SMOKE_DIR/td-backup" \
POSTGRES_HOST_PORT="$POSTGRES_HOST_PORT" \
TDENGINE_NATIVE_HOST_PORT="$TDENGINE_NATIVE_HOST_PORT" \
TDENGINE_REST_HOST_PORT="$TDENGINE_REST_HOST_PORT" \
  docker compose -f "$COMPOSE_FILE" up -d

for _attempt in $(seq 1 120); do
  pg_state="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "${COMPOSE_PROJECT_NAME}-postgres-1" 2>/dev/null || true)"
  td_state="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "${COMPOSE_PROJECT_NAME}-tdengine-1" 2>/dev/null || true)"
  [[ "$pg_state" == healthy && "$td_state" == healthy ]] && break
  if [[ "$pg_state" == unhealthy || "$td_state" == unhealthy ]]; then
    printf 'smoke database unhealthy: postgres=%s tdengine=%s\n' "$pg_state" "$td_state" >&2
    docker ps -a --filter "label=com.docker.compose.project=$COMPOSE_PROJECT_NAME" >&2 || true
    docker logs --tail 120 "${COMPOSE_PROJECT_NAME}-postgres-1" >&2 || true
    docker logs --tail 120 "${COMPOSE_PROJECT_NAME}-tdengine-1" >&2 || true
    exit 2
  fi
  sleep 1
done
[[ "$pg_state" == healthy && "$td_state" == healthy ]]

HUAI_ENV=demo \
HUAI_STORAGE_BACKEND=database \
HUAI_POSTGRES_DSN="host=127.0.0.1 port=$POSTGRES_HOST_PORT dbname=huahai_iot user=huahai_runtime" \
HUAI_POSTGRES_PASSWORD_FILE="$SMOKE_DIR/pg-runtime" \
HUAI_TDENGINE_URL="http://127.0.0.1:$TDENGINE_REST_HOST_PORT" \
HUAI_TDENGINE_DATABASE=huahai_telemetry \
HUAI_TDENGINE_USERNAME=root \
HUAI_TDENGINE_PASSWORD_FILE="$SMOKE_DIR/td-root" \
HUAI_ALLOW_TEST_SOURCE=true \
HUAI_TEST_INGEST_TOKEN_FILE="$SMOKE_DIR/test-ingest" \
PG_SUPER_FILE="$SMOKE_DIR/pg-super" \
SMOKE_POSTGRES_PORT="$POSTGRES_HOST_PORT" \
"$PYTHON_BIN" - <<'PY'
import asyncio
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event

import psycopg
from fastapi.testclient import TestClient

from huahai_iot.api import app
from huahai_iot.config import Settings
from huahai_iot.protocol import (
    ProtocolValidationError,
    Quality,
    SourceType,
    TimeSource,
    parse_jsonl_line,
)
from huahai_iot.runtime import build_database_runtime, postgres_connection_factory
from huahai_iot.service import ConflictError, PlatformService

settings = Settings.from_env()
runtime = build_database_runtime(settings)
assert runtime.repository.readiness().ready
service = PlatformService(settings, runtime.repository, rejection_sink=runtime.rejection_sink)
now = int(time.time())
payloads = (
    {"code": 41206, "type": "json", "data": {"node_id": "aquaculture_station_01", "timestamp": now, "value": 6.8}},
    {"code": 40105, "type": "json", "data": {"node_id": "aquaculture_station_01", "timestamp": now, "value": True}},
)

async def enqueue():
    receipts = []
    for payload in payloads:
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        receipts.append(await service.ingest_line(line, source_type=SourceType.TEST_GENERATOR))
    backfill_line = json.dumps(
        {
            "code": 41208,
            "type": "json",
            "data": {
                "node_id": "aquaculture_station_01",
                "timestamp": now - 60,
                "value": 0.05,
            },
        },
        separators=(",", ":"),
    ) + "\n"
    backfill = parse_jsonl_line(
        backfill_line,
        source_type=SourceType.MANUAL,
        quality=Quality.SUSPECT,
        time_source=TimeSource.BACKFILL,
        received_at=now,
    )
    receipts.append(await service.ingest_message(backfill))
    event_backfill_line = json.dumps(
        {
            "code": 42413,
            "type": "json",
            "data": {
                "node_id": "aquaculture_station_01",
                "timestamp": now - 60,
                "value": "adult",
            },
        },
        separators=(",", ":"),
    ) + "\n"
    event_backfill = parse_jsonl_line(
        event_backfill_line,
        source_type=SourceType.MANUAL,
        quality=Quality.SUSPECT,
        time_source=TimeSource.BACKFILL,
        received_at=now,
    )
    receipts.append(await service.ingest_message(event_backfill))
    try:
        await service.ingest_line("not-json\n", source_type=SourceType.TEST_GENERATOR)
    except ProtocolValidationError:
        pass
    return receipts

receipts = asyncio.run(enqueue())
assert [receipt.status for receipt in receipts] == [
    "QUEUED", "QUEUED", "QUEUED", "QUEUED"
]
result = runtime.worker.process_once()
assert (result.claimed, result.processed, result.retried, result.dead) == (4, 4, 0, 0)
latest = runtime.repository.latest("aquaculture_station_01", [41206])
assert len(latest) == 1 and latest[0].value == 6.8
assert latest[0].source_type == "TEST_GENERATOR"
assert latest[0].time_source == "DEVICE_RTC"
backfill_latest = runtime.repository.latest("aquaculture_station_01", [41208])
assert backfill_latest[0].source_type == "MANUAL"
assert backfill_latest[0].quality == "SUSPECT"
assert backfill_latest[0].time_source == "BACKFILL"
conflicting_line = json.dumps(
    {
        "code": 41206,
        "type": "json",
        "data": {
            "node_id": "aquaculture_station_01",
            "timestamp": now,
            "value": 8.9,
        },
    },
    separators=(",", ":"),
) + "\n"
try:
    asyncio.run(
        service.ingest_line(
            conflicting_line,
            source_type=SourceType.TEST_GENERATOR,
        )
    )
except ConflictError:
    pass
else:
    raise AssertionError("same-second conflicting telemetry must be rejected")
assert runtime.repository.station_summaries()[0].last_seen_at is not None

runtime_connection = postgres_connection_factory(
    settings.postgres_dsn or "", settings.postgres_password_file
)()
try:
    with runtime_connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM iot.observation_events WHERE metric_code = 40105")
        event_count = cursor.fetchone()[0]
        cursor.execute(
            "SELECT count(*) FROM iot.observation_events "
            "WHERE metric_code = 42413 AND quality = 'SUSPECT' "
            "AND time_source = 'BACKFILL' "
            "AND batch_id = '00000000-0000-0000-0000-000000001000'"
        )
        backfill_event_count = cursor.fetchone()[0]
    runtime_connection.commit()
finally:
    runtime_connection.close()

owner_dsn = (
    f"host=127.0.0.1 port={os.environ['SMOKE_POSTGRES_PORT']} "
    "dbname=huahai_iot user=huahai_owner"
)
owner_factory = postgres_connection_factory(
    owner_dsn,
    os.environ["PG_SUPER_FILE"],
)
owner_connection = owner_factory()
try:
    with owner_connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM iot.ingest_rejections")
        rejection_count = cursor.fetchone()[0]
        cursor.execute(
            "SELECT count(*) FROM iot.ingest_rejections "
            "WHERE reason_code = 'observation_timestamp_conflict'"
        )
        conflict_rejection_count = cursor.fetchone()[0]
        cursor.execute(
            "SELECT count(*) FROM iot.sensors WHERE metric_code BETWEEN 42200 AND 42399"
        )
        assert cursor.fetchone()[0] == 0
    owner_connection.commit()

    # Cross-industry sensor registration must fail at the metadata boundary.
    try:
        with owner_connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO iot.sensors (
                    gateway_id, sensor_code, metric_code, calibration_version,
                    calibration_due_at, status
                ) VALUES (
                    '00000000-0000-0000-0000-000000000100',
                    'invalid-aquaculture-egg-count', 42305, 'smoke',
                    now() + interval '1 day', 'ACTIVE'
                )
                """
            )
        owner_connection.commit()
    except psycopg.Error:
        owner_connection.rollback()
    else:
        raise AssertionError("aquaculture gateway must reject poultry metric sensor")

    try:
        with owner_connection.cursor() as cursor:
            cursor.execute("SET ROLE huahai_ai")
            cursor.execute(
                """
                INSERT INTO iot.decision_advice (
                    advice_id, station_id, advice_type, severity, title, content,
                    snapshot_hash, review_status, valid_from, valid_until,
                    generated_at
                ) VALUES (
                    'adv-insert-bypass',
                    '00000000-0000-0000-0000-000000000010',
                    'WATER_QUALITY', 'WARNING', 'bypass', 'bypass', %s,
                    'APPROVED', now(), now() + interval '10 minutes', now()
                )
                """,
                ("b" * 64,),
            )
        owner_connection.commit()
    except psycopg.Error:
        owner_connection.rollback()
    else:
        raise AssertionError("huahai_ai must not insert pre-approved advice")

    try:
        with owner_connection.cursor() as cursor:
            cursor.execute("SET ROLE huahai_control")
            cursor.execute(
                """
                INSERT INTO iot.feeding_plans (
                    plan_id, batch_id, target_kg, planned_windows, factors,
                    status, approved_by, approved_at
                ) VALUES (
                    'feed-plan-insert-bypass',
                    '00000000-0000-0000-0000-000000001000',
                    1.0, '[]'::jsonb, '{}'::jsonb, 'SUCCEEDED',
                    'forged', now()
                )
                """
            )
        owner_connection.commit()
    except psycopg.Error:
        owner_connection.rollback()
    else:
        raise AssertionError("huahai_control must not insert a completed plan")

    with owner_connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO iot.decision_advice (
                advice_id, station_id, advice_type, severity, title, content,
                snapshot_hash, valid_from, valid_until, generated_at
            ) VALUES (
                'adv-smoke', '00000000-0000-0000-0000-000000000010',
                'WATER_QUALITY', 'WARNING', 'smoke', 'smoke', %s,
                now(), now() + interval '10 minutes', now()
            )
            """,
            ("a" * 64,),
        )
    owner_connection.commit()

    # A future-dated review is not a current approval fact.
    with owner_connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO iot.decision_advice (
                advice_id, station_id, advice_type, severity, title, content,
                snapshot_hash, valid_from, valid_until, generated_at
            ) VALUES (
                'adv-future-review', '00000000-0000-0000-0000-000000000010',
                'WATER_QUALITY', 'WARNING', 'future', 'future', %s,
                now(), now() + interval '1 hour', now()
            )
            """,
            ("c" * 64,),
        )
        cursor.execute(
            """
            INSERT INTO iot.advice_reviews (
                advice_id, reviewer, decision, reviewed_at
            ) VALUES (
                'adv-future-review', 'expert-future', 'APPROVED',
                now() + interval '30 minutes'
            )
            """
        )
    owner_connection.commit()
    try:
        with owner_connection.cursor() as cursor:
            cursor.execute(
                "UPDATE iot.decision_advice SET review_status='APPROVED' "
                "WHERE advice_id='adv-future-review'"
            )
        owner_connection.commit()
    except psycopg.Error:
        owner_connection.rollback()
    else:
        raise AssertionError("future-dated advice review must not approve now")
    try:
        with owner_connection.cursor() as cursor:
            cursor.execute(
                "UPDATE iot.decision_advice SET review_status='APPROVED' WHERE advice_id='adv-smoke'"
            )
        owner_connection.commit()
    except psycopg.Error:
        owner_connection.rollback()
    else:
        raise AssertionError("advice approval without review must fail")

    with owner_connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO iot.feeding_plans (
                plan_id, batch_id, target_kg, planned_windows, factors, status,
                expires_at
            ) VALUES (
                'feed-plan-smoke',
                '00000000-0000-0000-0000-000000001000',
                1.0, '[]'::jsonb, '{}'::jsonb, 'DRAFT',
                now() + interval '30 minutes'
            )
            """
        )
    owner_connection.commit()
    try:
        with owner_connection.cursor() as cursor:
            cursor.execute(
                "UPDATE iot.feeding_plans SET status='DISPATCHED' WHERE plan_id='feed-plan-smoke'"
            )
        owner_connection.commit()
    except psycopg.Error:
        owner_connection.rollback()
    else:
        raise AssertionError("feeding dispatch without command must fail")

    with owner_connection.cursor() as cursor:
        cursor.execute(
            "UPDATE iot.feeding_plans SET status='PENDING_REVIEW' "
            "WHERE plan_id='feed-plan-smoke'"
        )
        cursor.execute(
            "UPDATE iot.feeding_plans SET status='APPROVED', "
            "approved_by='expert-smoke', approved_at=now() "
            "WHERE plan_id='feed-plan-smoke'"
        )
        cursor.execute(
            """
            INSERT INTO iot.feeding_commands (
                command_id, plan_id, code, node_id, duration_sec, payload,
                idempotency_key, expires_at
            ) VALUES (
                'feed-cmd-smoke', 'feed-plan-smoke', 30212,
                'aquaculture_station_01', 10,
                %s::jsonb, 'feed-plan-smoke:30212', now() + interval '10 minutes'
            )
            """,
            (
                json.dumps(
                    {
                        "code": 30212,
                        "type": "json",
                        "data": {
                            "node_id": "aquaculture_station_01",
                            "duration_sec": 10,
                        },
                    },
                    separators=(",", ":"),
                ),
            ),
        )
    owner_connection.commit()
    try:
        with owner_connection.cursor() as cursor:
            cursor.execute(
                "UPDATE iot.feeding_commands SET duration_sec=11 "
                "WHERE command_id='feed-cmd-smoke'"
            )
        owner_connection.commit()
    except psycopg.Error:
        owner_connection.rollback()
    else:
        raise AssertionError("feeding command payload must remain immutable")

    # Execution cannot exist before dispatch.
    try:
        with owner_connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO iot.feeding_executions (command_id, result) "
                "VALUES ('feed-cmd-smoke', 'PENDING')"
            )
        owner_connection.commit()
    except psycopg.Error:
        owner_connection.rollback()
    else:
        raise AssertionError("feeding execution must require a dispatched command")

    # Exercise the only coherent success sequence, then prove the plan cannot
    # get ahead of the command state.
    with owner_connection.cursor() as cursor:
        cursor.execute(
            "UPDATE iot.feeding_commands SET status='DISPATCHED', dispatched_at=now() "
            "WHERE command_id='feed-cmd-smoke'"
        )
        cursor.execute(
            "UPDATE iot.feeding_plans SET status='DISPATCHED' "
            "WHERE plan_id='feed-plan-smoke'"
        )
        cursor.execute(
            "INSERT INTO iot.feeding_executions (command_id, result) "
            "VALUES ('feed-cmd-smoke', 'PENDING')"
        )
        cursor.execute(
            "UPDATE iot.feeding_executions SET started_at=now() "
            "WHERE command_id='feed-cmd-smoke'"
        )
        cursor.execute(
            "UPDATE iot.feeding_commands SET status='EXECUTING' "
            "WHERE command_id='feed-cmd-smoke'"
        )
        cursor.execute(
            "UPDATE iot.feeding_plans SET status='EXECUTING' "
            "WHERE plan_id='feed-plan-smoke'"
        )
        cursor.execute(
            """
            UPDATE iot.feeding_executions
            SET result='SUCCEEDED', ended_at=now(), actual_kg=1.0,
                receipt_source='DEVICE_AND_MANUAL',
                receipt='{"device":"ok","reviewer":"expert-smoke"}'::jsonb
            WHERE command_id='feed-cmd-smoke'
            """
        )
    owner_connection.commit()
    try:
        with owner_connection.cursor() as cursor:
            cursor.execute(
                "UPDATE iot.feeding_plans SET status='SUCCEEDED' "
                "WHERE plan_id='feed-plan-smoke'"
            )
        owner_connection.commit()
    except psycopg.Error:
        owner_connection.rollback()
    else:
        raise AssertionError("plan success must require command success")
    with owner_connection.cursor() as cursor:
        cursor.execute(
            "UPDATE iot.feeding_commands SET status='SUCCEEDED' "
            "WHERE command_id='feed-cmd-smoke'"
        )
        cursor.execute(
            "UPDATE iot.feeding_plans SET status='SUCCEEDED' "
            "WHERE plan_id='feed-plan-smoke'"
        )
    owner_connection.commit()

    # Deterministic concurrency test for the station+metric advisory lock.
    with owner_connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO iot.gateways (
                gateway_id, station_id, gateway_code, node_id, auth_status
            ) VALUES
              ('00000000-0000-0000-0000-000000000201',
               '00000000-0000-0000-0000-000000000011',
               'crop-concurrency-a', 'crop-concurrency-a', 'PENDING'),
              ('00000000-0000-0000-0000-000000000202',
               '00000000-0000-0000-0000-000000000011',
               'crop-concurrency-b', 'crop-concurrency-b', 'PENDING')
            """
        )
    owner_connection.commit()

    first_inserted = Event()
    release_first = Event()

    def insert_sensor(gateway_id: str, sensor_code: str, hold: bool) -> str:
        connection = owner_factory()
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO iot.sensors (
                        gateway_id, sensor_code, metric_code,
                        calibration_version, calibration_due_at, status
                    ) VALUES (%s, %s, 41101, 'smoke',
                              now() + interval '1 day', 'ACTIVE')
                    """,
                    (gateway_id, sensor_code),
                )
            if hold:
                first_inserted.set()
                assert release_first.wait(timeout=5)
            connection.commit()
            return "committed"
        except psycopg.Error:
            connection.rollback()
            return "rejected"
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(
            insert_sensor,
            '00000000-0000-0000-0000-000000000201',
            'crop-concurrent-a',
            True,
        )
        assert first_inserted.wait(timeout=5)
        second = pool.submit(
            insert_sensor,
            '00000000-0000-0000-0000-000000000202',
            'crop-concurrent-b',
            False,
        )
        time.sleep(0.2)
        release_first.set()
        assert sorted((first.result(timeout=5), second.result(timeout=5))) == [
            "committed",
            "rejected",
        ]
    with owner_connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT count(*)
            FROM iot.sensors AS sensor
            JOIN iot.gateways AS gateway ON gateway.gateway_id = sensor.gateway_id
            WHERE gateway.station_id = '00000000-0000-0000-0000-000000000011'
              AND sensor.metric_code = 41101
              AND sensor.status = 'ACTIVE'
            """
        )
        assert cursor.fetchone()[0] == 1
    owner_connection.commit()
finally:
    owner_connection.close()

assert event_count == 1 and backfill_event_count == 1
assert rejection_count == 2 and conflict_rejection_count == 1

api_payload = {
    "code": 41207,
    "type": "json",
    "data": {
        "node_id": "aquaculture_station_01",
        "timestamp": int(time.time()),
        "value": 0.2,
    },
}
with TestClient(app) as client:
    assert client.get("/readyz").status_code == 200
    queued = client.post(
        "/api/iot/v1/ingest/test",
        json=api_payload,
        headers={"X-Huai-Test-Token": "Test1!0123456789abcdef0123456789abcdef012345"},
    )
    assert queued.status_code == 200 and queued.json()["status"] == "QUEUED"
    api_latest = []
    for _attempt in range(50):
        api_latest = client.get(
            "/api/iot/v1/stations/aquaculture_station_01/latest?codes=41207"
        ).json()
        if api_latest:
            break
        time.sleep(0.1)
    assert api_latest[0]["value"] == 0.2
    series = client.get(
        "/api/iot/v1/stations/aquaculture_station_01/series",
        params={
            "codes": "41206,41207",
            "start_at": (datetime.now(UTC) - timedelta(minutes=5)).isoformat(),
            "end_at": (datetime.now(UTC) + timedelta(minutes=1)).isoformat(),
            "max_points_per_code": 10,
        },
    )
    assert series.status_code == 200 and len(series.json()) == 2
    stations = client.get("/api/iot/v1/stations").json()
    assert stations[0]["latitude"] == 30.5928
    assert stations[0]["city"] == "武汉市"
    assert stations[0]["active_batch_code"] == "batch-demo-01"

print(json.dumps({
    "queued": 4,
    "processed": result.processed + 1,
    "td_latest": len(latest) + len(backfill_latest) + len(api_latest),
    "pg_events": event_count + backfill_event_count,
    "rejections": rejection_count,
}, ensure_ascii=False))
PY
