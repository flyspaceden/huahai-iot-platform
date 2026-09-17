"""Unit tests for the pure, bounded control-envelope contract."""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import replace

import pytest

from huahai_iot import config_control as module

KEY = b"0123456789abcdef0123456789abcdef"
RFC_SHORT_KEY = b"Jefe"
NODE = "node-01"
EPOCH = 7
NONCE = "nonce-abc"
SEQ = 42
PAYLOAD = b"raw-config"
PAYLOAD_HASH = hashlib.sha256(PAYLOAD).hexdigest()


def signed_envelope(**overrides):
    values = {
        "control_key": KEY,
        "node": NODE,
        "epoch": EPOCH,
        "nonce": NONCE,
        "seq": SEQ,
        "kind": "CONFIG",
        "payload": PAYLOAD,
    }
    values.update(overrides)
    return module.sign_control_envelope(**values)


def verify(envelope, **overrides):
    values = {
        "control_key": KEY,
        "expected_node": NODE,
        "expected_epoch": EPOCH,
        "current_nonce": NONCE,
        "min_seq": SEQ,
        "expected_kind": "CONFIG",
    }
    values.update(overrides)
    return module.verify_control_envelope(envelope, **values)


def test_standard_hmac_vector_and_exact_signing_bytes():
    envelope = signed_envelope()
    expected_bytes = (
        b"HHCTRL1\nnode-01\n7\nnonce-abc\n42\nCONFIG\n"
        b"f43becbb3020bab2c1a1ded3ced348c8304476922e0d688412a8966f03a1934f"
    )
    expected_signature = "e57685feaac3f90ea7f1dde8f3a5abcf3bc62ee413d1d62fcc3078ffac226afe"

    assert module.canonical_signing_bytes(
        node=NODE,
        epoch=EPOCH,
        nonce=NONCE,
        seq=SEQ,
        kind="CONFIG",
        payload_sha256=PAYLOAD_HASH,
    ) == expected_bytes
    assert envelope.signing_bytes() == expected_bytes
    assert envelope.signature == expected_signature
    assert envelope.to_mapping() == {
        "node": NODE,
        "epoch": EPOCH,
        "nonce": NONCE,
        "seq": SEQ,
        "kind": "CONFIG",
        "payload_sha256": PAYLOAD_HASH,
        "signature": expected_signature,
    }
    assert verify(envelope) is envelope


def test_rfc4231_short_key_vector_is_only_a_raw_hmac_primitive_check():
    # RFC 4231 test case 2 validates the standard primitive independently;
    # the production envelope API rejects this 4-byte key.
    assert (
        hmac.new(RFC_SHORT_KEY, b"what do ya want for nothing?", hashlib.sha256).hexdigest()
        == "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843"
    )
    with pytest.raises(module.ControlEnvelopeError, match="CONTROL_KEY_TOO_SHORT"):
        signed_envelope(control_key=RFC_SHORT_KEY)


def test_app_release_kind_is_an_allowed_separate_purpose():
    envelope = signed_envelope(kind="APP_RELEASE")
    assert envelope.kind == "APP_RELEASE"
    assert verify(envelope, expected_kind="APP_RELEASE") is envelope


def test_validly_signed_cross_purpose_envelope_is_rejected():
    envelope = signed_envelope(kind="APP_RELEASE")

    with pytest.raises(module.ControlEnvelopeError, match="KIND_MISMATCH"):
        verify(envelope, expected_kind="CONFIG")


@pytest.mark.parametrize(
    ("field", "value", "context"),
    [
        ("node", "node-02", {"expected_node": "node-02"}),
        ("epoch", 8, {"expected_epoch": 8}),
        ("nonce", "nonce-other", {"current_nonce": "nonce-other"}),
        ("seq", 43, {"min_seq": 43}),
        ("kind", "APP_RELEASE", {"expected_kind": "APP_RELEASE"}),
        ("payload_sha256", hashlib.sha256(b"other").hexdigest(), {}),
    ],
)
def test_altering_each_signed_field_invalidates_signature(field, value, context):
    envelope = signed_envelope()
    altered = replace(envelope, **{field: value})

    with pytest.raises(module.ControlEnvelopeError, match="INVALID_SIGNATURE"):
        verify(altered, **context)


def test_altering_signature_is_rejected():
    envelope = signed_envelope()
    altered = replace(
        envelope,
        signature=("0" if envelope.signature[0] != "0" else "1") + envelope.signature[1:],
    )

    with pytest.raises(module.ControlEnvelopeError, match="INVALID_SIGNATURE"):
        verify(altered)


def test_wrong_target_with_valid_signature_is_rejected_before_application():
    envelope = signed_envelope(node="node-other")

    with pytest.raises(module.ControlEnvelopeError, match="NODE_MISMATCH"):
        verify(envelope)


