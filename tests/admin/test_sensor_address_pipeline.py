"""Disposable PostgreSQL proof of one audited, sequenced address operation."""

# ruff: noqa: F401,F811 -- fixtures supply the isolated baseline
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

from huahai_iot.config_dispatch import GatewayHello
from huahai_iot.sensor_address_maintenance import AddressMaintenanceError, crc16
from huahai_iot.sensor_address_service import AddressControlService
from huahai_iot_admin.config_dispatch_repository import ConfigDispatchRepository
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.sensor_address_repository import AdminAddressRepository, ControlAddressRepository
from huahai_iot_admin.sensor_diagnostic_repository import AdminDiagnosticRepository

ROOT = Path(__file__).resolve().parents[2]
KEY = b"isolated-control-key-material-32!"


def test_postgres_address_sequence_proof_and_no_automatic_configuration_change(db, control_setup):
    configuration, _, _, _, _, gateway, node, _ = control_setup
    with psycopg.connect(db[0]) as connection:
        for number in ("016_diagnostic_reads.sql", "017_address_maintenance.sql",
                       "018_ld764c_address_profile_v2.sql"):
            source = (ROOT / "sql/postgresql/sensor_config" / number).read_text()
            connection.execute("\n".join(line for line in source.splitlines() if not line.startswith("\\")))
        connection.execute(
            "UPDATE iot.sensor_configuration_state s SET reported_revision=desired_revision,"
            "reported_hash=(SELECT payload_hash FROM iot.sensor_configuration_versions v "
            "WHERE v.gateway_id=s.gateway_id AND v.revision=s.desired_revision),sync_status='APPLIED' "
            "WHERE gateway_id=%s",
            (gateway,),
        )

    admin = AdminAddressRepository(configuration.repository)
    request_id = str(uuid4())
    with pytest.raises(MetadataRepositoryError) as occupied:
        admin.create(gateway, str(uuid4()), "rs485-1", "LD758C_ID_0064_V1", 3, 1, True)
    assert occupied.value.reason_code == "ADDRESS_TARGET_OCCUPIED"
    created = admin.create(gateway, request_id, "rs485-1", "LD758C_ID_0064_V1", 1, 3, True)
    assert created["status"] == "PENDING"
    diagnostic = AdminDiagnosticRepository(configuration.repository)
    with pytest.raises(MetadataRepositoryError) as busy:
        diagnostic.create(gateway, str(uuid4()), "rs485-1", 5, 3, 0, 1)
    assert busy.value.reason_code == "ADDRESS_GATEWAY_BUSY"

    def connect():
        connection = psycopg.connect(db[0])
        connection.execute("SET ROLE huahai_config_dispatch")
        return connection

    dispatch = ConfigDispatchRepository(connect)
    dispatch.register_hello(GatewayHello.from_mapping({
        "node": node, "epoch": 1, "boot_nonce": "address-nonce", "boot_id": "address-boot",
        "reported_revision": None, "reported_hash": None,
        "capabilities": {"address_change_v1": True},
    }))
    sent = []

    class Publisher:
        def publish(self, topic, payload, **kwargs):
            sent.append((topic, json.loads(payload), kwargs))
            return True

    repository = ControlAddressRepository(connect)
    service = AddressControlService(
        repository, SimpleNamespace(get_control_key=lambda _: KEY), Publisher(),
    )
    assert service.dispatch_one() is True
    assert repository.claim() is None
    desired = sent[0][1]
    envelope = desired["envelope"]
    assert envelope["kind"] == "ADDRESS_CHANGE"
    probe = bytes.fromhex("030302011e")
    body = dict(
        schema="HH-ADDRESS-RESULT-v1", node=node, epoch=envelope["epoch"],
        nonce=envelope["nonce"], boot_id="address-boot", seq=envelope["seq"],
        request_id=request_id, payload_sha256=envelope["payload_sha256"],
        status="APPLIED", before_hex="fa030200019c50",
        write_echo_hex="fa06006400039d9f", after_hex="fa030200031d91",
        probe_hex=(probe + crc16(probe)).hex(), write_attempted=True,
        error_code=None, observed_at_ms=int(time.time() * 1000),
    )
    topic = f"huahai/control/v1/devices/{node}/diagnostic"
    bad = dict(body, after_hex="fa030200019c50")
    with pytest.raises(AddressMaintenanceError):
        service.handle_result(topic, json.dumps(bad).encode())
    assert service.handle_result(topic, json.dumps(body).encode()) is True
    assert admin.get(gateway, request_id)["status"] == "APPLIED"
    assert admin.latest(gateway)["request_id"] == request_id
    assert diagnostic.create(gateway, str(uuid4()), "rs485-1", 5, 3, 0, 1)["status"] == "PENDING"
    assert configuration.get(gateway)["desired_revision"] == 1
    with psycopg.connect(db[0]) as connection:
        assert connection.execute(
            "SELECT write_echo_hex FROM iot.sensor_address_changes WHERE request_id=%s", (request_id,)
        ).fetchone()[0] == "fa06006400039d9f"


