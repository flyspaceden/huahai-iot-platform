"""The server never retries a possibly executed hardware write."""

import hashlib
import json

import pytest

from huahai_iot.sensor_address_maintenance import AddressChangeRequest, AddressMaintenanceError, crc16
from huahai_iot.sensor_address_service import AddressControlService

KEY = b"0123456789abcdef0123456789abcdef"
REQUEST_ID = "12478ebc-b614-49ed-af1f-b200534c5502"
NODE = "node-01"
TOPIC = "huahai/control/v1/devices/node-01/diagnostic"
JOB = {
    "request_id": REQUEST_ID, "node": NODE, "bus_id": "rs485-1",
    "profile_id": "LD758C_ID_0064_V1", "old_address": 1, "new_address": 3,
    "isolation_confirmed": True, "epoch": 1, "nonce": "nonce-1",
    "boot_id": "boot-1", "seq": 7, "expires_at_ms": 1800000030000,
}


class Repo:
    def __init__(self):
        self.marks = []
        self.recorded = []

    def claim(self):
        return JOB

    def mark(self, *args):
        self.marks.append(args)

    def for_result(self, request_id, node):
        assert (request_id, node) == (REQUEST_ID, NODE)
        request = AddressChangeRequest(
            REQUEST_ID, "rs485-1", "LD758C_ID_0064_V1", 1, 3, JOB["expires_at_ms"], True,
        )
        return {**JOB, "payload_hash": hashlib.sha256(request.payload()).hexdigest()}

    def record(self, body):
        self.recorded.append(body)
        return True


class Vault:
    def get_control_key(self, node):
        assert node == NODE
        return KEY


class Publisher:
    def __init__(self, fail=False):
        self.fail = fail
        self.sent = []

    def publish(self, topic, raw, *, qos, retain):
        self.sent.append((topic, json.loads(raw), qos, retain))
        if self.fail:
            raise OSError("unconfirmed")
        return True


def _result():
    request = AddressChangeRequest(REQUEST_ID, "rs485-1", "LD758C_ID_0064_V1", 1, 3,
                                   JOB["expires_at_ms"], True)
    probe = bytes.fromhex("030302011e")
    return {
        "schema": "HH-ADDRESS-RESULT-v1", "node": NODE, "epoch": 1,
        "nonce": "nonce-1", "boot_id": "boot-1", "seq": 7,
        "request_id": REQUEST_ID, "payload_sha256": hashlib.sha256(request.payload()).hexdigest(),
        "status": "APPLIED", "before_hex": "fa030200019c50",
        "write_echo_hex": "fa06006400039d9f", "after_hex": "fa030200031d91",
        "probe_hex": (probe + crc16(probe)).hex(), "write_attempted": True,
        "error_code": None, "observed_at_ms": 1800000010000,
    }


def test_dispatch_is_one_shot_signed_and_marks_sent_before_publish():
    repo, publisher = Repo(), Publisher()
    service = AddressControlService(repo, Vault(), publisher)
    assert service.dispatch_one() is True
    assert repo.marks[0][3] == "SENT"
    topic, message, qos, retain = publisher.sent[0]
    assert topic.endswith("/desired") and (qos, retain) == (1, False)
    assert message["envelope"]["kind"] == "ADDRESS_CHANGE"
    assert json.loads(message["payload"])["profile_id"] == "LD758C_ID_0064_V1"


def test_unconfirmed_publish_is_uncertain_not_retryable_failure():
    repo = Repo()
    service = AddressControlService(repo, Vault(), Publisher(fail=True))
    assert service.dispatch_one() is False
    assert [row[3] for row in repo.marks] == ["SENT", "UNCERTAIN"]


def test_device_result_requires_correlated_crc_proof():
    repo = Repo()
    service = AddressControlService(repo, Vault(), Publisher())
    assert service.handle_result(TOPIC, json.dumps(_result()).encode()) is True
    assert repo.recorded[0]["status"] == "APPLIED"
    forged = _result()
    forged["after_hex"] = "fa030200019c50"
    with pytest.raises(AddressMaintenanceError):
        service.handle_result(TOPIC, json.dumps(forged).encode())
    assert len(repo.recorded) == 1
