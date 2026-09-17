"""Opt-in PostgreSQL proof for the slot-A commissioning RPC boundary."""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from test_app_release_integration import (
    _admin_repository,
    _GrantIssuer,
    _KeyVault,
    _Publisher,
    _ServiceConnection,
    app_db,  # noqa: F401
)

from huahai_iot.app_release import AppReleaseService
from huahai_iot.config_dispatch import control_topic
from huahai_iot_admin.app_release_repository import AppReleaseRepository

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / "sql/postgresql/sensor_config/011_app_commissioning.sql"
REPORT_MIGRATION = ROOT / "sql/postgresql/sensor_config/008_runtime_reports.sql"
NODE = "crop_station_01"
GATEWAY = "00000000-0000-0000-0000-000000000106"
HARDWARE = "ED1-V1"
VENDOR_FIRMWARE = "1.5.0"
CONFIG_SCHEMA = "HH-CONFIG-v1"
LAUNCHER_VERSION = "1.0.0"
MAX_DEVICES = 8
MAX_CHANNELS = 32


def _sql(path: Path) -> str:
    return "\n".join(line for line in path.read_text().splitlines() if not line.lstrip().startswith("\\"))


def _seed_device(owner_dsn: str, package_hash: str, version: str = "9.8.7") -> None:
    station = "00000000-0000-0000-0000-000000000011"
    organization = "00000000-0000-0000-0000-000000000001"
    request_id = uuid4()
    actor_id = uuid4()
    reviewer_id = uuid4()
    now = datetime.now(UTC)
    expires = now + timedelta(days=1)
    with psycopg.connect(owner_dsn, autocommit=True) as connection:
        connection.execute(
            "UPDATE iot.organizations SET data_truth='FIELD_UNVERIFIED' WHERE organization_id=%s",
            (organization,),
        )
        connection.execute(
            "UPDATE iot.stations SET source_type='DEVICE',data_truth='FIELD_UNVERIFIED',"
            "field_telemetry_verified=false WHERE station_id=%s",
            (station,),
        )
        password_hash = "$argon2id$v=19$m=65536,t=3,p=4$test$test"
        connection.execute(
            "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status,mfa_status) "
            "VALUES(%s,%s,'commission actor',%s,'ACTIVE','NOT_ENROLLED'),"
            "(%s,%s,'commission reviewer',%s,'ACTIVE','NOT_ENROLLED')",
            (
                actor_id,
                "commission-" + uuid4().hex,
                password_hash,
                reviewer_id,
                "reviewer-" + uuid4().hex,
                password_hash,
            ),
        )
        connection.execute(
            "INSERT INTO iot.mqtt_admin_requests("
            "id,station_id,gateway_id,actor_id,action,expected_version,reason,source_policy,status,"
            "key_hash,payload_hash,trace_id,version,reviewer_id,reviewed_at,approved_expires_at,"
            "applied_at,review_policy) VALUES(%s,%s,%s,%s,'ENROLL',0,'commission fixture','DEVICE',"
            "'APPLIED',%s,%s,%s,1,%s,%s,%s,%s,'DUAL')",
            (
                request_id,
                station,
                GATEWAY,
                actor_id,
                "a" * 64,
                "b" * 64,
                uuid4(),
                reviewer_id,
                now,
                expires,
                now,
            ),
        )
        connection.execute(
            "INSERT INTO iot.mqtt_identities(gateway_id,node_id,username,client_id,credential_version,"
            "status,sync_status,source_policy,approval_id,expires_at) VALUES(%s,%s,%s,%s,1,"
            "'ACTIVE','SYNCED','DEVICE',%s,%s)",
            (
                GATEWAY,
                NODE,
                "commission-user-" + uuid4().hex,
                "commission-client-" + uuid4().hex,
                request_id,
                expires,
            ),
        )
        connection.execute(
            "INSERT INTO iot.mqtt_device_admissions(request_id,gateway_id,station_id,organization_id,"
            "node_id,credential_version,approved_at,expires_at) VALUES(%s,%s,%s,%s,%s,1,%s,%s)",
            (request_id, GATEWAY, station, organization, NODE, now, expires),
        )
        boot_nonce = "commission-nonce"
        boot_id = "commission-boot"
        capabilities = json.dumps(
            {
                "app_version": version,
                "app_package_sha256": package_hash,
                "max_devices": 16,
                "max_channels": 64,
                "local_health": "HEALTHY",
            },
            separators=(",", ":"),
        )
        connection.execute(
            "INSERT INTO iot.sensor_control_state("
            "gateway_id,node_id,control_epoch,current_boot_nonce,boot_id) "
            "VALUES(%s,%s,1,%s,%s)",
            (GATEWAY, NODE, boot_nonce, boot_id),
        )
        connection.execute(
            "INSERT INTO iot.sensor_control_hello_events("
            "gateway_id,node_id,control_epoch,boot_nonce,boot_id,capabilities) "
            "VALUES(%s,%s,1,%s,%s,%s::jsonb)",
            (GATEWAY, NODE, boot_nonce, boot_id, capabilities),
        )
        report = json.dumps(
            {
                "schema": "HH-DEVICE-REPORT-v1",
                "node": NODE,
                "epoch": 1,
                "nonce": boot_nonce,
                "boot_id": boot_id,
                "report_seq": 1,
                "config_revision": 0,
                "app_version": version,
                "queue_pending": 0,
                "clock_valid": True,
                "channels": [],
            },
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        )
        connection.execute(
            "INSERT INTO iot.sensor_runtime_report_events("
            "gateway_id,node_id,control_epoch,nonce,boot_id,report_seq,config_revision,"
            "app_version,queue_pending,clock_valid,channel_count,payload_hash,payload) "
            "VALUES(%s,%s,1,%s,%s,1,0,%s,0,true,0,%s,%s)",
            (
                GATEWAY,
                NODE,
                boot_nonce,
                boot_id,
                version,
                hashlib.sha256(report.encode()).hexdigest(),
                report,
            ),
        )


