import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import mqtt_certificate_broker as broker
import mqtt_image_identity as identity_module
from mqtt_certificate_broker import AMD64_IMAGE_ID, ARM64_IMAGE_ID, IMAGE, BrokerTLSOperations  # noqa: E402
from mqtt_certificate_rotation import RotationError  # noqa: E402


@pytest.mark.parametrize("bad", ["image", "image-id", "label", "user", "mount-source", "writable"])
def test_wrong_container_never_receives_start_or_signal(tmp_path, bad):
    ops = BrokerTLSOperations(
        "huahai-mqtt-test", tmp_path, tmp_path / "ca", "localhost", "localhost", 1, 501, 20
    )
    info = {
        "id": "c" * 64,
        "image": IMAGE,
        "image_id": ARM64_IMAGE_ID,
        "labels": {"com.huahai.service": "mqtt-broker"},
        "user": "501:20",
        "mounts": [{"Type": "bind", "Destination": "/mosquitto/certs", "Source": str(tmp_path), "RW": False}],
        "running": True,
    }
    if bad == "image":
        info["image"] = "postgres:16"
    elif bad == "image-id":
        info["image_id"] = "sha256:" + "0" * 64
    elif bad == "label":
        info["labels"] = {}
    elif bad == "user":
        info["user"] = "root"
    elif bad == "mount-source":
        info["mounts"][0]["Source"] = "/other"
    else:
        info["mounts"][0]["RW"] = True
    calls = []

    def docker(*args):
        calls.append(args[0])
        return json.dumps(info)

    ops._docker = docker
    with pytest.raises(RotationError, match="IDENTITY_OR_MOUNT"):
        ops.reload()
    assert calls == ["inspect"]


def test_unrelated_container_name_refused(tmp_path):
    with pytest.raises(RotationError, match="UNEXPECTED_BROKER_NAME"):
        BrokerTLSOperations("postgres", tmp_path, tmp_path / "ca", "localhost", "localhost", 1, 501, 20)


def test_root_broker_refused(tmp_path):
    with pytest.raises(RotationError, match="NON_ROOT_BROKER_REQUIRED"):
        BrokerTLSOperations("huahai-mqtt-test", tmp_path, tmp_path / "ca", "localhost", "localhost", 1, 0, 0)


def test_offline_amd64_requires_both_requested_and_actual_pinned_identity(tmp_path):
    ops = BrokerTLSOperations(
        "huahai-mqtt-test", tmp_path, tmp_path / "ca", "localhost", "localhost", 1, 501, 20
    )
    info = {
        "id": "c" * 64,
        "image": AMD64_IMAGE_ID,
        "image_id": AMD64_IMAGE_ID,
        "labels": {"com.huahai.service": "mqtt-broker"},
        "user": "501:20",
        "mounts": [{"Type": "bind", "Destination": "/mosquitto/certs", "Source": str(tmp_path), "RW": False}],
        "running": True,
    }
    ops._docker = lambda *_: json.dumps(info)
    assert ops._inspect()["image_id"] == AMD64_IMAGE_ID
    info["image_id"] = ARM64_IMAGE_ID
    with pytest.raises(RotationError, match="IDENTITY_OR_MOUNT"):
        ops._inspect()


def manifest_case(tmp_path, monkeypatch):
    ops = BrokerTLSOperations(
        "huahai-mqtt-test", tmp_path, tmp_path / "ca", "localhost", "localhost", 1, 501, 20
    )
    info = {
        "id": "c" * 64,
        "image": broker.MANIFEST_IMAGE_ID,
        "image_id": broker.MANIFEST_IMAGE_ID,
        "labels": {"com.huahai.service": "mqtt-broker"},
        "user": "501:20",
        "mounts": [{"Type": "bind", "Destination": broker.MOUNT, "Source": str(tmp_path), "RW": False}],
        "running": True,
    }
    image = {
        "Id": broker.MANIFEST_IMAGE_ID,
        "Architecture": "amd64",
        "Os": "linux",
        "RootFS": {"Type": "layers", "Layers": identity_module.LAYER_IDS.copy()},
        "Descriptor": {
            "digest": broker.MANIFEST_IMAGE_ID,
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
        },
    }
    calls = []
    checks = []

    def docker(*args):
        calls.append(args)
        return json.dumps(image if args[0] == "image" else info)

    ops._docker = docker
    monkeypatch.setattr(broker, "_identity_module", lambda: identity_module)
    monkeypatch.setattr(broker, "_trusted_regular", lambda p: None)
    monkeypatch.setattr(identity_module, "validate_archive", lambda path: checks.append(path))
    return ops, info, image, calls, checks