def test_uncertain_job_requires_two_later_read_only_probes_before_new_write(db, control_setup):
    configuration, _, _, _, _, gateway, _, _ = control_setup
    with psycopg.connect(db[0]) as connection:
        for number in ("016_diagnostic_reads.sql", "017_address_maintenance.sql",
                       "018_ld764c_address_profile_v2.sql"):
            source = (ROOT / "sql/postgresql/sensor_config" / number).read_text()
            connection.execute("\n".join(line for line in source.splitlines() if not line.startswith("\\")))
        connection.execute(
            "UPDATE iot.sensor_configuration_state s SET reported_revision=desired_revision,"
            "reported_hash=(SELECT payload_hash FROM iot.sensor_configuration_versions v "
            "WHERE v.gateway_id=s.gateway_id AND v.revision=s.desired_revision),"
            "sync_status='APPLIED' WHERE gateway_id=%s", (gateway,),
        )
    admin = AdminAddressRepository(configuration.repository)
    diagnostic = AdminDiagnosticRepository(configuration.repository)
    uncertain = str(uuid4())
    admin.create(gateway, uncertain, "rs485-1", "LD758C_ID_0064_V1", 1, 3, True)
    with psycopg.connect(db[0]) as connection:
        connection.execute(
            "UPDATE iot.sensor_address_changes SET status='UNCERTAIN',"
            "error_code='RESULT_TIMEOUT',created_at=now()-interval '3 minutes',"
            "expires_at=now()-interval '90 seconds',completed_at=now() WHERE request_id=%s",
            (uncertain,),
        )
    with pytest.raises(MetadataRepositoryError) as blocked:
        admin.create(gateway, str(uuid4()), "rs485-1", "LD758C_ID_0064_V1", 3, 4, True)
    assert blocked.value.reason_code == "ADDRESS_UNCERTAIN_REVIEW_REQUIRED"

    old_probe, new_probe = str(uuid4()), str(uuid4())
    diagnostic.create(gateway, old_probe, "rs485-1", 1, 3, 0, 1)
    with psycopg.connect(db[0]) as connection:
        connection.execute(
            "UPDATE iot.sensor_diagnostic_reads SET status='FAILED',"
            "error_code='SENSOR_RESPONSE_TIMEOUT',observed_at_ms=%s,completed_at=now()"
            " WHERE request_id=%s", (int(time.time() * 1000), old_probe),
        )
    diagnostic.create(gateway, new_probe, "rs485-1", 3, 3, 0, 1)
    frame = bytes.fromhex("030302011e")
    with psycopg.connect(db[0]) as connection:
        connection.execute(
            "UPDATE iot.sensor_diagnostic_reads SET status='OK',raw_frame_hex=%s,"
            "observed_at_ms=%s,completed_at=now() WHERE request_id=%s",
            ((frame + crc16(frame)).hex(), int(time.time() * 1000), new_probe),
        )
    resolved = admin.reconcile(gateway, uncertain, old_probe, new_probe, True)
    assert resolved["reconciled_address"] == 3
    assert admin.get(gateway, uncertain)["status"] == "UNCERTAIN"
    assert admin.get(gateway, uncertain)["reconciled_address"] == 3
    resumed = admin.create(gateway, str(uuid4()), "rs485-1", "LD758C_ID_0064_V1", 3, 4, True)
    assert resumed["status"] == "PENDING"


def test_ld764c_v2_requires_new_device_capability_and_rejects_old_ec_profile(db, control_setup):
    configuration, _, _, _, _, gateway, node, _ = control_setup
    with psycopg.connect(db[0]) as connection:
        for number in ("016_diagnostic_reads.sql", "017_address_maintenance.sql",
                       "018_ld764c_address_profile_v2.sql"):
            source = (ROOT / "sql/postgresql/sensor_config" / number).read_text()
            connection.execute("\n".join(line for line in source.splitlines() if not line.startswith("\\")))
        connection.execute(
            "UPDATE iot.sensor_configuration_state s SET reported_revision=desired_revision,"
            "reported_hash=(SELECT payload_hash FROM iot.sensor_configuration_versions v "
            "WHERE v.gateway_id=s.gateway_id AND v.revision=s.desired_revision),"
            "sync_status='APPLIED' WHERE gateway_id=%s", (gateway,),
        )
    admin = AdminAddressRepository(configuration.repository)
    with pytest.raises(MetadataRepositoryError) as old:
        admin.create(gateway, str(uuid4()), "rs485-1", "LD764C_ID_0064_V1", 1, 3, True)
    assert old.value.reason_code == "ADDRESS_REQUEST_INVALID"
    created = admin.create(gateway, str(uuid4()), "rs485-1", "LD764C_ID_0064_V2", 1, 3, True)
    assert created["status"] == "PENDING"

    def connect():
        connection = psycopg.connect(db[0])
        connection.execute("SET ROLE huahai_config_dispatch")
        return connection

    dispatch = ConfigDispatchRepository(connect)
    dispatch.register_hello(GatewayHello.from_mapping({
        "node": node, "epoch": 1, "boot_nonce": "old-app-nonce", "boot_id": "old-app-boot",
        "reported_revision": None, "reported_hash": None,
        "capabilities": {"address_change_v1": True},
    }))
    repository = ControlAddressRepository(connect)
    assert repository.claim() is None
    dispatch.register_hello(GatewayHello.from_mapping({
        "node": node, "epoch": 1, "boot_nonce": "new-app-nonce", "boot_id": "new-app-boot",
        "reported_revision": None, "reported_hash": None,
        "capabilities": {"address_change_v1": True, "address_change_v2": True},
    }))
    assert repository.claim()["profile_id"] == "LD764C_ID_0064_V2"
