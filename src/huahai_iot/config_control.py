"""Pure control-envelope signing and verification for gateway commands.

This module implements the bounded cryptographic part of the control protocol
described in section 7.2 of ``传感器后台配置与远程升级设计-v1.0.md``.  It does
not publish MQTT messages, persist epochs/sequences, apply a configuration, or
acknowledge a device operation.

The signed bytes are exactly::

    HHCTRL1\nnode\nepoch\nnonce\nseq\nkind\npayload_sha256

All fields are canonical before signing.  In particular, counters are actual
Python integers (``bool`` is not accepted), hashes and signatures are lower
case hexadecimal, and text fields are visible ASCII tokens without newline or
other control characters.  Replay/duplicate handling remains the caller's
responsibility: ``min_seq`` is an inclusive lower bound supplied by the caller
from its authoritative state.  Calling this verifier successfully is never an
acknowledgement that a device applied anything.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal

ControlKind = Literal["CONFIG", "APP_RELEASE", "DIAGNOSTIC_READ", "ADDRESS_CHANGE", "NETWORK_CHANGE"]

PROTOCOL_VERSION: Final = "HHCTRL1"
ALLOWED_KINDS: Final = frozenset(("CONFIG", "APP_RELEASE", "DIAGNOSTIC_READ", "ADDRESS_CHANGE", "NETWORK_CHANGE"))

# Node IDs are also used in MQTT topic paths.  Keep the same conservative
# identifier alphabet used by the sensor configuration contract.  Control keys
# are provisioned independently per box and must have at least 256 bits.
MAX_NODE_LENGTH: Final = 64
MAX_NONCE_LENGTH: Final = 128
MAX_COUNTER: Final = (1 << 63) - 1
MIN_CONTROL_KEY_LENGTH: Final = 32
MAX_CONTROL_KEY_LENGTH: Final = 4096
MAX_PAYLOAD_LENGTH: Final = 32 * 1024
MAX_SIGNING_BYTES: Final = 512
MAX_ENVELOPE_BYTES: Final = 1024

_NODE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z")
_NONCE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_SIGNATURE_RE = _SHA256_RE
_ENVELOPE_KEYS = frozenset(
    ("node", "epoch", "nonce", "seq", "kind", "payload_sha256", "signature")
)


class ControlEnvelopeError(ValueError):
    """Stable, non-secret failure from control-envelope validation."""

    def __init__(self, reason_code: str):
        self.reason_code = reason_code
        super().__init__(reason_code)


def _validate_token(
    value: object,
    *,
    field: str,
    pattern: re.Pattern[str],
    max_length: int,
) -> str:
    if type(value) is not str:
        raise ControlEnvelopeError(f"INVALID_{field.upper()}_TYPE")
    if not value:
        raise ControlEnvelopeError(f"EMPTY_{field.upper()}")
    if len(value) > max_length:
        raise ControlEnvelopeError(f"{field.upper()}_TOO_LONG")
    # The protocol is deliberately ASCII.  The regex also rejects whitespace,
    # newline, NUL, DEL, and punctuation that could be confused with a field
    # separator or a topic path component.
    if not value.isascii() or not pattern.fullmatch(value):
        raise ControlEnvelopeError(f"INVALID_{field.upper()}")
    return value


def _validate_node(value: object) -> str:
    return _validate_token(
        value,
        field="node",
        pattern=_NODE_RE,
        max_length=MAX_NODE_LENGTH,
    )


def _validate_nonce(value: object) -> str:
    return _validate_token(
        value,
        field="nonce",
        pattern=_NONCE_RE,
        max_length=MAX_NONCE_LENGTH,
    )


def _validate_counter(value: object, *, field: str, minimum: int) -> int:
    if type(value) is not int:
        raise ControlEnvelopeError(f"INVALID_{field.upper()}_TYPE")
    if value < minimum:
        raise ControlEnvelopeError(f"INVALID_{field.upper()}")
    if value > MAX_COUNTER:
        raise ControlEnvelopeError(f"{field.upper()}_TOO_LARGE")
    return value


def _validate_kind(value: object) -> str:
    if type(value) is not str:
        raise ControlEnvelopeError("INVALID_KIND_TYPE")
    if value not in ALLOWED_KINDS:
        raise ControlEnvelopeError("INVALID_KIND")
    return value


def _validate_digest(value: object, *, field: str) -> str:
    if type(value) is not str:
        raise ControlEnvelopeError(f"INVALID_{field.upper()}_TYPE")
    if len(value) != 64 or not _SHA256_RE.fullmatch(value):
        raise ControlEnvelopeError(f"INVALID_{field.upper()}")
    return value


def _validate_signature(value: object) -> str:
    if type(value) is not str:
        raise ControlEnvelopeError("INVALID_SIGNATURE_TYPE")
    if len(value) != 64 or not _SIGNATURE_RE.fullmatch(value):
        raise ControlEnvelopeError("INVALID_SIGNATURE")
    return value


def _validate_control_key(control_key: object) -> bytes:
    # Do not accept text, mutable buffers, a default key, or an empty key.  A
    # provisioned key must be supplied explicitly by the caller.
    if type(control_key) is not bytes:
        raise ControlEnvelopeError("INVALID_CONTROL_KEY_TYPE")
    if not control_key:
        raise ControlEnvelopeError("EMPTY_CONTROL_KEY")
    if len(control_key) < MIN_CONTROL_KEY_LENGTH:
        raise ControlEnvelopeError("CONTROL_KEY_TOO_SHORT")
    if len(control_key) > MAX_CONTROL_KEY_LENGTH:
        raise ControlEnvelopeError("CONTROL_KEY_TOO_LONG")
    return control_key


def _validate_payload(payload: object) -> bytes:
    if type(payload) is not bytes:
        raise ControlEnvelopeError("INVALID_PAYLOAD_TYPE")
    if len(payload) > MAX_PAYLOAD_LENGTH:
        raise ControlEnvelopeError("PAYLOAD_TOO_LARGE")
    return payload


def sha256_payload(payload: bytes) -> str:
    """Return the lower-case SHA-256 hex digest of bounded raw payload bytes."""

    return hashlib.sha256(_validate_payload(payload)).hexdigest()


def _signing_bytes(
    *,
    node: str,
    epoch: int,
    nonce: str,
    seq: int,
    kind: str,
    payload_sha256: str,
) -> bytes:
    # Values have already been validated by the public caller or by
    # ControlEnvelope.__post_init__.  Keeping this construction in one place
    # prevents accidental JSON/whitespace/case normalization.
    text = "\n".join(
        (
            PROTOCOL_VERSION,
            node,
            str(epoch),
            nonce,
            str(seq),
            kind,
            payload_sha256,
        )
    )
    try:
        result = text.encode("ascii")
    except UnicodeEncodeError as exc:  # defensive if a future caller bypasses validation
        raise ControlEnvelopeError("NON_ASCII_SIGNING_BYTES") from exc
    if len(result) > MAX_SIGNING_BYTES:
        raise ControlEnvelopeError("SIGNING_BYTES_TOO_LARGE")
    return result


def canonical_signing_bytes(
    *,
    node: str,
    epoch: int,
    nonce: str,
    seq: int,
    kind: ControlKind,
    payload_sha256: str,
) -> bytes:
    """Validate fields and return the exact ASCII bytes covered by HMAC."""

    return _signing_bytes(
        node=_validate_node(node),
        epoch=_validate_counter(epoch, field="epoch", minimum=0),
        nonce=_validate_nonce(nonce),
        seq=_validate_counter(seq, field="seq", minimum=0),
        kind=_validate_kind(kind),
        payload_sha256=_validate_digest(payload_sha256, field="payload_sha256"),
    )


@dataclass(frozen=True, slots=True)
class ControlEnvelope:
    """Immutable, signed control metadata; it carries no payload body."""

    node: str
    epoch: int
    nonce: str
    seq: int
    kind: ControlKind
    payload_sha256: str
    signature: str

    def __post_init__(self) -> None:
        node = _validate_node(self.node)
        epoch = _validate_counter(self.epoch, field="epoch", minimum=0)
        nonce = _validate_nonce(self.nonce)
        seq = _validate_counter(self.seq, field="seq", minimum=0)
        kind = _validate_kind(self.kind)
        digest = _validate_digest(self.payload_sha256, field="payload_sha256")
        signature = _validate_signature(self.signature)
        signing = _signing_bytes(
            node=node,
            epoch=epoch,
            nonce=nonce,
            seq=seq,
            kind=kind,
            payload_sha256=digest,
        )
        # This is a conservative bound for the signed bytes plus a newline and
        # the detached hex signature.  It is intentionally independent of any
        # JSON serializer used by an MQTT/API layer.
        if len(signing) + 1 + len(signature) > MAX_ENVELOPE_BYTES:
            raise ControlEnvelopeError("ENVELOPE_TOO_LARGE")

    @property
    def node_id(self) -> str:
        """Compatibility spelling for callers that use ``node_id``."""

        return self.node

    @property
    def payload_hash(self) -> str:
        """Compatibility spelling for callers that use ``payload_hash``."""

        return self.payload_sha256

    def signing_bytes(self) -> bytes:
        """Return this envelope's exact HMAC input."""

        return _signing_bytes(
            node=self.node,
            epoch=self.epoch,
            nonce=self.nonce,
            seq=self.seq,
            kind=self.kind,
            payload_sha256=self.payload_sha256,
        )

    def to_mapping(self) -> dict[str, object]:
        """Return the strict wire fields without adding payload or state."""

        return {
            "node": self.node,
            "epoch": self.epoch,
            "nonce": self.nonce,
            "seq": self.seq,
            "kind": self.kind,
            "payload_sha256": self.payload_sha256,
            "signature": self.signature,
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> ControlEnvelope:
        """Parse a mapping with exactly the seven envelope fields."""

        if not isinstance(value, Mapping):
            raise ControlEnvelopeError("INVALID_ENVELOPE_TYPE")
        try:
            keys = frozenset(value.keys())
        except (AttributeError, TypeError) as exc:
            raise ControlEnvelopeError("INVALID_ENVELOPE") from exc
        if keys != _ENVELOPE_KEYS or len(keys) != len(_ENVELOPE_KEYS):
            raise ControlEnvelopeError("INVALID_ENVELOPE_FIELDS")
        try:
            return cls(
                node=value["node"],
                epoch=value["epoch"],
                nonce=value["nonce"],
                seq=value["seq"],
                kind=value["kind"],
                payload_sha256=value["payload_sha256"],
                signature=value["signature"],
            )
        except KeyError as exc:  # defensive for unusual Mapping implementations
            raise ControlEnvelopeError("INVALID_ENVELOPE_FIELDS") from exc


def sign_control_envelope(
    *,
    control_key: bytes,
    node: str,
    epoch: int,
    nonce: str,
    seq: int,
    kind: ControlKind,
    payload_sha256: str | None = None,
    payload: bytes | None = None,
) -> ControlEnvelope:
    """Create an envelope signed with the explicitly supplied control key.

    Exactly one of ``payload`` and ``payload_sha256`` is normally sufficient.
    Supplying both is allowed only when their digest agrees, which helps a
    caller prove that the bytes it is sending are the bytes it signed.
    ``payload`` is the raw body and is bounded to the v1 32 KiB configuration
    limit; larger application artifacts should be hashed by their own bounded
    streaming/download layer before passing ``payload_sha256`` here.
    """

    key = _validate_control_key(control_key)
    if payload is None and payload_sha256 is None:
        raise ControlEnvelopeError("PAYLOAD_HASH_REQUIRED")
    if payload is not None:
        calculated = sha256_payload(payload)
        if payload_sha256 is None:
            payload_sha256 = calculated
        elif payload_sha256 != calculated:
            raise ControlEnvelopeError("PAYLOAD_HASH_MISMATCH")

    # Constructing the unsigned fields through the dataclass validation path
    # keeps signing and verification under identical canonical rules.
    validated = {
        "node": _validate_node(node),
        "epoch": _validate_counter(epoch, field="epoch", minimum=0),
        "nonce": _validate_nonce(nonce),
        "seq": _validate_counter(seq, field="seq", minimum=0),
        "kind": _validate_kind(kind),
        "payload_sha256": _validate_digest(payload_sha256, field="payload_sha256"),
    }
    signing = _signing_bytes(**validated)
    signature = hmac.new(key, signing, hashlib.sha256).hexdigest()
    return ControlEnvelope(signature=signature, **validated)


def verify_control_envelope(
    envelope: ControlEnvelope | Mapping[str, object],
    *,
    control_key: bytes,
    expected_node: str,
    expected_epoch: int,
    current_nonce: str,
    min_seq: int,
    expected_kind: ControlKind,
    payload: bytes | None = None,
) -> ControlEnvelope:
    """Verify an envelope against the caller's current node/session context.

    ``min_seq`` is an inclusive lower bound.  To reject a sequence already
    accepted by a higher layer, that layer must pass ``last_accepted_seq + 1``
    (and update that value atomically in its own persistence/transaction
    boundary).  This function keeps no replay set and performs no side effect.

    ``expected_kind`` is required at every consumer boundary so a CONFIG
    handler cannot accidentally accept a valid APP_RELEASE envelope (or vice
    versa).  On success the same immutable envelope is returned.  Success
    means only that the envelope is well formed, targeted, of the expected
    purpose, fresh relative to the supplied context, and HMAC-authenticated;
    it is not a device-applied ACK.
    """

    key = _validate_control_key(control_key)
    expected_node = _validate_node(expected_node)
    expected_epoch = _validate_counter(expected_epoch, field="epoch", minimum=0)
    current_nonce = _validate_nonce(current_nonce)
    min_seq = _validate_counter(min_seq, field="min_seq", minimum=0)
    expected_kind = _validate_kind(expected_kind)

    if isinstance(envelope, Mapping):
        envelope = ControlEnvelope.from_mapping(envelope)
    elif not isinstance(envelope, ControlEnvelope):
        raise ControlEnvelopeError("INVALID_ENVELOPE_TYPE")

    if envelope.node != expected_node:
        raise ControlEnvelopeError("NODE_MISMATCH")
    if envelope.epoch != expected_epoch:
        raise ControlEnvelopeError("EPOCH_MISMATCH")
    if envelope.nonce != current_nonce:
        raise ControlEnvelopeError("NONCE_MISMATCH")
    if envelope.seq < min_seq:
        raise ControlEnvelopeError("SEQ_REPLAY")
    if envelope.kind != expected_kind:
        raise ControlEnvelopeError("KIND_MISMATCH")
    if payload is not None and envelope.payload_sha256 != sha256_payload(payload):
        raise ControlEnvelopeError("PAYLOAD_HASH_MISMATCH")

    expected_signature = hmac.new(key, envelope.signing_bytes(), hashlib.sha256).hexdigest()
    # Both values have already been checked as fixed-size lower-case hex.  Do
    # not replace this with ``==``: signature comparison must be constant time.
    if not hmac.compare_digest(envelope.signature, expected_signature):
        raise ControlEnvelopeError("INVALID_SIGNATURE")
    return envelope


# Short aliases make the small contract convenient to import while retaining
# descriptive canonical names for code review and audit logs.
sign_envelope = sign_control_envelope
verify_envelope = verify_control_envelope


__all__ = [
    "ALLOWED_KINDS",
    "ControlEnvelope",
    "ControlEnvelopeError",
    "ControlKind",
    "MAX_CONTROL_KEY_LENGTH",
    "MAX_COUNTER",
    "MAX_ENVELOPE_BYTES",
    "MAX_NODE_LENGTH",
    "MAX_NONCE_LENGTH",
    "MAX_PAYLOAD_LENGTH",
    "MAX_SIGNING_BYTES",
    "MIN_CONTROL_KEY_LENGTH",
    "PROTOCOL_VERSION",
    "canonical_signing_bytes",
    "sha256_payload",
    "sign_control_envelope",
    "sign_envelope",
    "verify_control_envelope",
    "verify_envelope",
]
