"""调球机指令：签名下发、严格解析盒子回报、和试读回报分开处理。"""

import hashlib
import json
from types import SimpleNamespace

import pytest

from huahai_iot.camera_ptz_control import CameraPtzError, PtzRequest, parse_result, signed_message
from huahai_iot.camera_ptz_service import CameraPtzControlService
from huahai_iot.config_control import verify_control_envelope
from huahai_iot.config_control_service import ControlHandler

KEY = b"0123456789abcdef0123456789abcdef"  # 测试用假钥匙
NODE = "test-node-01"
RID = "12478ebc-b614-49ed-af1f-b200534c5502"
STEP = PtzRequest(
    request_id=RID, camera_no=3, preset_no=2, action="STEP",
    direction="LEFT", step="SMALL", expires_at_ms=1797746700000,
)  # fmt: skip
DIGEST = hashlib.sha256(STEP.payload()).hexdigest()


def test_payload_is_canonical_and_signed():
    assert STEP.payload() == (
        b'{"action":"STEP","camera_no":3,"direction":"LEFT","expires_at_ms":1797746700000,'
        b'"preset_no":2,"request_id":"' + RID.encode() + b'","step":"SMALL"}'
    )
    raw = signed_message(request=STEP, node=NODE, epoch=1, nonce="nonce-1", seq=7, key=KEY)
    message = json.loads(raw)
    assert message["schema"] == "HH-CAMERA-PTZ-DESIRED-v1"
    assert message["envelope"]["kind"] == "CAMERA_PTZ"
    assert message["payload"].encode() == STEP.payload()
    verify_control_envelope(
        message["envelope"], control_key=KEY, expected_node=NODE, expected_epoch=1,
        current_nonce="nonce-1", min_seq=7, expected_kind="CAMERA_PTZ", payload=STEP.payload(),
    )  # fmt: skip
    goto = PtzRequest(RID, 3, 2, "GOTO", None, None, 1797746700000)
    assert b'"direction":null' in goto.payload() and b'"step":null' in goto.payload()


def test_request_rejects_bad_shapes():
    base = dict(request_id=RID, camera_no=3, preset_no=2, action="GOTO", direction=None, step=None,
                expires_at_ms=1797746700000)  # fmt: skip
    for change, reason in (
        ({"direction": "LEFT"}, "CAMERA_PTZ_DIRECTION_INVALID"),
        ({"action": "STEP", "direction": "LEFT"}, "CAMERA_PTZ_STEP_INVALID"),
        ({"camera_no": 5}, "CAMERA_PTZ_CAMERA_INVALID"),
        ({"preset_no": 0}, "CAMERA_PTZ_PRESET_INVALID"),
        ({"action": "RESET"}, "CAMERA_PTZ_ACTION_INVALID"),
    ):
        with pytest.raises(CameraPtzError) as caught:
            PtzRequest(**{**base, **change})
        assert caught.value.reason_code == reason


def result(request=STEP, **changes):
    body = {
        "schema": "HH-CAMERA-PTZ-RESULT-v1", "node": NODE, "epoch": 1, "nonce": "nonce-1",
        "boot_id": "boot-1", "seq": 7, "request_id": request.request_id,
        "payload_sha256": hashlib.sha256(request.payload()).hexdigest(), "status": "OK",
        "error_code": None, "pan_deg": 245.5, "tilt_deg": -3, "zoom": 4.2,
        "observed_at_ms": 1797746650000,
    }  # fmt: skip
    body.update(changes)
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode()


def parse(raw, request=STEP):
    return parse_result(
        raw, node=NODE, request=request, epoch=1, nonce="nonce-1", seq=7,
        digest=hashlib.sha256(request.payload()).hexdigest(),
    )  # fmt: skip


def test_result_parse_strict():
    assert parse(result())["pan_deg"] == pytest.approx(245.5)
    extra = json.loads(result())
    extra["note"] = "x"
    missing = json.loads(result())
    del missing["zoom"]
    for bad in (
        json.dumps(extra).encode(),
        json.dumps(missing).encode(),
        result(seq=8),
        result(pan_deg=None),
        result(status="FAILED", error_code="bad code"),
        result(status="OK", error_code="PTZ_REJECTED"),
        result(boot_id="boot 1"),
        b"x" * 2049,
        result().replace(b'"pan_deg":245.5', b'"pan_deg":1E-20000'),  # 库里存不下，不能让服务退出
    ):
        with pytest.raises(CameraPtzError):
            parse(bad)
    end = PtzRequest(RID, 3, 2, "END", None, None, 1797746700000)
    assert parse(result(end, pan_deg=None, tilt_deg=None, zoom=None), end)["status"] == "OK"
    failed = parse(result(status="FAILED", error_code="BUSY_ROUND", pan_deg=None, tilt_deg=None, zoom=None))
    assert failed["error_code"] == "BUSY_ROUND"


def test_handler_routes_ptz_results_apart_from_diagnostic():
    calls = []

    class Service:
        def __init__(self, name):
            self.name = name

        def handle_result(self, topic, raw):
            calls.append((self.name, topic))
            return True

    handler = ControlHandler(
        object(), diagnostic_service=Service("diagnostic"), address_service=Service("address"),
        camera_ptz_service=Service("ptz"),
    )  # fmt: skip
    topic = f"huahai/control/v1/devices/{NODE}/diagnostic"

    def send(schema):
        handler.process(SimpleNamespace(
            topic=topic, qos=1, retain=False, payload=json.dumps({"schema": schema}).encode()
        ))  # fmt: skip

    send("HH-CAMERA-PTZ-RESULT-v1")
    send("HH-ADDRESS-RESULT-v1")
    send("HH-DIAGNOSTIC-RESULT-v1")
    assert [name for name, _ in calls] == ["ptz", "address", "diagnostic"]
    # 没开调球机：回报不能落到试读服务里
    calls.clear()
    ControlHandler(object(), diagnostic_service=Service("diagnostic")).process(SimpleNamespace(
        topic=topic, qos=1, retain=False, payload=json.dumps({"schema": "HH-CAMERA-PTZ-RESULT-v1"}).encode()
    ))  # fmt: skip
    assert calls == []


def test_publish_failure_marks_failed():
    class Repo:
        marks = []

        def claim(self):
            return {**json.loads(STEP.payload()), "node": NODE, "epoch": 1, "nonce": "nonce-1",
                    "boot_id": "boot-1", "seq": 7}  # fmt: skip

        def mark(self, *args):
            self.marks.append(args)
            return True

    class Vault:
        def get_control_key(self, node):
            return KEY

    class Publisher:
        def publish(self, topic, raw, *, qos, retain):
            return False

    repo = Repo()
    assert CameraPtzControlService(repo, Vault(), Publisher()).dispatch_one() is False
    assert repo.marks == [
        (RID, 7, DIGEST, "SENT"),
        (RID, 7, DIGEST, "FAILED", "CAMERA_PTZ_DISPATCH_FAILED"),
    ]
