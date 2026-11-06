"""保留源站HK回执合同；仅合成Modbus帧和内存仓储，不发命令、不连接设备。"""

import hashlib
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from huahai_iot.sensor_address_maintenance import (
    PROFILES,
    AddressChangeRequest,
    AddressMaintenanceError,
    crc16,
    parse_result,
)
from huahai_iot.sensor_address_service import AddressControlService

REQUEST = AddressChangeRequest(
    "12478ebc-b614-49ed-af1f-b200534c5502",
    "rs485-1",
    "HK_TH_ID_000A_V1",
    1,
    4,
    1800000030000,
    True,
)


def frame(data):
    return (data + crc16(data)).hex()


def receipt(request=REQUEST, **changes):
    query, write, register = PROFILES[request.profile_id]
    query = request.old_address if query is None else query
    write = request.old_address if write is None else write
    return {
        "schema": "HH-ADDRESS-RESULT-v1",
        "node": "node-01",
        "epoch": 1,
        "nonce": "boot-nonce",
        "boot_id": "boot-id",
        "seq": 7,
        "request_id": request.request_id,
        "payload_sha256": hashlib.sha256(request.payload()).hexdigest(),
        "status": "UNCERTAIN",
        "write_attempted": True,
        "before_hex": frame(bytes((query, 3, 2, 0, request.old_address))),
        "write_echo_hex": frame(bytes((write, 6, register >> 8, register & 255, 0, request.new_address))),
        "after_hex": None,
        "probe_hex": None,
        "error_code": "ADDRESS_POWER_CYCLE_REQUIRED",
        "observed_at_ms": 1800000010000,
    } | changes


def parse(body, request=REQUEST):
    return parse_result(
        json.dumps(body).encode(),
        node="node-01",
        request=request,
        epoch=1,
        nonce="boot-nonce",
        boot_id="boot-id",
        seq=7,
        digest=hashlib.sha256(request.payload()).hexdigest(),
    )


@pytest.mark.parametrize("old,new", [(1, 4), (42, 247)])
def test_hk_verified_current_address_echo_is_preserved_as_uncertain(old, new):
    request = replace(REQUEST, old_address=old, new_address=new)
    body = receipt(request)
    assert PROFILES[request.profile_id] == (None, None, 0x000A)
    assert parse(body, request) == body
    assert body["status"] == "UNCERTAIN" and body["after_hex"] is body["probe_hex"] is None


@pytest.mark.parametrize(
    "profile",
    [
        "LD758C_ID_0064_V1",
        "LD764C_ID_0064_V1",
        "LD764C_ID_0064_V2",
        "SOIL5_ID_07D0_V1",
    ],
)
def test_other_profiles_cannot_claim_hk_power_cycle_even_with_valid_own_frames(profile):
    request = replace(REQUEST, profile_id=profile)
    with pytest.raises(AddressMaintenanceError, match="^ADDRESS_RESULT_INVALID$"):
        parse(receipt(request), request)


@pytest.mark.parametrize(
    "change",
    [
        {"status": "APPLIED"},
        {"status": "FAILED"},
        {"write_attempted": False},
        {"write_attempted": 1},
        {"before_hex": None},
        {"write_echo_hex": None},
        {"after_hex": frame(bytes((4, 3, 2, 0, 4)))},
        {"probe_hex": frame(bytes((4, 3, 2, 0, 4)))},
    ],
)
def test_power_cycle_requires_the_exact_uncertain_evidence_combination(change):
    with pytest.raises(AddressMaintenanceError, match="^ADDRESS_RESULT_INVALID$"):
        parse(receipt(**change))


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"before_hex": frame(bytes((250, 3, 2, 0, 1)))}, "ADDRESS_READBACK_INVALID"),
        ({"before_hex": frame(bytes((1, 3, 2, 0, 2)))}, "ADDRESS_READBACK_INVALID"),
        ({"write_echo_hex": frame(bytes((1, 6, 0, 0x000B, 0, 4)))}, "ADDRESS_ECHO_INVALID"),
        ({"write_echo_hex": frame(bytes((250, 6, 0, 0x000A, 0, 4)))}, "ADDRESS_ECHO_INVALID"),
        ({"write_echo_hex": frame(bytes((1, 6, 0, 0x000A, 0, 3)))}, "ADDRESS_ECHO_INVALID"),
        ({"write_echo_hex": "0106000a00040000"}, "ADDRESS_FRAME_CRC_INVALID"),
    ],
)
def test_power_cycle_still_checks_readback_exact_register_address_value_and_crc(change, reason):
    with pytest.raises(AddressMaintenanceError, match="^" + reason + "$"):
        parse(receipt(**change))


@pytest.mark.parametrize(
    "change",
    [
        {"payload_sha256": "0" * 64},
        {"seq": 8},
        {"node": "another-node"},
        {"boot_id": "another-boot"},
        {"request_id": "12478ebc-b614-49ed-af1f-b200534c5503"},
    ],
)
def test_power_cycle_does_not_bypass_request_and_session_correlation(change):
    with pytest.raises(AddressMaintenanceError, match="^ADDRESS_RESULT_INVALID$"):
        parse(receipt(**change))


def test_hk_other_uncertain_errors_keep_existing_generic_contract():
    body = receipt(error_code="READBACK_TIMEOUT", write_echo_hex=None)
    assert parse(body) == body


def test_hk_applied_still_requires_full_readback_and_no_error():
    body = receipt(
        status="APPLIED",
        error_code=None,
        after_hex=frame(bytes((4, 3, 2, 0, 4))),
        probe_hex=frame(bytes((4, 3, 2, 0, 4))),
    )
    assert parse(body)["status"] == "APPLIED"
    with pytest.raises(AddressMaintenanceError, match="^ADDRESS_RESULT_INVALID$"):
        parse(body | {"after_hex": None})


def test_service_records_uncertain_receipt_without_dispatch_or_automatic_retry():
    recorded = []

    def for_result(request_id, node):
        assert (request_id, node) == (REQUEST.request_id, "node-01")
        return REQUEST.__dict__ | {
            "epoch": 1,
            "nonce": "boot-nonce",
            "boot_id": "boot-id",
            "seq": 7,
            "payload_hash": hashlib.sha256(REQUEST.payload()).hexdigest(),
        }

    def record(body):
        recorded.append(body)
        return True

    def no_dispatch(*args, **kwargs):
        pytest.fail("接收专项回执不得发命令或读取派发凭据")

    service = AddressControlService(
        SimpleNamespace(for_result=for_result, record=record),
        SimpleNamespace(get_control_key=no_dispatch),
        SimpleNamespace(publish=no_dispatch),
    )
    body = receipt()
    assert service.handle_result("huahai/control/v1/devices/node-01/diagnostic", json.dumps(body).encode())
    assert recorded == [body] and recorded[0]["status"] == "UNCERTAIN"
    with pytest.raises(AddressMaintenanceError, match="^ADDRESS_RESULT_INVALID$"):
        service.handle_result(
            "huahai/control/v1/devices/node-01/diagnostic", json.dumps(receipt(write_echo_hex=None)).encode()
        )
    assert recorded == [body]
