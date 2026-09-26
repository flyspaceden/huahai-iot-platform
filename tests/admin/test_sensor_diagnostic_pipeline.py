"""Disposable PostgreSQL proof for a scoped, sequenced read and its real frame."""

# ruff: noqa: F401,F811 -- imported fixtures supply isolated baseline
import json
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from test_channel_telemetry import channel_setup
from test_control_pipeline import control_setup
from test_mqtt_admin_postgres import db
from test_sensor_config_journal import journal

from huahai_iot.sensor_diagnostic import DiagnosticError
from huahai_iot.sensor_diagnostic_service import DiagnosticControlService
from huahai_iot_admin.config_dispatch_repository import ConfigDispatchRepository
from huahai_iot_admin.sensor_diagnostic_repository import (
    AdminDiagnosticRepository,
    ControlDiagnosticRepository,
)

ROOT = Path(__file__).resolve().parents[2]
KEY = b"isolated-control-key-material-32!"
FRAME = "05030803e80117006800331ce7"


def test_postgres_diagnostic_sequence_publish_result_and_bad_crc_rejection(db, control_setup):
    configuration, _, _, _, _, gateway, node, _ = control_setup
    source = (ROOT / "sql/postgresql/sensor_config/016_diagnostic_reads.sql").read_text()
    request_id = str(uuid4())
    with psycopg.connect(db[0]) as connection:
        connection.execute("\n".join(line for line in source.splitlines() if not line.startswith("\\")))
        connection.execute(
            "UPDATE iot.sensor_configuration_state s SET reported_revision=desired_revision,"
            "reported_hash=(SELECT payload_hash FROM iot.sensor_configuration_versions v "
            "WHERE v.gateway_id=s.gateway_id AND v.revision=s.desired_revision),sync_status='APPLIED' "
            "WHERE gateway_id=%s",
            (gateway,),
        )
    admin = AdminDiagnosticRepository(configuration.repository)
    requested = admin.create(gateway, request_id, "rs485-1", 5, 3, 0, 4)
    assert requested["request_id"] == request_id and requested["status"] == "PENDING"

    def connect():
        connection = psycopg.connect(db[0])
        connection.execute("SET ROLE huahai_config_dispatch")
        return connection

    dispatch = ConfigDispatchRepository(connect)
    from huahai_iot.config_dispatch import GatewayHello

    dispatch.register_hello(GatewayHello.from_mapping({
        "node": node, "epoch": 1, "boot_nonce": "diagnostic-nonce", "boot_id": "diagnostic-boot",
        "reported_revision": None, "reported_hash": None,
        "capabilities": {"diagnostic_read_v1": True},
    }))
    sent = []

    class Publisher:
        def publish(self, topic, payload, **kwargs):
            sent.append((topic, json.loads(payload), kwargs))
            return True

    repository = ControlDiagnosticRepository(connect)
    service = DiagnosticControlService(
        repository, SimpleNamespace(get_control_key=lambda _: KEY), Publisher(),
    )
    assert service.dispatch_one() is True
    assert sent[0][0].endswith("/desired")
    desired = sent[0][1]
    envelope = desired["envelope"]
    payload = json.loads(desired["payload"])
    assert payload["request_id"] == request_id
    assert envelope["kind"] == "DIAGNOSTIC_READ"
    body = dict(
        schema="HH-DIAGNOSTIC-RESULT-v1", node=node, epoch=envelope["epoch"],
        nonce=envelope["nonce"], boot_id="diagnostic-boot", seq=envelope["seq"],
        request_id=request_id, payload_sha256=envelope["payload_sha256"],
        status="OK", raw_frame_hex=FRAME, error_code=None,
        observed_at_ms=int(time.time() * 1000),
    )
    topic = f"huahai/control/v1/devices/{node}/diagnostic"
    bad = dict(body, raw_frame_hex=FRAME[:-2] + "00")
    with pytest.raises(DiagnosticError):
        service.handle_result(topic, json.dumps(bad).encode())
    assert service.handle_result(topic, json.dumps(body).encode()) is True
    with psycopg.connect(db[0]) as connection:
        status, frame = connection.execute(
            "SELECT status,raw_frame_hex FROM iot.sensor_diagnostic_reads WHERE request_id=%s",
            (request_id,),
        ).fetchone()
    assert (status, frame) == ("OK", FRAME)
    assert admin.get(gateway, request_id)["raw_frame_hex"] == FRAME
    second_id = str(uuid4())
    assert admin.create(gateway, second_id, "rs485-1", 5, 3, 0, 4)["status"] == "PENDING"
    with psycopg.connect(db[0]) as connection:
        connection.execute("UPDATE iot.gateways SET auth_status='REVOKED' WHERE gateway_id=%s", (gateway,))
    assert repository.claim() is None
    with psycopg.connect(db[0]) as connection:
        revoked = connection.execute(
            "SELECT status,error_code FROM iot.sensor_diagnostic_reads WHERE request_id=%s",
            (second_id,),
        ).fetchone()
    assert revoked == ("FAILED", "DIAGNOSTIC_DEVICE_NOT_ADMITTED")
