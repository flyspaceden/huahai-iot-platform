"""RPC-boundary tests for the controlled application-release repository."""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest

from huahai_iot.app_release import (
    AppReleaseAck,
    ReviewedRelease,
    build_release_offer,
)
from huahai_iot_admin.app_release_repository import AppReleaseRepository
from huahai_iot_admin.metadata_repository import MetadataRepositoryError


def release_values():
    payload = b"print('candidate')\n"
    file_entry = {
        "path": "application.py",
        "size": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
    }
    manifest = {
        "schema": "HH-APP-PACKAGE-v1",
        "version": "1.2.0",
        "files": [file_entry],
        "total_size": len(payload),
        "target_hardware": "ED1-V1",
        "vendor_firmware_min": "1.0.0",
        "vendor_firmware_max": "2.0.0",
        "config_schema_min": "HH-CONFIG-v1",
        "config_schema_max": "HH-CONFIG-v1",
        "min_launcher_version": "1.0.0",
    }
    raw = json.dumps(manifest, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    release_id = str(uuid4())
    release_map = {
        "release_id": release_id,
        "version": "1.2.0",
        "manifest_raw": raw.decode(),
        "package_sha256": hashlib.sha256(raw).hexdigest(),
        "test_evidence_sha256": "a" * 64,
        "registered_at": datetime(2026, 9, 17, tzinfo=UTC).isoformat(),
    }
    return payload, manifest, raw, release_id, release_map


class Cursor:
    def __init__(self, value):
        self.value = value

    def fetchone(self):
        return None if self.value is None else (self.value,)


class Connection:
    def __init__(self, value=None):
        self.value = value
        self.calls: list[tuple[str, tuple[object, ...]]] = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, statement, params=()):
        self.calls.append((statement, params))
        return Cursor(self.value)


def reviewed_release() -> ReviewedRelease:
    payload, manifest, raw, _, _ = release_values()
    return ReviewedRelease(
        version="1.2.0",
        manifest=manifest,
        manifest_raw=raw,
        package_sha256=hashlib.sha256(raw).hexdigest(),
        test_evidence_sha256="a" * 64,
        files={"application.py": payload},
        artifact_directory="/private/operator/artifacts",
    )


def test_operator_registration_uses_only_reviewed_bytes_and_never_forwards_artifact_path():
    value = release_values()[4]
    connection = Connection(value)
    repository = AppReleaseRepository(operator_connect_factory=lambda: connection)

    record = repository.register_reviewed_release(reviewed_release())

    assert record.version == "1.2.0"
    statement, params = connection.calls[-1]
    assert "operator_rpc.sensor_app_release_register" in statement
    assert len(params) == 4
    assert all("private/operator" not in str(item) for item in params)
    files = json.loads(params[3])
    assert files[0]["path"] == "application.py"
    assert files[0]["body_b64"] == base64.b64encode(b"print('candidate')\n").decode()


