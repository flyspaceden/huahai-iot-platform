"""Address change proof is accepted only for a fixed reviewed Modbus rule."""

import hashlib
import json

import pytest

from huahai_iot.sensor_address_maintenance import (
    AddressChangeRequest,
    AddressMaintenanceError,
    crc16,
    parse_result,
    signed_message,
)

KEY = b"0123456789abcdef0123456789abcdef"
REQUEST = AddressChangeRequest(
    request_id="12478ebc-b614-49ed-af1f-b200534c5502",
    bus_id="rs485-1",
    profile_id="LD758C_ID_0064_V1",
    old_address=1,
    new_address=3,
    expires_at_ms=1800000030000,
    isolation_confirmed=True,
)


def _frame(body):
    return (body + crc16(body)).hex()


def _result(**changes):
    value = {
        "schema": "HH-ADDRESS-RESULT-v1",
        "node": "node-01",
        "epoch": 1,
        "nonce": "boot-1",
        "boot_id": "boot-id-1",
        "seq": 7,
        "request_id": REQUEST.request_id,
        "payload_sha256": hashlib.sha256(REQUEST.payload()).hexdigest(),
        "status": "APPLIED",
        "before_hex": "fa030200019c50",
        "write_echo_hex": "fa06006400039d9f",
        "after_hex": "fa030200031d91",
        "probe_hex": _frame(bytes.fromhex("030302011e")),
        "write_attempted": True,
        "error_code": None,
        "observed_at_ms": 1800000010000,
    }
    value.update(changes)
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _parse(raw):
    return parse_result(
        raw,
        node="node-01",
        request=REQUEST,
        epoch=1,
        nonce="boot-1",
        boot_id="boot-id-1",
        seq=7,
        digest=hashlib.sha256(REQUEST.payload()).hexdigest(),
    )


def test_hk_power_cycle_pending_requires_exact_old_read_and_write_echo():
    from dataclasses import replace

    request = replace(REQUEST, profile_id="HK_TH_ID_000A_V1", new_address=4)
    changes = {
        "status": "UNCERTAIN", "error_code": "ADDRESS_POWER_CYCLE_REQUIRED",
        "before_hex": _frame(bytes.fromhex("0103020001")),
        "write_echo_hex": _frame(bytes.fromhex("0106000a0004")),
        "after_hex": None, "probe_hex": None,
        "payload_sha256": hashlib.sha256(request.payload()).hexdigest(),
    }

    def parse(**overrides):
        return parse_result(
            _result(**(changes | overrides)), node="node-01", request=request,
            epoch=1, nonce="boot-1", boot_id="boot-id-1", seq=7,
            digest=hashlib.sha256(request.payload()).hexdigest(),
        )

    assert parse()["status"] == "UNCERTAIN"
    for extra in ({"before_hex": None}, {"write_echo_hex": None}, {"status": "APPLIED"},
                  {"write_attempted": False}, {"probe_hex": _frame(bytes.fromhex("040302011e"))}):
        with pytest.raises(AddressMaintenanceError):
            parse(**extra)
    with pytest.raises(AddressMaintenanceError, match="ADDRESS_ECHO_INVALID"):
        parse(write_echo_hex=_frame(bytes.fromhex("010601000004")))


def test_other_profiles_cannot_claim_hk_power_cycle_pending():
    with pytest.raises(AddressMaintenanceError, match="ADDRESS_RESULT_INVALID"):
        _parse(_result(status="UNCERTAIN", error_code="ADDRESS_POWER_CYCLE_REQUIRED",
                       after_hex=None, probe_hex=None))


def test_reviewed_profile_payload_is_exact_and_signed():
    raw = signed_message(request=REQUEST, node="node-01", epoch=1, nonce="boot-1", seq=7, key=KEY)
    body = json.loads(raw)
    assert body["schema"] == "HH-ADDRESS-DESIRED-v1"
    assert body["envelope"]["kind"] == "ADDRESS_CHANGE"
    assert json.loads(body["payload"])["profile_id"] == "LD758C_ID_0064_V1"
    with pytest.raises(AddressMaintenanceError, match="ADDRESS_PROFILE_UNSUPPORTED"):
        AddressChangeRequest(**{**REQUEST.__dict__, "profile_id": "ARBITRARY_REGISTER_WRITE"})
    with pytest.raises(AddressMaintenanceError, match="ADDRESS_ISOLATION_REQUIRED"):
        AddressChangeRequest(**{**REQUEST.__dict__, "isolation_confirmed": False})


def test_applied_requires_old_read_exact_echo_new_read_and_probe():
    assert _parse(_result())["status"] == "APPLIED"
    for changed in (
        {"before_hex": None},
        {"write_echo_hex": None},
        {"after_hex": None},
        {"probe_hex": None},
        {"after_hex": "fa030200019c50"},
        {"write_echo_hex": "fa06006400029d9f"},
        {"payload_sha256": "0" * 64},
        {"write_attempted": False},
        {"epoch": True},
        {"seq": True},
    ):
        with pytest.raises(AddressMaintenanceError):
            _parse(_result(**changed))


def test_uncertain_write_cannot_be_reported_as_safe_failure():
    uncertain = _result(
        status="UNCERTAIN", write_echo_hex=None, after_hex=None, probe_hex=None, error_code="READBACK_TIMEOUT"
    )
    assert _parse(uncertain)["status"] == "UNCERTAIN"
    with pytest.raises(AddressMaintenanceError):
        _parse(
            _result(
                status="FAILED",
                write_echo_hex=None,
                after_hex=None,
                probe_hex=None,
                error_code="READBACK_TIMEOUT",
            )
        )


def test_ld764c_v2_proof_requires_current_then_new_slave_address():
    request = AddressChangeRequest(
        request_id=REQUEST.request_id, bus_id="rs485-1", profile_id="LD764C_ID_0064_V2",
        old_address=1, new_address=2, expires_at_ms=REQUEST.expires_at_ms,
        isolation_confirmed=True,
    )
    body = json.loads(_result())
    body["payload_sha256"] = hashlib.sha256(request.payload()).hexdigest()
    body["before_hex"] = _frame(bytes.fromhex("0103020001"))
    body["write_echo_hex"] = _frame(bytes.fromhex("010600640002"))
    body["after_hex"] = _frame(bytes.fromhex("0203020002"))
    body["probe_hex"] = _frame(bytes.fromhex("0203020002"))

    def parse(value):
        return parse_result(json.dumps(value).encode(), node="node-01", request=request,
                            epoch=1, nonce="boot-1", boot_id="boot-id-1", seq=7,
                            digest=body["payload_sha256"])

    assert parse(body)["status"] == "APPLIED"
    with pytest.raises(AddressMaintenanceError, match="ADDRESS_READBACK_INVALID"):
        parse({**body, "before_hex": _frame(bytes.fromhex("fa03020001"))})