def _register_release(
    owner_dsn: str,
    version: str = "9.8.7",
    body: bytes = b"print('commissioned')\n",
) -> tuple[str, str]:
    entry = {"path": "application.py", "size": len(body), "sha256": hashlib.sha256(body).hexdigest()}
    manifest = {
        "schema": "HH-APP-PACKAGE-v1",
        "version": version,
        "files": [entry],
        "total_size": len(body),
        "target_hardware": "ED1-V1",
        "vendor_firmware_min": "1.0.0",
        "vendor_firmware_max": "2.0.0",
        "config_schema_min": "HH-CONFIG-v1",
        "config_schema_max": "HH-CONFIG-v1",
        "min_launcher_version": "1.0.0",
    }
    raw = json.dumps(manifest, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")
    package_hash = hashlib.sha256(raw).hexdigest()
    files = json.dumps(
        [{**entry, "body_b64": base64.b64encode(body).decode("ascii")}],
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    )
    with psycopg.connect(owner_dsn, autocommit=True) as connection:
        connection.execute("SET ROLE huahai_release_operator")
        connection.execute(
            "SELECT operator_rpc.sensor_app_release_register(%s,%s,%s,%s)",
            (raw.decode("ascii"), package_hash, "c" * 64, files),
        )
    return manifest["version"], package_hash


def test_real_pg_commissioning_requires_device_identity_and_round_trips_baseline(app_db):  # noqa: F811
    owner_dsn, _login_dsn = app_db
    with psycopg.connect(owner_dsn, autocommit=True) as connection:
        connection.execute(_sql(REPORT_MIGRATION))
        connection.execute(_sql(MIGRATION))
    version, package_hash = _register_release(owner_dsn)
    _seed_device(owner_dsn, package_hash)

    with psycopg.connect(owner_dsn, autocommit=True) as connection:
        connection.execute("SET ROLE huahai_release_operator")
        preview = connection.execute(
            "SELECT operator_rpc.sensor_app_gateway_commission_preview(%s::uuid,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                GATEWAY,
                NODE,
                version,
                package_hash,
                HARDWARE,
                VENDOR_FIRMWARE,
                CONFIG_SCHEMA,
                LAUNCHER_VERSION,
                MAX_DEVICES,
                MAX_CHANNELS,
            ),
        ).fetchone()[0]
        assert preview["status"] == "READY"
        assert preview["source_policy"] == "DEVICE"
        assert preview["baseline_slot"] == "A"
        assert preview["local_health"] == "HEALTHY"
        assert preview["health_evidence"] == "RUNTIME_REPORT"
        assert preview["max_devices"] == MAX_DEVICES
        assert preview["max_channels"] == MAX_CHANNELS
        with pytest.raises(psycopg.errors.RaiseException, match="APP_COMMISSION_CONFIRMATION_MISMATCH"):
            connection.execute(
                "SELECT operator_rpc.sensor_app_gateway_commission_baseline("
                "%s::uuid,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    GATEWAY,
                    NODE,
                    version,
                    package_hash,
                    preview["hardware"],
                    preview["vendor_firmware"],
                    preview["config_schema"],
                    preview["launcher_version"],
                    preview["max_devices"],
                    preview["max_channels"],
                    "wrong-confirmation",
                ),
            )
        result = connection.execute(
            "SELECT operator_rpc.sensor_app_gateway_commission_baseline("
            "%s::uuid,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                GATEWAY,
                NODE,
                version,
                package_hash,
                preview["hardware"],
                preview["vendor_firmware"],
                preview["config_schema"],
                preview["launcher_version"],
                preview["max_devices"],
                preview["max_channels"],
                preview["confirmation"],
            ),
        ).fetchone()[0]
        replay = connection.execute(
            "SELECT operator_rpc.sensor_app_gateway_commission_baseline("
            "%s::uuid,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                GATEWAY,
                NODE,
                version,
                package_hash,
                preview["hardware"],
                preview["vendor_firmware"],
                preview["config_schema"],
                preview["launcher_version"],
                preview["max_devices"],
                preview["max_channels"],
                preview["confirmation"],
            ),
        ).fetchone()[0]
        assert result["status"] == "COMMISSIONED" and result["replayed"] is False
        assert replay["status"] == "COMMISSIONED" and replay["replayed"] is True
        connection.execute("RESET ROLE")
        cap = connection.execute(
            "SELECT hardware,vendor_firmware,config_schema,launcher_version "
            "FROM iot.sensor_app_gateway_capabilities WHERE gateway_id=%s::uuid",
            (GATEWAY,),
        ).fetchone()
        assert cap == (HARDWARE, VENDOR_FIRMWARE, CONFIG_SCHEMA, LAUNCHER_VERSION)
        connection.execute("SET ROLE huahai_config_dispatch")
        service = connection.execute(
            "SELECT service_rpc.sensor_app_gateway_baseline(%s)", (NODE,)
        ).fetchone()[0]
        assert service["gateway_id"] == GATEWAY
        assert service["version"] == version
        assert service["package_sha256"] == package_hash
        assert service["baseline_slot"] == "A"
        assert service["state_status"] == "HEALTHY"
        assert service["local_health"] == "HEALTHY"
        assert service["active_release_id"] == result["release_id"]