class AdminRepository:
    def __init__(self, value):
        self.value = value
        self.calls = []
        self.gateway = SimpleNamespace(station_id="station-1")
        self.station = SimpleNamespace(organization_id="org-1")

    def get_gateway(self, identifier):
        self.calls.append(("gateway", identifier))
        return self.gateway

    def get_station(self, identifier):
        self.calls.append(("station", identifier))
        return self.station

    def _protected_rpc(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.value


def test_admin_selection_and_rollback_use_scoped_protected_rpc_and_expected_version():
    gateway = str(uuid4())
    deployment = str(uuid4())
    admin = AdminRepository(
        {
            "deployment_id": deployment,
            "gateway_id": gateway,
            "station_id": "station-1",
            "status": "PENDING_RELEASE",
            "device_applied": False,
        }
    )
    repository = AppReleaseRepository(admin)

    # Listing is a read-only protected action and does not accept an upload.
    admin.value = {"releases": []}
    assert repository.list_releases() == {"releases": []}
    admin.value = {
        "deployment_id": deployment,
        "gateway_id": gateway,
        "station_id": "station-1",
        "status": "PENDING_RELEASE",
        "device_applied": False,
    }
    fetched = repository.get_deployment(deployment)
    assert fetched["status"] == "PENDING_RELEASE"

    admin.value = {"deployment_id": deployment, "status": "PENDING_RELEASE", "device_applied": False}
    created = repository.create_deployment(gateway, "1.2.0", 3, "request-1")
    assert created["device_applied"] is False
    admin.value = {
        "deployment_id": deployment,
        "gateway_id": gateway,
        "station_id": "station-1",
        "status": "PENDING_RELEASE",
        "device_applied": False,
    }
    rolled = repository.rollback_deployment(deployment, 4, "rollback-1")
    assert rolled["device_applied"] is False
    protected = [call for call in admin.calls if isinstance(call[0], tuple)]
    assert any(call[0][0] == "gateway.update" and call[1]["write"] is True for call in protected)
    assert any(call[1].get("station_id") == "station-1" for call in protected)


def test_service_adapter_parses_pending_offer_ack_and_fixed_path_download_without_plaintext_token():
    payload, manifest, raw, release_id, release_map = release_values()
    gateway = str(uuid4())
    node = "node-release-1"
    pending = {
        **release_map,
        "deployment_id": str(uuid4()),
        "gateway_id": gateway,
        "node_id": node,
        "hardware": "ED1-V1",
        "vendor_firmware": "1.4.0",
        "config_schema": "HH-CONFIG-v1",
        "launcher_version": "1.1.0",
    }
    key = b"K" * 32
    release = repository_release(release_id, release_map)
    offer = build_release_offer(
        control_key=key,
        node=node,
        control_epoch=1,
        nonce="boot-1",
        seq=1,
        release=release,
    )
    reservation = {
        "deployment_id": pending["deployment_id"],
        "gateway_id": gateway,
        "node_id": node,
        "control_epoch": 1,
        "nonce": "boot-1",
        "seq": 1,
        "release_id": release_id,
        "version": "1.2.0",
        "package_hash": release_map["package_sha256"],
        "offer_id": str(uuid4()),
        "offer_manifest": offer.raw.decode(),
        "signature": offer.signature,
        "manifest_path": offer.manifest_path,
    }
    file_value = {
        "path": "application.py",
        "size": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "body_b64": base64.b64encode(payload).decode(),
    }
    values = iter(
        [
            pending,
            reservation,
            reservation,
            {
                "accepted": True,
                "advanced": False,
                "reason_code": "ACK_TARGET_NOT_CURRENT",
                "duplicate": False,
            },
            release_map,
            file_value,
        ]
    )
    connections: list[Connection] = []

    def connect():
        connection = Connection(next(values))
        connections.append(connection)
        return connection

    repository = AppReleaseRepository(connect_factory=connect)
    target = repository.pending_release(node)
    assert target is not None and target.release.version == "1.2.0"
    reserved = repository.reserve_release_offer(
        deployment_id=pending["deployment_id"], gateway_id=gateway, node=node,
        control_epoch=1, nonce="boot-1", release_id=release_id, version="1.2.0",
        package_sha256=release_map["package_sha256"],
    )
    assert reserved.offer_id == reservation["offer_id"]
    stored = repository.store_release_offer(reserved, offer)
    assert stored.offer is not None
    ack = AppReleaseAck.from_mapping({
        "node": node, "epoch": 1, "seq": 1, "ack_seq": 1, "nonce": "boot-1", "boot_id": "boot-1",
        "version": "1.2.0", "package_sha256": release_map["package_sha256"], "destination_slot": "B",
        "status": "HEALTHY", "local_health": "HEALTHY", "cloud_confirmation": False,
    })
    result = repository.record_release_ack(ack)
    assert result.reason_code == "ACK_TARGET_NOT_CURRENT"
    assert repository.get_manifest(node, "1.2.0", "a" * 64) is not None
    assert repository.get_file(node, "1.2.0", "application.py", "a" * 64) == payload
    assert all("testgrant" not in repr(call) for connection in connections for call in connection.calls)


def repository_release(release_id: str, value: dict[str, object]):
    from huahai_iot.app_release import ReleaseRecord

    return ReleaseRecord(
        release_id=release_id,
        version=str(value["version"]),
        manifest=json.loads(str(value["manifest_raw"])),
        manifest_raw=str(value["manifest_raw"]).encode(),
        package_sha256=str(value["package_sha256"]),
        test_evidence_sha256=str(value["test_evidence_sha256"]),
    )


def test_database_failures_are_generic_and_unknown_operator_or_service_is_unavailable():
    class BrokenConnection(Connection):
        def execute(self, statement, params=()):
            raise RuntimeError("raw password and SQL details")

    repository = AppReleaseRepository(connect_factory=lambda: BrokenConnection())
    with pytest.raises(MetadataRepositoryError) as error:
        repository.pending_release("node-release-1")
    assert error.value.status_code == 503
    assert error.value.message == "应用发布服务暂不可用。"
    assert "raw password" not in str(error.value)
    with pytest.raises(MetadataRepositoryError) as missing:
        AppReleaseRepository().register_reviewed_release(reviewed_release())
    assert missing.value.reason_code == "APP_RELEASE_OPERATOR_UNAVAILABLE"
