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


def test_hk_profile_upgrade_pause_power_cycle_proof_and_no_automatic_configuration_change(db, control_setup):
    from huahai_iot.sensor_configuration import GatewayConfiguration

    configuration, _, _, _, _, gateway, node, spec = control_setup
    with psycopg.connect(db[0]) as connection:
        for number in ("016_diagnostic_reads.sql", "017_address_maintenance.sql",
                       "018_ld764c_address_profile_v2.sql", "021_hk_th_address_profile.sql"):
            source = (ROOT / "sql/postgresql/sensor_config" / number).read_text()
            connection.execute("\n".join(line for line in source.splitlines() if not line.startswith("\\")))

    def applied():
        with psycopg.connect(db[0]) as connection:
            connection.execute(
                "UPDATE iot.sensor_configuration_state s SET reported_revision=desired_revision,"
                "reported_hash=(SELECT payload_hash FROM iot.sensor_configuration_versions v "
                "WHERE v.gateway_id=s.gateway_id AND v.revision=s.desired_revision),"
                "sync_status='APPLIED' WHERE gateway_id=%s", (gateway,),
            )

    with psycopg.connect(db[1]) as connection, pytest.raises(psycopg.errors.InsufficientPrivilege):
        connection.execute("SELECT admin_rpc.sensor_hk_address_readiness(%s::uuid)", (gateway,))
    with psycopg.connect(db[0]) as connection:
        assert connection.execute(
            "SELECT has_table_privilege('huahai_admin_data_rpc_owner',"
            "'iot.sensor_control_state','SELECT')"
        ).fetchone()[0] is False

    applied()
    admin = AdminAddressRepository(configuration.repository)
    with pytest.raises(MetadataRepositoryError) as active:
        admin.create(gateway, str(uuid4()), "rs485-1", "HK_TH_ID_000A_V1", 1, 4, True)
    assert active.value.reason_code == "ADDRESS_SOURCE_COLLECTION_ACTIVE"

    spec["devices"][0]["enabled"] = False
    configuration.save(gateway, GatewayConfiguration.model_validate(spec), 1, "pause-hk-old-address")
    applied()

    def connect():
        connection = psycopg.connect(db[0])
        connection.execute("SET ROLE huahai_config_dispatch")
        return connection

    dispatch = ConfigDispatchRepository(connect)
    dispatch.register_hello(GatewayHello.from_mapping({
        "node": node, "epoch": 1, "boot_nonce": "hk-old-nonce", "boot_id": "hk-old-boot",
        "reported_revision": None, "reported_hash": None,
        "capabilities": {"address_change_v1": True, "diagnostic_read_v1": True},
    }))
    with pytest.raises(MetadataRepositoryError) as unsupported:
        admin.create(gateway, str(uuid4()), "rs485-1", "HK_TH_ID_000A_V1", 1, 4, True)
    assert unsupported.value.reason_code == "ADDRESS_PROFILE_DEVICE_UPGRADE_REQUIRED"
    dispatch.register_hello(GatewayHello.from_mapping({
        "node": node, "epoch": 1, "boot_nonce": "hk-new-nonce", "boot_id": "hk-new-boot",
        "reported_revision": None, "reported_hash": None,
        "capabilities": {"address_change_v1": True, "address_change_hk_th_v1": True,
                         "diagnostic_read_v1": True, "local_health": "HEALTHY"},
    }))
    with psycopg.connect(db[0]) as connection:
        connection.execute("UPDATE iot.sensor_control_state SET last_hello_at=now()-interval '5 minutes' "
                           "WHERE gateway_id=%s", (gateway,))
    with pytest.raises(MetadataRepositoryError) as offline:
        admin.create(gateway, str(uuid4()), "rs485-1", "HK_TH_ID_000A_V1", 1, 4, True)
    assert offline.value.reason_code == "ADDRESS_DEVICE_OFFLINE"
    with psycopg.connect(db[0]) as connection:
        connection.execute(
            "UPDATE iot.sensor_control_state SET last_hello_at=now() WHERE gateway_id=%s", (gateway,),
        )

    with pytest.raises(MetadataRepositoryError) as occupied:
        admin.create(gateway, str(uuid4()), "rs485-1", "HK_TH_ID_000A_V1", 1, 2, True)
    assert occupied.value.reason_code == "ADDRESS_TARGET_OCCUPIED"
    request_id = str(uuid4())
    assert admin.create(gateway, request_id, "rs485-1", "HK_TH_ID_000A_V1", 1, 4, True)["status"] == "PENDING"
    sent = []

    class Publisher:
        def publish(self, topic, raw, **kwargs):
            sent.append(json.loads(raw))
            return True

    service = AddressControlService(ControlAddressRepository(connect),
                                    SimpleNamespace(get_control_key=lambda _: KEY), Publisher())
    assert service.dispatch_one()
    envelope = sent[0]["envelope"]

    def frame(body):
        return (body + crc16(body)).hex()

    result = {
        "schema": "HH-ADDRESS-RESULT-v1", "node": node,
        "epoch": envelope["epoch"], "nonce": envelope["nonce"], "boot_id": "hk-new-boot",
        "seq": envelope["seq"], "request_id": request_id,
        "payload_sha256": envelope["payload_sha256"], "status": "UNCERTAIN",
        "before_hex": frame(bytes.fromhex("0103020001")),
        "write_echo_hex": frame(bytes.fromhex("0106000a0004")),
        "after_hex": None, "probe_hex": None, "write_attempted": True,
        "error_code": "ADDRESS_POWER_CYCLE_REQUIRED", "observed_at_ms": int(time.time() * 1000),
    }
    assert service.handle_result(f"huahai/control/v1/devices/{node}/diagnostic", json.dumps(result).encode())
    assert admin.get(gateway, request_id)["status"] == "UNCERTAIN"
    assert configuration.get(gateway)["desired_revision"] == 2
    with pytest.raises(MetadataRepositoryError) as no_retry:
        admin.create(gateway, str(uuid4()), "rs485-1", "HK_TH_ID_000A_V1", 1, 4, True)
    assert no_retry.value.reason_code == "ADDRESS_UNCERTAIN_REVIEW_REQUIRED"

    # Simulate the end of this control window; do not sleep or rewrite the
    # historical write proof. New evidence must be newer than the window.
    with psycopg.connect(db[0]) as connection:
        connection.execute("UPDATE iot.sensor_address_changes "
                           "SET expires_at=created_at+interval '1 millisecond' "
                           "WHERE request_id=%s", (request_id,))
    diagnostic = AdminDiagnosticRepository(configuration.repository)
    old_probe, new_probe = str(uuid4()), str(uuid4())
    diagnostic.create(gateway, old_probe, "rs485-1", 1, 3, 0, 1)
    with psycopg.connect(db[0]) as connection:
        connection.execute("UPDATE iot.sensor_diagnostic_reads SET status='FAILED',"
                           "error_code='SENSOR_RESPONSE_TIMEOUT',completed_at=now() "
                           "WHERE request_id=%s", (old_probe,))
    diagnostic.create(gateway, new_probe, "rs485-1", 4, 3, 0, 1)
    with psycopg.connect(db[0]) as connection:
        connection.execute("UPDATE iot.sensor_diagnostic_reads SET status='OK',raw_frame_hex=%s,"
                           "completed_at=now() WHERE request_id=%s",
                           (frame(bytes.fromhex("0403020112")), new_probe))
    assert admin.reconcile(gateway, request_id, old_probe, new_probe, True)["reconciled_address"] == 4
    persisted = admin.get(gateway, request_id)
    assert persisted["status"] == "UNCERTAIN" and persisted["profile_id"] == "HK_TH_ID_000A_V1"
    assert configuration.get(gateway)["desired_revision"] == 2