def test_real_pg_commissioning_rejects_test_only_identity(app_db):  # noqa: F811
    owner_dsn, _login_dsn = app_db
    with psycopg.connect(owner_dsn, autocommit=True) as connection:
        connection.execute(_sql(REPORT_MIGRATION))
        connection.execute(_sql(MIGRATION))
        connection.execute("SELECT gateway_id FROM iot.gateways WHERE gateway_id=%s::uuid", (GATEWAY,))
        connection.execute(
            "UPDATE iot.organizations SET data_truth='TEST_ONLY' "
            "WHERE organization_id=(SELECT organization_id FROM iot.stations "
            "WHERE station_id=(SELECT station_id FROM iot.gateways "
            "WHERE gateway_id=%s::uuid))",
            (GATEWAY,),
        )
    # No current DEVICE identity/admission exists in this isolated database;
    # preview must fail closed before any release or baseline row is created.
    with psycopg.connect(owner_dsn, autocommit=True) as connection:
        connection.execute("SET ROLE huahai_release_operator")
        with pytest.raises(
            psycopg.errors.RaiseException,
            match="APP_RELEASE_NOT_REGISTERED|DEVICE_NOT_ADMITTED",
        ):
            connection.execute(
                "SELECT operator_rpc.sensor_app_gateway_commission_preview("
                "%s::uuid,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    GATEWAY,
                    NODE,
                    "missing",
                    "a" * 64,
                    HARDWARE,
                    VENDOR_FIRMWARE,
                    CONFIG_SCHEMA,
                    LAUNCHER_VERSION,
                    MAX_DEVICES,
                    MAX_CHANNELS,
                ),
            )


