import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from mqtt_certificate_broker import AMD64_IMAGE_ID, ARM64_IMAGE_ID, IMAGE, BrokerTLSOperations  # noqa: E402
from mqtt_certificate_rotation import RotationError  # noqa: E402


@pytest.mark.parametrize("bad", ["image", "image-id", "label", "user", "mount-source", "writable"])
def test_wrong_container_never_receives_start_or_signal(tmp_path, bad):
    ops = BrokerTLSOperations(
        "huahai-mqtt-test", tmp_path, tmp_path / "ca", "localhost", "localhost", 1, 501, 20
    )
    info = {
        "image": IMAGE,
        "image_id": ARM64_IMAGE_ID,
        "labels": {"com.huahai.service": "mqtt-broker"},
        "user": "501:20",
        "mounts": [{"Destination": "/mosquitto/certs", "Source": str(tmp_path), "RW": False}],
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
        "image": AMD64_IMAGE_ID,
        "image_id": AMD64_IMAGE_ID,
        "labels": {"com.huahai.service": "mqtt-broker"},
        "user": "501:20",
        "mounts": [{"Destination": "/mosquitto/certs", "Source": str(tmp_path), "RW": False}],
        "running": True,
    }
    ops._docker = lambda *_: json.dumps(info)
    assert ops._inspect()["image_id"] == AMD64_IMAGE_ID
    info["image_id"] = ARM64_IMAGE_ID
    with pytest.raises(RotationError, match="IDENTITY_OR_MOUNT"):
        ops._inspect()