def test_manifest_requires_archive_and_image_chain(tmp_path, monkeypatch):
    ops, info, image, calls, checks = manifest_case(tmp_path, monkeypatch)
    assert ops._inspect()["id"] == "c" * 64
    assert checks == [broker.ARCHIVE]
    assert calls[-1][0:2] == ("image", "inspect")
    assert calls[-1][-1] == broker.MANIFEST_IMAGE_ID


@pytest.mark.parametrize(
    "bad",
    [
        "archive",
        "architecture",
        "layers",
        "descriptor",
        "config_reference",
        "mount_type",
        "duplicate_mount",
        "short_id",
    ],
)
def test_manifest_negative_guards(tmp_path, monkeypatch, bad):
    ops, info, image, calls, checks = manifest_case(tmp_path, monkeypatch)
    if bad == "archive":
        monkeypatch.setattr(
            identity_module, "validate_archive", lambda path: (_ for _ in ()).throw(ValueError("BAD"))
        )
    elif bad == "architecture":
        image["Architecture"] = "arm64"
    elif bad == "layers":
        image["RootFS"]["Layers"].reverse()
    elif bad == "descriptor":
        image["Descriptor"]["digest"] = "sha256:" + "0" * 64
    elif bad == "config_reference":
        info["image"] = broker.AMD64_IMAGE_ID
    elif bad == "mount_type":
        info["mounts"][0]["Type"] = "volume"
    elif bad == "duplicate_mount":
        info["mounts"].append(info["mounts"][0].copy())
    else:
        info["id"] = "c" * 12
    with pytest.raises(RotationError):
        ops.stop()
    assert not any(x[0] == "stop" for x in calls)


def test_pinned_stop_survives_missing_archive_and_uses_complete_id(tmp_path, monkeypatch):
    ops, info, image, calls, checks = manifest_case(tmp_path, monkeypatch)
    ops._inspect()
    monkeypatch.setattr(
        identity_module, "validate_archive", lambda path: (_ for _ in ()).throw(FileNotFoundError())
    )
    ops.stop()
    assert calls[-1] == ("stop", "--time", "10", "c" * 64)
    assert calls[-2][-1] == "c" * 64
    other = BrokerTLSOperations(
        "huahai-mqtt-test", tmp_path, tmp_path / "ca", "localhost", "localhost", 1, 501, 20
    )
    other._docker = ops._docker
    count = len(calls)
    with pytest.raises(RotationError):
        other.stop()
    assert not any(c[0] == "stop" for c in calls[count:])


def test_container_replacement_never_signalled(tmp_path, monkeypatch):
    ops, info, image, calls, checks = manifest_case(tmp_path, monkeypatch)
    ops._inspect()
    info["id"] = "d" * 64
    with pytest.raises(RotationError):
        ops.stop()
    assert not any(c[0] == "stop" for c in calls)


def test_root_symlink_refused(tmp_path):
    (tmp_path / "alias").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(RotationError, match="UNSAFE_CERTIFICATE_ROOT"):
        BrokerTLSOperations(
            "huahai-mqtt-test", tmp_path / "alias", tmp_path / "ca", "localhost", "localhost", 1, 501, 20
        )


def test_identity_source_hash_before_execution(tmp_path, monkeypatch):
    monkeypatch.setattr(broker, "__file__", str(tmp_path / "mqtt_certificate_broker.py"))
    monkeypatch.setattr(broker, "_trusted_regular", lambda p: None)
    (tmp_path / "mqtt_image_identity.py").write_text('raise RuntimeError("MUST_NOT_EXECUTE")')
    with pytest.raises(RotationError, match="MODULE_MISMATCH"):
        broker._identity_module()


@pytest.mark.parametrize("running", [False, True])
def test_rotation_start_and_signal_always_use_pinned_full_id(tmp_path, monkeypatch, running):
    ops, info, image, calls, checks = manifest_case(tmp_path, monkeypatch)
    info["running"] = running
    target = "generations/" + "a" * 64
    generation = tmp_path / target
    generation.mkdir(parents=True)
    (generation / "fullchain.pem").write_bytes(b"cert")
    (tmp_path / "current").symlink_to(target)
    digest = hashlib.sha256(b"cert").hexdigest()
    original = ops._docker

    def docker(*args):
        if args[0] != "exec":
            return original(*args)
        calls.append(args)
        if args[2] == "readlink":
            return target
        if args[2] == "sha256sum":
            return digest + "  fullchain.pem"
        return ""

    ops._docker = docker
    ops.reload()
    assert calls[-1] == (("kill", "--signal", "HUP", "c" * 64) if running else ("start", "c" * 64))
    assert all(c[1] == "c" * 64 for c in calls if c[0] == "exec")