def test_wrong_epoch_with_valid_signature_is_rejected():
    envelope = signed_envelope(epoch=EPOCH + 1)

    with pytest.raises(module.ControlEnvelopeError, match="EPOCH_MISMATCH"):
        verify(envelope)


def test_stale_sequence_is_rejected():
    envelope = signed_envelope(seq=5)

    with pytest.raises(module.ControlEnvelopeError, match="SEQ_REPLAY"):
        verify(envelope, min_seq=6)


def test_wrong_handshake_nonce_with_valid_signature_is_rejected():
    envelope = signed_envelope(nonce="new-handshake")

    with pytest.raises(module.ControlEnvelopeError, match="NONCE_MISMATCH"):
        verify(envelope)


def test_payload_bytes_are_hashed_as_received_and_checked_when_supplied():
    envelope = signed_envelope()
    assert envelope.payload_sha256 == PAYLOAD_HASH
    assert module.sha256_payload(PAYLOAD) == PAYLOAD_HASH
    assert verify(envelope, payload=PAYLOAD) is envelope

    with pytest.raises(module.ControlEnvelopeError, match="PAYLOAD_HASH_MISMATCH"):
        verify(envelope, payload=b"changed")

    with pytest.raises(module.ControlEnvelopeError, match="PAYLOAD_HASH_MISMATCH"):
        module.sign_control_envelope(
            control_key=KEY,
            node=NODE,
            epoch=EPOCH,
            nonce=NONCE,
            seq=SEQ,
            kind="CONFIG",
            payload=PAYLOAD,
            payload_sha256=hashlib.sha256(b"changed").hexdigest(),
        )


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("node", "", "EMPTY_NODE"),
        ("node", "node\nforged", "INVALID_NODE"),
        ("node", "节点", "INVALID_NODE"),
        ("node", "n" * (module.MAX_NODE_LENGTH + 1), "NODE_TOO_LONG"),
        ("epoch", True, "INVALID_EPOCH_TYPE"),
        ("epoch", 1.0, "INVALID_EPOCH_TYPE"),
        ("epoch", "7", "INVALID_EPOCH_TYPE"),
        ("epoch", -1, "INVALID_EPOCH"),
        ("epoch", module.MAX_COUNTER + 1, "EPOCH_TOO_LARGE"),
        ("nonce", "", "EMPTY_NONCE"),
        ("nonce", "nonce\r\nforged", "INVALID_NONCE"),
        ("nonce", "nonce with space", "INVALID_NONCE"),
        ("nonce", "n" * (module.MAX_NONCE_LENGTH + 1), "NONCE_TOO_LONG"),
        ("seq", False, "INVALID_SEQ_TYPE"),
        ("seq", 2.5, "INVALID_SEQ_TYPE"),
        ("seq", "42", "INVALID_SEQ_TYPE"),
        ("seq", -1, "INVALID_SEQ"),
        ("seq", module.MAX_COUNTER + 1, "SEQ_TOO_LARGE"),
        ("kind", "CONFIG\nAPP_RELEASE", "INVALID_KIND"),
        ("kind", "config", "INVALID_KIND"),
        ("kind", 1, "INVALID_KIND_TYPE"),
        ("payload_sha256", "A" * 64, "INVALID_PAYLOAD_SHA256"),
        ("payload_sha256", "0" * 63, "INVALID_PAYLOAD_SHA256"),
        ("payload_sha256", b"0" * 64, "INVALID_PAYLOAD_SHA256_TYPE"),
        ("signature", "A" * 64, "INVALID_SIGNATURE"),
        ("signature", "0" * 63, "INVALID_SIGNATURE"),
        ("signature", b"0" * 64, "INVALID_SIGNATURE_TYPE"),
    ],
)
def test_constructor_rejects_invalid_forms(field, value, reason):
    values = {
        "node": NODE,
        "epoch": EPOCH,
        "nonce": NONCE,
        "seq": SEQ,
        "kind": "CONFIG",
        "payload_sha256": PAYLOAD_HASH,
        "signature": "0" * 64,
    }
    values[field] = value

    with pytest.raises(module.ControlEnvelopeError, match=reason):
        module.ControlEnvelope(**values)