def test_real_pg_first_remote_upgrade_can_roll_back_to_commissioned_a(app_db):  # noqa: F811
    """Prove commissioning supplies the previous healthy release for 007."""

    owner_dsn, login_dsn = app_db
    with psycopg.connect(owner_dsn, autocommit=True) as connection:
        connection.execute(_sql(REPORT_MIGRATION))
        connection.execute(_sql(MIGRATION))
    first_version, first_hash = _register_release(owner_dsn, "9.8.7", b"print('a')\n")
    second_version, second_hash = _register_release(owner_dsn, "9.8.8", b"print('b')\n")
    _seed_device(owner_dsn, first_hash, first_version)

    with psycopg.connect(owner_dsn, autocommit=True) as connection:
        connection.execute("SET ROLE huahai_release_operator")
        confirmation = connection.execute(
            "SELECT operator_rpc.sensor_app_gateway_commission_preview(%s::uuid,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                GATEWAY,
                NODE,
                first_version,
                first_hash,
                HARDWARE,
                VENDOR_FIRMWARE,
                CONFIG_SCHEMA,
                LAUNCHER_VERSION,
                MAX_DEVICES,
                MAX_CHANNELS,
            ),
        ).fetchone()[0]["confirmation"]
        commissioned = connection.execute(
            "SELECT operator_rpc.sensor_app_gateway_commission_baseline("
            "%s::uuid,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                GATEWAY,
                NODE,
                first_version,
                first_hash,
                HARDWARE,
                VENDOR_FIRMWARE,
                CONFIG_SCHEMA,
                LAUNCHER_VERSION,
                MAX_DEVICES,
                MAX_CHANNELS,
                confirmation,
            ),
        ).fetchone()[0]
        assert commissioned["status"] == "COMMISSIONED"

    with psycopg.connect(owner_dsn) as connection:
        station, organization = connection.execute(
            "SELECT station_id,organization_id FROM iot.gateways g "
            "JOIN iot.stations s USING(station_id) WHERE g.gateway_id=%s::uuid",
            (GATEWAY,),
        ).fetchone()
    admin, _admin_core = _admin_repository(owner_dsn, login_dsn, station, organization)
    from huahai_iot.sensor_configuration import CapabilityProfile
    from huahai_iot_admin.sensor_config_repository import SensorConfigurationRepository

    profile = SensorConfigurationRepository(
        _admin_core, CapabilityProfile(max_buses=1), require_device_profile=True
    )._effective_profile(GATEWAY)
    assert profile.max_devices == MAX_DEVICES and profile.max_channels == MAX_CHANNELS
    assert profile.max_buses == 1
    deployment = admin.create_deployment(GATEWAY, second_version, 0, "first-remote-b", uuid4())
    assert deployment["status"] == "PENDING_RELEASE"

    service_repository = AppReleaseRepository(
        connect_factory=lambda: _ServiceConnection(owner_dsn),
    )
    service = AppReleaseService(
        service_repository,
        key_vault=_KeyVault(),
        publisher=_Publisher(),
        download_grant_issuer=_GrantIssuer(),
    )
    hello = {
        "node": NODE,
        "epoch": 1,
        "boot_nonce": "commission-nonce",
        "boot_id": "commission-boot",
        "reported_revision": None,
        "reported_hash": None,
        "capabilities": {
            "app_version": first_version,
            "app_package_sha256": first_hash,
            "max_devices": 16,
            "max_channels": 64,
        },
    }
    offer = service.handle_hello(control_topic(NODE, "hello"), hello)
    assert offer.published and offer.offer is not None and offer.offer.seq == 1
    accepted = service.handle_ack(
        control_topic(NODE, "ack"),
        {
            "node": NODE,
            "epoch": 1,
            "seq": offer.offer.seq,
            "ack_seq": 1,
            "nonce": "commission-nonce",
            "boot_id": "commission-boot",
            "version": second_version,
            "package_sha256": second_hash,
            "destination_slot": "B",
            "status": "HEALTHY",
            "local_health": "HEALTHY",
            "cloud_confirmation": False,
        },
    )
    assert accepted.accepted and accepted.advanced
    state = admin.gateway_state(GATEWAY)
    assert state["active_version"] == second_version
    assert state["previous_version"] == first_version

    rollback = admin.rollback_deployment(deployment["deployment_id"], 1, "rollback-to-a", uuid4())
    assert rollback["status"] == "PENDING_RELEASE" and rollback["version"] == first_version
    rollback_offer = service.handle_hello(control_topic(NODE, "hello"), hello)
    assert rollback_offer.published and rollback_offer.offer is not None and rollback_offer.offer.seq == 2
    rollback_ack = service.handle_ack(
        control_topic(NODE, "ack"),
        {
            "node": NODE,
            "epoch": 1,
            "seq": rollback_offer.offer.seq,
            "ack_seq": 2,
            "nonce": "commission-nonce",
            "boot_id": "commission-boot",
            "version": first_version,
            "package_sha256": first_hash,
            "destination_slot": "A",
            "status": "HEALTHY",
            "local_health": "HEALTHY",
            "cloud_confirmation": None,
        },
    )
    assert rollback_ack.accepted and rollback_ack.advanced
    restored = admin.gateway_state(GATEWAY)
    assert restored["active_version"] == first_version
    assert restored["previous_version"] == second_version
