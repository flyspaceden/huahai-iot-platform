"""Pure tests for the reviewed application-release and APP_RELEASE offer contract."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta

import pytest

from huahai_iot import app_release
from huahai_iot.app_release import (
    AppHelloResult,
    AppReleaseAck,
    AppReleaseError,
    AppReleaseOffer,
    AppReleaseOfferReservation,
    AppReleaseService,
    GatewayReleaseContext,
    PendingRelease,
    ReleaseAckResult,
    ReleaseRecord,
    build_release_offer,
    fixed_release_file_path,
    fixed_release_manifest_path,
    load_reviewed_release,
    release_offer_with_grant,
    validate_package_manifest,
    validate_release_compatibility,
)
from huahai_iot.config_control import verify_control_envelope
from huahai_iot.config_dispatch import (
    ConfigDispatchError,
    ControlState,
    DownloadGrant,
    control_topic,
)

KEY = b"0123456789abcdef0123456789abcdef"
NODE = "node-release-1"
GATEWAY = "gateway-release-1"
NOW = datetime(2026, 9, 17, 12, tzinfo=UTC)


def package_manifest(files: dict[str, bytes] | None = None, *, version: str = "1.2.0"):
    files = files or {"application.py": b"print('candidate')\n", "scheduler.py": b"# scheduler\n"}
    entries = [
        {"path": path, "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}
        for path, payload in files.items()
    ]
    return (
        {
            "schema": "HH-APP-PACKAGE-v1",
            "version": version,
            "files": entries,
            "total_size": sum(item["size"] for item in entries),
            "target_hardware": "ED1-V1",
            "vendor_firmware_min": "1.0.0",
            "vendor_firmware_max": "2.0.0",
            "config_schema_min": "HH-CONFIG-v1",
            "config_schema_max": "HH-CONFIG-v1",
            "min_launcher_version": "1.0.0",
        },
        files,
    )


def release_record(*, version: str = "1.2.0") -> ReleaseRecord:
    manifest, files = package_manifest(version=version)
    raw = json.dumps(manifest, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return ReleaseRecord(
        release_id="release-1",
        version=version,
        manifest=manifest,
        manifest_raw=raw,
        package_sha256=hashlib.sha256(raw).hexdigest(),
        test_evidence_sha256="a" * 64,
    )


def target_release(*, version: str = "1.2.0") -> PendingRelease:
    release = release_record(version=version)
    context = GatewayReleaseContext(GATEWAY, NODE, "ED1-V1", "1.4.0", "HH-CONFIG-v1", "1.1.0")
    return PendingRelease("deployment-1", GATEWAY, NODE, release, context)


def hello_message(**overrides):
    value = {
        "node": NODE,
        "epoch": 3,
        "boot_nonce": "boot-nonce-1",
        "boot_id": "boot-1",
        "reported_revision": None,
        "reported_hash": None,
        "capabilities": {"app_slots": ["A", "B"]},
    }
    value.update(overrides)
    return value


def ack_message(**overrides):
    value = {
        "node": NODE,
        "epoch": 3,
        "seq": 1,
        "ack_seq": 1,
        "nonce": "boot-nonce-1",
        "boot_id": "boot-1",
        "version": "1.2.0",
        "package_sha256": release_record().package_sha256,
        "destination_slot": "B",
        "status": "HEALTHY",
        "local_health": "HEALTHY",
        "cloud_confirmation": None,
    }
    value.update(overrides)
    return value


class Vault:
    def __init__(self):
        self.calls = []

    def get_control_key(self, node):
        self.calls.append(node)
        return KEY


class Publisher:
    def __init__(self, result=True):
        self.result = result
        self.calls = []

    def publish(self, topic, payload, *, qos, retain):
        self.calls.append((topic, payload, qos, retain))
        return self.result


class GrantIssuer:
    def __init__(self):
        self.calls = []

    def issue(self, *, node, revision, payload_sha256):
        self.calls.append((node, revision, payload_sha256))
        return DownloadGrant("release-grant", NOW + timedelta(minutes=5))


class Repository:
    def __init__(self, *, target=None, ack=None, existing=None):
        self.state = ControlState(GATEWAY, NODE, 3, "boot-nonce-1", "boot-1", 1)
        self.target = target if target is not None else target_release()
        self.ack = ack or ReleaseAckResult(True, True, "ACK_ACCEPTED")
        self.existing = existing
        self.calls = []

    def register_hello(self, hello):
        self.calls.append(("hello", hello))
        return self.state

    def pending_release(self, node):
        self.calls.append(("pending", node))
        return self.target

    def reserve_release_offer(self, **kwargs):
        self.calls.append(("reserve", kwargs))
        return AppReleaseOfferReservation(
            deployment_id=kwargs["deployment_id"],
            gateway_id=kwargs["gateway_id"],
            node=kwargs["node"],
            control_epoch=kwargs["control_epoch"],
            nonce=kwargs["nonce"],
            seq=1,
            release_id=kwargs["release_id"],
            version=kwargs["version"],
            package_sha256=kwargs["package_sha256"],
            offer_id="offer-1" if self.existing else None,
            offer=self.existing,
        )

    def store_release_offer(self, reservation, offer):
        self.calls.append(("store", reservation, offer))
        return AppReleaseOfferReservation(
            deployment_id=reservation.deployment_id,
            gateway_id=reservation.gateway_id,
            node=reservation.node,
            control_epoch=reservation.control_epoch,
            nonce=reservation.nonce,
            seq=reservation.seq,
            release_id=reservation.release_id,
            version=reservation.version,
            package_sha256=reservation.package_sha256,
            offer_id="offer-1",
            offer=offer,
        )

    def store_release_grant(self, offer_id, token_hash, expires_at):
        self.calls.append(("grant", offer_id, token_hash, expires_at))

    def mark_release_offer_published(self, offer_id):
        self.calls.append(("published", offer_id))

    def mark_release_offer_failed(self, offer_id, reason_code):
        self.calls.append(("failed", offer_id, reason_code))

    def record_release_ack(self, ack):
        self.calls.append(("ack", ack))
        return self.ack


def test_package_manifest_matches_app_slots_bounds_and_rejects_protected_or_unknown_files():
    manifest, _ = package_manifest()
    assert validate_package_manifest(manifest)["schema"] == "HH-APP-PACKAGE-v1"
    with pytest.raises(AppReleaseError, match="PROTECTED_FILE_FORBIDDEN"):
        validate_package_manifest(
            {
                **manifest,
                "files": [{"path": "main.py", "size": 1, "sha256": "0" * 64}],
                "total_size": 1,
            }
        )
    with pytest.raises(AppReleaseError, match="INVALID_PACKAGE_MANIFEST_FIELDS"):
        validate_package_manifest({**manifest, "unexpected": True})
    with pytest.raises(AppReleaseError):
        validate_package_manifest(
            {
                **manifest,
                "files": [{"path": "application.py", "size": 1, "sha256": "A" * 64}],
                "total_size": 1,
            }
        )


def test_operator_loader_requires_fixed_private_artifact_directory_and_verifies_all_hashes(tmp_path):
    manifest, files = package_manifest()
    root = tmp_path / "release"
    root.mkdir(mode=0o700)
    files_root = root / "files"
    files_root.mkdir(mode=0o700)
    raw = json.dumps(manifest, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8")
    (root / "manifest.json").write_bytes(raw)
    (root / "manifest.json").chmod(0o600)
    (root / "test-evidence.sha256").write_text("a" * 64 + "\n")
    (root / "test-evidence.sha256").chmod(0o600)
    for path, payload in files.items():
        target = files_root / path
        target.write_bytes(payload)
        target.chmod(0o600)

    loaded = load_reviewed_release(root)
    assert loaded.version == "1.2.0"
    assert loaded.package_sha256 == hashlib.sha256(raw).hexdigest()
    assert loaded.files["application.py"] == files["application.py"]
    assert "release-grant" not in repr(loaded)

    (files_root / "application.py").write_bytes(b"tampered")
    (files_root / "application.py").chmod(0o600)
    with pytest.raises(AppReleaseError, match="PACKAGE_FILE_(SIZE|HASH)_MISMATCH"):
        load_reviewed_release(root)


def test_release_compatibility_is_explicit_and_fail_closed():
    release = release_record()
    valid = GatewayReleaseContext(GATEWAY, NODE, "ED1-V1", "1.4.0", "HH-CONFIG-v1", "1.1.0")
    assert validate_release_compatibility(release, valid) is None
    for changed in (
        {"hardware": "OTHER"},
        {"vendor_firmware": "3.0.0"},
        {"config_schema": "HH-CONFIG-v2"},
        {"launcher_version": "0.1.0"},
    ):
        context = GatewayReleaseContext(
            valid.gateway_id,
            valid.node,
            changed.get("hardware", valid.hardware),
            changed.get("vendor_firmware", valid.vendor_firmware),
            changed.get("config_schema", valid.config_schema),
            changed.get("launcher_version", valid.launcher_version),
        )
        with pytest.raises(AppReleaseError):
            validate_release_compatibility(release, context)


def test_release_offer_uses_distinct_kind_and_paths_and_verifies_with_host_control_contract():
    release = release_record()
    offer = build_release_offer(
        control_key=KEY,
        node=NODE,
        control_epoch=3,
        nonce="boot-nonce-1",
        seq=1,
        release=release,
    )
    assert offer.manifest_path == fixed_release_manifest_path(NODE, release.version)
    assert offer.manifest_path != f"/api/iot/control/v1/devices/{NODE}/configuration/1/payload"
    assert fixed_release_file_path(NODE, release.version, "application.py").endswith("/files/application.py")
    assert len(offer.raw) <= 4096
    assert AppReleaseOffer.from_raw(offer.raw, expected_node=NODE, expected_version="1.2.0") == offer
    verified = verify_control_envelope(
        offer.envelope(),
        control_key=KEY,
        expected_node=NODE,
        expected_epoch=3,
        current_nonce="boot-nonce-1",
        min_seq=1,
        expected_kind="APP_RELEASE",
    )
    assert verified.payload_sha256 == release.package_sha256
    wrapped = release_offer_with_grant(offer, DownloadGrant("release-grant", NOW + timedelta(minutes=5)))
    assert len(wrapped) <= 4096
    assert set(json.loads(wrapped)) == {"manifest", "download_grant"}


def test_app_release_service_publishes_pending_release_after_durable_offer_and_grant():
    repository = Repository()
    publisher = Publisher()
    vault = Vault()
    issuer = GrantIssuer()
    service = AppReleaseService(
        repository,
        key_vault=vault,
        publisher=publisher,
        download_grant_issuer=issuer,
    )
    result = service.handle_hello(control_topic(NODE, "hello"), hello_message())

    assert isinstance(result, AppHelloResult)
    assert result.published is True
    assert result.offer is not None and result.offer.envelope().kind == "APP_RELEASE"
    assert vault.calls == [NODE]
    assert issuer.calls == [(NODE, "1.2.0", release_record().package_sha256)]
    assert publisher.calls[0][0] == control_topic(NODE, "desired")
    assert publisher.calls[0][2:] == (1, False)
    persisted = next(call[2] for call in repository.calls if call[0] == "store")
    assert b"release-grant" not in persisted.raw
    assert any(call[0] == "published" for call in repository.calls)


def test_app_release_service_reuses_existing_offer_and_fails_closed_on_publisher_unknown_result():
    existing = build_release_offer(
        control_key=KEY,
        node=NODE,
        control_epoch=3,
        nonce="boot-nonce-1",
        seq=1,
        release=release_record(),
    )
    repository = Repository(existing=existing)
    service = AppReleaseService(
        repository,
        key_vault=Vault(),
        publisher=Publisher(result=None),
        download_grant_issuer=None,
    )
    result = service.handle_hello(control_topic(NODE, "hello"), hello_message())
    assert result.published is False and result.reason_code == "PUBLISH_FAILED"
    assert not any(call[0] == "store" for call in repository.calls)


def test_app_release_ack_parser_keeps_local_and_cloud_health_separate_and_service_returns_repository_decision(
):
    repository = Repository(ack=ReleaseAckResult(False, False, "ACK_PAYLOAD_MISMATCH"))
    service = AppReleaseService(repository, key_vault=Vault(), publisher=Publisher())
    result = service.handle_ack(control_topic(NODE, "ack"), ack_message(cloud_confirmation=False))
    assert result == ReleaseAckResult(False, False, "ACK_PAYLOAD_MISMATCH")
    assert repository.calls[-1][1].local_health == "HEALTHY"
    assert repository.calls[-1][1].cloud_confirmation is False
    with pytest.raises(AppReleaseError, match="HEALTHY_REQUIRES_LOCAL_HEALTH"):
        AppReleaseAck.from_mapping(ack_message(local_health="UNKNOWN"))
    with pytest.raises(ConfigDispatchError, match="ACK_TOPIC_REQUIRED"):
        service.handle_ack(control_topic(NODE, "hello"), ack_message())


@pytest.mark.parametrize("hardware,limit", [("ED1-V1", 131072), ("ED1-V2", 131072), ("ED2-V1", 262144),
                                            ("OTHER", 131072), (["ED2-V1"], 131072)])
def test_package_limit_by_model(hardware, limit):
    assert app_release.package_limit(hardware) == limit
    if type(hardware) is not str:
        return

    def sized(total):
        sizes = [65536] * (total // 65536) + [total % 65536]
        manifest, _ = package_manifest()
        manifest["target_hardware"] = hardware
        manifest["files"] = [
            {"path": f"part{index}.py", "size": size, "sha256": "0" * 64} for index, size in enumerate(sizes)
        ]
        manifest["total_size"] = total
        return manifest

    assert validate_package_manifest(sized(limit))["total_size"] == limit
    with pytest.raises(AppReleaseError):
        validate_package_manifest(sized(limit + 1))
    with pytest.raises(AppReleaseError, match="PACKAGE_TOTAL_TOO_LARGE"):
        validate_package_manifest(dict(sized(limit + 1), total_size=1))
