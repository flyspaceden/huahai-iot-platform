from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from huahai_iot.config_reports import REPORT_SCHEMA, serialize_report
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.sensor_report_repository import (
    SERVICE_ROLE,
    ReportedStatus,
    ReportRecordResult,
    SensorReportRepository,
)

ROOT = Path(__file__).resolve().parents[2]
SQL = ROOT / "sql/postgresql/sensor_config/008_runtime_reports.sql"
NODE = "ed1-yangjiang-01"


def report():
    return {
        "schema": REPORT_SCHEMA,
        "node": NODE,
        "epoch": 3,
        "nonce": "nonce-3",
        "boot_id": "boot-3",
        "report_seq": 7,
        "config_revision": 12,
        "app_version": "2.1.0",
        "queue_pending": 4,
        "clock_valid": True,
        "channels": [
            {"channel_id": "soil-temperature", "status": "OK", "last_read_at_ms": 1800000000000},
            {"channel_id": "soil-moisture", "status": "TIMEOUT", "error_code": "SENSOR_RESPONSE_TIMEOUT"},
        ],
    }


class Cursor:
    def __init__(self, rows):
        self.rows = list(rows)
        self.calls = []

    def execute(self, statement, params=()):
        self.calls.append((statement, params))
        return self

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None


class Connection:
    def __init__(self, cursor):
        self.cursor = cursor

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, statement, params=()):
        return self.cursor.execute(statement, params)


class Factory:
    def __init__(self, rows):
        self.cursor = Cursor(rows)

    def __call__(self):
        return Connection(self.cursor)


def test_report_repository_calls_only_fixed_service_rpc_and_keeps_exact_wire_hash():
    raw = serialize_report(report())
    factory = Factory([
        ({
            "accepted": True,
            "duplicate": False,
            "reason_code": "REPORT_ACCEPTED",
            "gateway_id": "00000000-0000-0000-0000-000000000001",
            "node": NODE,
            "report_seq": 7,
            "channel_count": 2,
        },),
    ])
    repository = SensorReportRepository(factory)

    result = repository.handle_reported(
        "huahai/control/v1/devices/ed1-yangjiang-01/reported", raw
    )
    assert isinstance(result, ReportRecordResult)
    assert result.accepted is True and result.duplicate is False
    statement, params = factory.cursor.calls[0]
    assert statement == "SELECT service_rpc.sensor_report_record(%s,%s,%s)"
    assert params == (NODE, raw.decode("ascii"), hashlib.sha256(raw).hexdigest())
    assert "UPDATE iot." not in statement and "INSERT INTO" not in statement


def test_mapping_report_is_canonicalized_but_topic_node_is_still_checked():
    factory = Factory([({"accepted": True, "duplicate": True, "reason_code": "REPORT_DUPLICATE"},)])
    repository = SensorReportRepository(factory)
    result = repository.handle_reported(
        "huahai/control/v1/devices/ed1-yangjiang-01/reported", report()
    )
    assert result["duplicate"] is True
    raw = factory.cursor.calls[0][1][1]
    assert json.loads(raw)["schema"] == REPORT_SCHEMA
    with pytest.raises(MetadataRepositoryError) as error:
        repository.handle_reported(
            "huahai/control/v1/devices/other/reported", report()
        )
    assert error.value.status_code == 422
    assert error.value.reason_code == "REPORT_NODE_MISMATCH"


def test_get_reported_uses_scoped_read_only_admin_rpc_and_parses_status():
    factory = Factory([({
        "gateway_id": "00000000-0000-0000-0000-000000000001",
        "node_id": NODE,
        "epoch": 3,
        "nonce": "nonce-3",
        "boot_id": "boot-3",
        "report_seq": 7,
        "config_revision": 12,
        "app_version": "2.1.0",
        "queue_pending": 4,
        "clock_valid": True,
        "reported_at": "2026-09-17T12:00:00+00:00",
        "channels": [{"channel_id": "soil-temperature", "status": "OK"}],
    },)])
    repository = SensorReportRepository(factory)
    status = repository.get_reported("00000000-0000-0000-0000-000000000001")
    assert isinstance(status, ReportedStatus)
    assert status.config_revision == 12
    assert status.channels[0]["status"] == "OK"
    statement, params = factory.cursor.calls[0]
    assert statement == "SELECT admin_rpc.sensor_report_get(%s::uuid)"
    assert params == ("00000000-0000-0000-0000-000000000001",)
    assert "UPDATE" not in statement and "INSERT" not in statement


def test_repository_maps_database_failures_without_raw_error_text():
    class Broken:
        def __call__(self):
            raise RuntimeError("password=do-not-leak")

    repository = SensorReportRepository(Broken())
    with pytest.raises(MetadataRepositoryError) as error:
        repository.handle_reported(
            "huahai/control/v1/devices/ed1-yangjiang-01/reported", serialize_report(report())
        )
    assert error.value.status_code == 503
    assert error.value.reason_code == "SENSOR_REPORT_UNAVAILABLE"
    assert "password" not in str(error.value)


def test_report_sql_has_session_guard_monotonic_idempotency_and_archived_channel_check():
    sql = SQL.read_text()
    assert "service_rpc.sensor_control_require_identity(p_node)" in sql
    assert "current_boot_nonce IS DISTINCT FROM report_nonce" in sql
    assert "boot_id IS DISTINCT FROM report_boot_id" in sql
    assert "REPORT_SEQUENCE_REPLAY" in sql
    assert "REPORT_ID_CONFLICT" in sql
    assert "sensor_configuration_versions" in sql
    assert "REPORT_CHANNEL_NOT_CONFIGURED" in sql
    assert "jsonb_array_elements(version_row.canonical_payload::JSONB->'devices')" in sql
    service_body = sql.split(
        "CREATE OR REPLACE FUNCTION service_rpc.sensor_report_record", 1
    )[1].split("CREATE OR REPLACE FUNCTION admin_rpc.sensor_report_get", 1)[0]
    assert "sensor_configuration_state" not in service_body
    assert "GRANT EXECUTE ON FUNCTION service_rpc.sensor_report_record(TEXT,TEXT,TEXT)" in sql
    assert "GRANT EXECUTE ON FUNCTION admin_rpc.sensor_report_get(UUID)" in sql
    assert "FORCE ROW LEVEL SECURITY" in sql
    assert SERVICE_ROLE == "huahai_config_dispatch"


def test_report_sql_never_grants_runtime_direct_report_table_writes():
    sql = SQL.read_text()
    assert "GRANT SELECT, INSERT ON iot.sensor_runtime_report_events TO huahai_config_dispatch_owner" in sql
    assert (
        "GRANT SELECT, INSERT, UPDATE ON iot.sensor_runtime_report_latest "
        "TO huahai_config_dispatch_owner"
    ) in sql
    assert "TO huahai_config_dispatch;" in sql
    grant_prefix = sql.split(
        "GRANT EXECUTE ON FUNCTION service_rpc.sensor_report_record", 1
    )[0]
    assert "TO huahai_config_dispatch\n" not in grant_prefix


@pytest.mark.parametrize("bad", [None, "", "gateway with spaces", "gateway/other"])
def test_get_reported_rejects_unsafe_gateway_identifier(bad):
    repository = SensorReportRepository(lambda: pytest.fail("RPC must not run"))
    with pytest.raises(MetadataRepositoryError) as error:
        repository.get_reported(bad)
    assert error.value.status_code == 422
