"""Runtime health reports use current boot identity and actual admin RLS."""

# ruff: noqa: F401,F811 -- disposable fixtures
from pathlib import Path

import psycopg
import pytest
from test_channel_telemetry import channel_setup
from test_control_pipeline import control_setup, hello
from test_mqtt_admin_postgres import db
from test_sensor_config_journal import journal

from huahai_iot.config_dispatch import control_topic
from huahai_iot.config_reports import REPORT_SCHEMA, serialize_report
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.sensor_report_repository import SensorReportRepository
from huahai_iot_admin.sensor_workspace_api import SensorWorkspaceRepository


def test_report_roundtrip_uses_logged_in_admin_and_rejects_old_boot(control_setup, db):
    config, _, _, service, _, gateway, node, spec = control_setup
    root = Path(__file__).resolve().parents[2]
    with psycopg.connect(db[0]) as c:
        sql = (root / "sql/postgresql/sensor_config/008_runtime_reports.sql").read_text()
        c.execute("\n".join(line for line in sql.splitlines() if not line.startswith("\\")))

    def connect():
        c = psycopg.connect(db[0])
        c.execute("SET ROLE huahai_config_dispatch")
        return c

    reports = SensorReportRepository(connect)
    service.handle_hello(control_topic(node, "hello"), hello(node))
    channel = spec["devices"][0]["channels"][0]["channel_id"]
    raw = serialize_report(
        {
            "schema": REPORT_SCHEMA,
            "node": node,
            "epoch": 1,
            "nonce": "boot-nonce-1",
            "boot_id": "boot-1",
            "report_seq": 1,
            "config_revision": 1,
            "app_version": "1.0.0",
            "queue_pending": 2,
            "clock_valid": True,
            "channels": [{"channel_id": channel, "status": "OK"}],
        }
    )
    assert reports.handle_reported(control_topic(node, "reported"), raw).accepted
    # Use the same protected SQL session adapter as configuration reads.
    status = SensorWorkspaceRepository(config.repository).reported(gateway)
    assert status["channels"][0]["channel_id"] == channel
    assert status["channels"][0]["reported_at"]
    assert status["queue_pending"] == 2
    service.handle_hello(control_topic(node, "hello"), hello(node, "new-nonce", "new-boot"))
    with pytest.raises(MetadataRepositoryError):
        reports.handle_reported(control_topic(node, "reported"), raw)