def test_invalid_context_and_key_forms_are_rejected():
    envelope = signed_envelope()
    context = {
        "expected_node": NODE,
        "expected_epoch": EPOCH,
        "current_nonce": NONCE,
        "min_seq": SEQ,
        "expected_kind": "CONFIG",
    }
    for field, value, reason in (
        ("expected_node", "other\nnode", "INVALID_NODE"),
        ("expected_epoch", True, "INVALID_EPOCH_TYPE"),
        ("current_nonce", "other\nnonce", "INVALID_NONCE"),
        ("min_seq", False, "INVALID_MIN_SEQ_TYPE"),
        ("min_seq", -1, "INVALID_MIN_SEQ"),
        ("expected_kind", "config", "INVALID_KIND"),
        ("expected_kind", True, "INVALID_KIND_TYPE"),
    ):
        altered = dict(context)
        altered[field] = value
        with pytest.raises(module.ControlEnvelopeError, match=reason):
            module.verify_control_envelope(envelope, control_key=KEY, **altered)

    with pytest.raises(module.ControlEnvelopeError, match="EMPTY_CONTROL_KEY"):
        module.verify_control_envelope(envelope, control_key=b"", **context)
    with pytest.raises(module.ControlEnvelopeError, match="CONTROL_KEY_TOO_SHORT"):
        module.verify_control_envelope(envelope, control_key=RFC_SHORT_KEY, **context)
    with pytest.raises(module.ControlEnvelopeError, match="INVALID_CONTROL_KEY_TYPE"):
        module.verify_control_envelope(envelope, control_key="Jefe", **context)
    with pytest.raises(module.ControlEnvelopeError, match="CONTROL_KEY_TOO_LONG"):
        module.verify_control_envelope(
            envelope,
            control_key=b"x" * (module.MAX_CONTROL_KEY_LENGTH + 1),
            **context,
        )

    with pytest.raises(module.ControlEnvelopeError, match="EMPTY_CONTROL_KEY"):
        module.sign_control_envelope(
            control_key=b"",
            node=NODE,
            epoch=EPOCH,
            nonce=NONCE,
            seq=SEQ,
            kind="CONFIG",
            payload_sha256=PAYLOAD_HASH,
        )
    with pytest.raises(module.ControlEnvelopeError, match="PAYLOAD_HASH_REQUIRED"):
        module.sign_control_envelope(
            control_key=KEY,
            node=NODE,
            epoch=EPOCH,
            nonce=NONCE,
            seq=SEQ,
            kind="CONFIG",
        )
    with pytest.raises(module.ControlEnvelopeError, match="INVALID_PAYLOAD_TYPE"):
        module.sha256_payload(bytearray(PAYLOAD))
    with pytest.raises(module.ControlEnvelopeError, match="PAYLOAD_TOO_LARGE"):
        module.sha256_payload(b"x" * (module.MAX_PAYLOAD_LENGTH + 1))


def test_mapping_requires_exact_wire_fields_and_round_trips():
    envelope = signed_envelope()
    assert module.ControlEnvelope.from_mapping(envelope.to_mapping()) == envelope
    assert module.verify_control_envelope(
        envelope.to_mapping(),
        control_key=KEY,
        expected_node=NODE,
        expected_epoch=EPOCH,
        current_nonce=NONCE,
        min_seq=SEQ,
        expected_kind="CONFIG",
    ) == envelope

    extra = envelope.to_mapping()
    extra["payload"] = PAYLOAD
    with pytest.raises(module.ControlEnvelopeError, match="INVALID_ENVELOPE_FIELDS"):
        module.ControlEnvelope.from_mapping(extra)

    missing = envelope.to_mapping()
    del missing["signature"]
    with pytest.raises(module.ControlEnvelopeError, match="INVALID_ENVELOPE_FIELDS"):
        module.ControlEnvelope.from_mapping(missing)

    with pytest.raises(module.ControlEnvelopeError, match="INVALID_ENVELOPE_TYPE"):
        module.ControlEnvelope.from_mapping([])
    with pytest.raises(module.ControlEnvelopeError, match="INVALID_ENVELOPE_TYPE"):
        module.verify_control_envelope(
            [],
            control_key=KEY,
            expected_node=NODE,
            expected_epoch=EPOCH,
            current_nonce=NONCE,
            min_seq=SEQ,
            expected_kind="CONFIG",
        )


def test_duplicate_sequence_is_not_silently_stateful():
    envelope = signed_envelope(seq=10)
    # The pure verifier has no replay set, so the same cryptographically valid
    # envelope remains verifiable when the caller supplies the same lower bound.
    assert verify(envelope, min_seq=10) is envelope
    assert verify(envelope, min_seq=10) is envelope
    # The higher layer rejects a sequence after atomically advancing its bound.
    with pytest.raises(module.ControlEnvelopeError, match="SEQ_REPLAY"):
        verify(envelope, min_seq=11)


def test_signature_check_uses_constant_time_comparison(monkeypatch):
    envelope = signed_envelope()
    calls = []
    original = module.hmac.compare_digest

    def recording_compare(left, right):
        calls.append((left, right))
        return original(left, right)

    monkeypatch.setattr(module.hmac, "compare_digest", recording_compare)
    assert verify(envelope) is envelope
    assert len(calls) == 1
    assert calls[0][0] == envelope.signature
