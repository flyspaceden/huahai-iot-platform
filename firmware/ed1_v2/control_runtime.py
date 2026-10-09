"""Bounded ED1 control-envelope and configuration-snapshot runtime.

This module is deliberately self-contained for the vendor MicroPython image:
it uses ``hashlib`` and a small HMAC-SHA256 implementation instead of the
CPython-only ``hmac`` helper, and it does not use dataclasses.  It validates
the exact seven-field control envelope from section 7.2 and validates the raw
``HH-CONFIG-v1`` JSON snapshot before a caller stores or applies it.

Verification is read-only.  Replay state belongs to the durable caller: pass
``last_accepted_seq + 1`` as ``min_seq`` when a sequence must be strictly
newer.  The payload hash is always calculated over the received bytes; the
JSON is not re-serialized for signing.
"""

import binascii
import hashlib
import json

PROTOCOL_VERSION = "HHCTRL1"
ALLOWED_KINDS = ("CONFIG", "APP_RELEASE", "DIAGNOSTIC_READ", "ADDRESS_CHANGE", "NETWORK_CHANGE")
MAX_NODE_LENGTH = 64
MAX_NONCE_LENGTH = 128
MAX_COUNTER = (1 << 63) - 1
MIN_CONTROL_KEY_LENGTH = 32
MAX_CONTROL_KEY_LENGTH = 4096
MAX_PAYLOAD_LENGTH = 32 * 1024
MAX_SIGNING_BYTES = 512
MAX_ENVELOPE_BYTES = 1024
MAX_MANIFEST_BYTES = 4 * 1024
MAX_GRANT_TOKEN_LENGTH = 512
CONTROL_MANIFEST_SCHEMA = "HH-CONTROL-MANIFEST-v1"
DOWNLOAD_PATH_PREFIX = "/api/iot/control/v1/devices/"
RELEASE_OFFER_SCHEMA = "HH-APP-RELEASE-OFFER-v1"
RELEASE_PATH_PREFIX = "/api/iot/control/v1/devices"


class ControlRuntimeError(ValueError):
    """Stable, non-secret rejection reason for control input."""

    def __init__(self, reason_code):
        self.reason_code = reason_code
        # MicroPython's ValueError does not expose __init__ on this board.


# The host-side name is useful to callers that share error handling with the
# server contract.
ControlEnvelopeError = ControlRuntimeError


def _error(reason):
    raise ControlRuntimeError(reason)


def _is_token_char(char):
    return (("A" <= char <= "Z") or ("a" <= char <= "z") or
            ("0" <= char <= "9") or char in "_.:-")


def _validate_token(value, field, maximum):
    if type(value) is not str:
        _error("INVALID_" + field.upper() + "_TYPE")
    if not value:
        _error("EMPTY_" + field.upper())
    if len(value) > maximum:
        _error(field.upper() + "_TOO_LONG")
    if not (("A" <= value[0] <= "Z") or ("a" <= value[0] <= "z") or
            ("0" <= value[0] <= "9")):
        _error("INVALID_" + field.upper())
    for char in value[1:]:
        if not _is_token_char(char):
            _error("INVALID_" + field.upper())
    return value


def _validate_node(value):
    return _validate_token(value, "node", MAX_NODE_LENGTH)


def _validate_nonce(value):
    return _validate_token(value, "nonce", MAX_NONCE_LENGTH)


def _validate_counter(value, field, minimum):
    if type(value) is not int:
        _error("INVALID_" + field.upper() + "_TYPE")
    if value < minimum:
        _error("INVALID_" + field.upper())
    if value > MAX_COUNTER:
        _error(field.upper() + "_TOO_LARGE")
    return value


def _validate_kind(value):
    if type(value) is not str:
        _error("INVALID_KIND_TYPE")
    if value not in ALLOWED_KINDS:
        _error("INVALID_KIND")
    return value


def _validate_hex(value, field):
    if type(value) is not str:
        _error("INVALID_" + field.upper() + "_TYPE")
    if len(value) != 64:
        _error("INVALID_" + field.upper())
    for char in value:
        if char not in "0123456789abcdef":
            _error("INVALID_" + field.upper())
    return value


def _validate_control_key(control_key):
    if type(control_key) is not bytes:
        _error("INVALID_CONTROL_KEY_TYPE")
    if not control_key:
        _error("EMPTY_CONTROL_KEY")
    if len(control_key) < MIN_CONTROL_KEY_LENGTH:
        _error("CONTROL_KEY_TOO_SHORT")
    if len(control_key) > MAX_CONTROL_KEY_LENGTH:
        _error("CONTROL_KEY_TOO_LONG")
    return control_key


def _validate_payload(payload):
    if type(payload) is not bytes:
        _error("INVALID_PAYLOAD_TYPE")
    if len(payload) > MAX_PAYLOAD_LENGTH:
        _error("PAYLOAD_TOO_LARGE")
    return payload


def sha256_payload(payload):
    """Hash the exact bounded payload bytes received from the transport."""
    return binascii.hexlify(hashlib.sha256(_validate_payload(payload)).digest()).decode("ascii")


def _signing_bytes(node, epoch, nonce, seq, kind, payload_sha256):
    text = (PROTOCOL_VERSION + "\n" + node + "\n" + str(epoch) + "\n" +
            nonce + "\n" + str(seq) + "\n" + kind + "\n" + payload_sha256)
    try:
        result = text.encode("ascii")
    except UnicodeEncodeError:
        _error("NON_ASCII_SIGNING_BYTES")
    if len(result) > MAX_SIGNING_BYTES:
        _error("SIGNING_BYTES_TOO_LARGE")
    return result


def canonical_signing_bytes(node, epoch, nonce, seq, kind, payload_sha256):
    """Validate fields and return the exact bytes covered by HMAC."""
    return _signing_bytes(
        _validate_node(node),
        _validate_counter(epoch, "epoch", 0),
        _validate_nonce(nonce),
        _validate_counter(seq, "seq", 0),
        _validate_kind(kind),
        _validate_hex(payload_sha256, "payload_sha256"),
    )


def _hmac_sha256(control_key, message):
    """Small RFC 2104 HMAC-SHA256 primitive using only hashlib."""
    key = control_key
    if len(key) > 64:
        key = hashlib.sha256(key).digest()
    key = key + b"\x00" * (64 - len(key))
    inner_pad = bytearray(64)
    outer_pad = bytearray(64)
    for index in range(64):
        inner_pad[index] = key[index] ^ 0x36
        outer_pad[index] = key[index] ^ 0x5C
    inner = hashlib.sha256(bytes(inner_pad) + message).digest()
    return hashlib.sha256(bytes(outer_pad) + inner).digest()


def hmac_sha256(control_key, message):
    """Public raw HMAC helper for device self-tests and RFC vectors."""
    # The raw primitive intentionally permits short RFC test keys.  The
    # envelope API still requires a separately provisioned >=256-bit key.
    if type(control_key) is not bytes or not control_key:
        _error("INVALID_HMAC_KEY")
    if type(message) is not bytes:
        _error("INVALID_HMAC_MESSAGE")
    return _hmac_sha256(control_key, message)


def _constant_time_equal(left, right):
    if type(left) is not str or type(right) is not str or len(left) != len(right):
        return False
    difference = 0
    for index in range(len(left)):
        difference |= ord(left[index]) ^ ord(right[index])
    return difference == 0


class ControlEnvelope:
    """Small immutable-by-convention envelope object without dataclasses."""

    __slots__ = ("node", "epoch", "nonce", "seq", "kind", "payload_sha256",
                 "signature", "_locked")

    def __init__(self, node, epoch, nonce, seq, kind, payload_sha256, signature):
        node = _validate_node(node)
        epoch = _validate_counter(epoch, "epoch", 0)
        nonce = _validate_nonce(nonce)
        seq = _validate_counter(seq, "seq", 0)
        kind = _validate_kind(kind)
        payload_sha256 = _validate_hex(payload_sha256, "payload_sha256")
        signature = _validate_hex(signature, "signature")
        signing = _signing_bytes(node, epoch, nonce, seq, kind, payload_sha256)
        if len(signing) + 1 + len(signature) > MAX_ENVELOPE_BYTES:
            _error("ENVELOPE_TOO_LARGE")
        object.__setattr__(self, "node", node)
        object.__setattr__(self, "epoch", epoch)
        object.__setattr__(self, "nonce", nonce)
        object.__setattr__(self, "seq", seq)
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "payload_sha256", payload_sha256)
        object.__setattr__(self, "signature", signature)
        object.__setattr__(self, "_locked", True)

    def __setattr__(self, name, value):
        if getattr(self, "_locked", False):
            raise AttributeError("control envelope is immutable")
        object.__setattr__(self, name, value)

    @property
    def node_id(self):
        return self.node

    @property
    def payload_hash(self):
        return self.payload_sha256

    def signing_bytes(self):
        return _signing_bytes(
            self.node, self.epoch, self.nonce, self.seq, self.kind, self.payload_sha256
        )

    def to_mapping(self):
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
    def from_mapping(cls, value):
        keys = frozenset(("node", "epoch", "nonce", "seq", "kind",
                          "payload_sha256", "signature"))
        if type(value) is not dict:
            _error("INVALID_ENVELOPE_TYPE")
        if set(value.keys()) != keys:
            _error("INVALID_ENVELOPE_FIELDS")
        return cls(value["node"], value["epoch"], value["nonce"], value["seq"],
                   value["kind"], value["payload_sha256"], value["signature"])

    def __eq__(self, other):
        return (isinstance(other, ControlEnvelope) and
                self.to_mapping() == other.to_mapping())


class ControlManifest:
    """Signed CONFIG offer metadata; the configuration body is fetched later."""

    __slots__ = ("node", "epoch", "nonce", "seq", "revision", "payload_sha256",
                 "signature", "download_path", "_locked")

    def __init__(self, node, epoch, nonce, seq, revision, payload_sha256,
                 signature, download_path):
        node = _validate_node(node)
        epoch = _validate_counter(epoch, "epoch", 0)
        nonce = _validate_nonce(nonce)
        seq = _validate_counter(seq, "seq", 0)
        revision = _validate_counter(revision, "revision", 1)
        payload_sha256 = _validate_hex(payload_sha256, "payload_sha256")
        signature = _validate_hex(signature, "signature")
        expected_path = DOWNLOAD_PATH_PREFIX + node + "/configuration/" + str(revision) + "/payload"
        if type(download_path) is not str or download_path != expected_path:
            _error("INVALID_DOWNLOAD_PATH")
        object.__setattr__(self, "node", node)
        object.__setattr__(self, "epoch", epoch)
        object.__setattr__(self, "nonce", nonce)
        object.__setattr__(self, "seq", seq)
        object.__setattr__(self, "revision", revision)
        object.__setattr__(self, "payload_sha256", payload_sha256)
        object.__setattr__(self, "signature", signature)
        object.__setattr__(self, "download_path", download_path)
        object.__setattr__(self, "_locked", True)

    def __setattr__(self, name, value):
        if getattr(self, "_locked", False):
            raise AttributeError("control manifest is immutable")
        object.__setattr__(self, name, value)

    def envelope(self):
        return ControlEnvelope(
            self.node, self.epoch, self.nonce, self.seq, "CONFIG",
            self.payload_sha256, self.signature,
        )

    def to_mapping(self):
        return {
            "schema": CONTROL_MANIFEST_SCHEMA,
            "node": self.node,
            "epoch": self.epoch,
            "nonce": self.nonce,
            "seq": self.seq,
            "kind": "CONFIG",
            "revision": self.revision,
            "payload_sha256": self.payload_sha256,
            "signature": self.signature,
            "download_path": self.download_path,
        }

    @classmethod
    def from_mapping(cls, value, expected_node=None, expected_revision=None):
        keys = frozenset(("schema", "node", "epoch", "nonce", "seq", "kind",
                          "revision", "payload_sha256", "signature", "download_path"))
        if type(value) is not dict or set(value.keys()) != keys:
            _error("INVALID_MANIFEST_FIELDS")
        if value["schema"] != CONTROL_MANIFEST_SCHEMA or value["kind"] != "CONFIG":
            _error("INVALID_MANIFEST_FIELDS")
        manifest = cls(
            value["node"], value["epoch"], value["nonce"], value["seq"],
            value["revision"], value["payload_sha256"], value["signature"],
            value["download_path"],
        )
        if expected_node is not None and manifest.node != _validate_node(expected_node):
            _error("MANIFEST_NODE_MISMATCH")
        if expected_revision is not None and manifest.revision != _validate_counter(
                expected_revision, "revision", 1):
            _error("MANIFEST_REVISION_MISMATCH")
        return manifest


class ControlReleaseOffer:
    """Signed APP_RELEASE offer matching the host release registry wire."""

    __slots__ = ("node", "epoch", "nonce", "seq", "version", "package_sha256",
                 "signature", "manifest_path", "_locked")

    def __init__(self, node, epoch, nonce, seq, version, package_sha256,
                 signature, manifest_path):
        node = _validate_node(node)
        epoch = _validate_counter(epoch, "epoch", 0)
        nonce = _validate_nonce(nonce)
        seq = _validate_counter(seq, "seq", 0)
        version = _validate_token(version, "version", 32)
        package_sha256 = _validate_hex(package_sha256, "package_sha256")
        signature = _validate_hex(signature, "signature")
        expected_path = RELEASE_PATH_PREFIX + "/" + node + "/app-releases/" + version + "/manifest"
        if type(manifest_path) is not str or manifest_path != expected_path:
            _error("INVALID_RELEASE_MANIFEST_PATH")
        object.__setattr__(self, "node", node)
        object.__setattr__(self, "epoch", epoch)
        object.__setattr__(self, "nonce", nonce)
        object.__setattr__(self, "seq", seq)
        object.__setattr__(self, "version", version)
        object.__setattr__(self, "package_sha256", package_sha256)
        object.__setattr__(self, "signature", signature)
        object.__setattr__(self, "manifest_path", manifest_path)
        object.__setattr__(self, "_locked", True)

    def __setattr__(self, name, value):
        if getattr(self, "_locked", False):
            raise AttributeError("release offer is immutable")
        object.__setattr__(self, name, value)

    def envelope(self):
        return ControlEnvelope(
            self.node, self.epoch, self.nonce, self.seq, "APP_RELEASE",
            self.package_sha256, self.signature,
        )

    def to_mapping(self):
        return {
            "schema": RELEASE_OFFER_SCHEMA,
            "node": self.node,
            "epoch": self.epoch,
            "nonce": self.nonce,
            "seq": self.seq,
            "kind": "APP_RELEASE",
            "version": self.version,
            "package_sha256": self.package_sha256,
            "signature": self.signature,
            "manifest_path": self.manifest_path,
        }

    @classmethod
    def from_mapping(cls, value, expected_node=None, expected_version=None):
        keys = frozenset(("schema", "node", "epoch", "nonce", "seq", "kind",
                          "version", "package_sha256", "signature", "manifest_path"))
        if type(value) is not dict or set(value.keys()) != keys:
            _error("INVALID_RELEASE_OFFER_FIELDS")
        if value["schema"] != RELEASE_OFFER_SCHEMA or value["kind"] != "APP_RELEASE":
            _error("INVALID_RELEASE_OFFER_FIELDS")
        offer = cls(value["node"], value["epoch"], value["nonce"], value["seq"],
                    value["version"], value["package_sha256"], value["signature"],
                    value["manifest_path"])
        if expected_node is not None and offer.node != _validate_node(expected_node):
            _error("RELEASE_OFFER_NODE_MISMATCH")
        if expected_version is not None and offer.version != _validate_token(expected_version, "version", 32):
            _error("RELEASE_OFFER_VERSION_MISMATCH")
        return offer


def fixed_release_manifest_path(node, version):
    node = _validate_node(node)
    version = _validate_token(version, "version", 32)
    return RELEASE_PATH_PREFIX + "/" + node + "/app-releases/" + version + "/manifest"


def fixed_download_path(node, revision):
    """Build the only payload path accepted by the control manifest."""
    node = _validate_node(node)
    revision = _validate_counter(revision, "revision", 1)
    return DOWNLOAD_PATH_PREFIX + node + "/configuration/" + str(revision) + "/payload"


def _validate_grant(value):
    if type(value) is not str or not 1 <= len(value) <= MAX_GRANT_TOKEN_LENGTH:
        _error("INVALID_DOWNLOAD_GRANT")
    for char in value:
        if not 33 <= ord(char) <= 126:
            _error("INVALID_DOWNLOAD_GRANT")
    return value


def parse_control_manifest(raw, expected_node=None, expected_revision=None):
    """Parse one raw manifest body, rejecting duplicate/unknown fields."""
    if type(raw) is not bytes or not 1 <= len(raw) <= MAX_MANIFEST_BYTES:
        _error("INVALID_MANIFEST")
    value = _strict_json(raw)
    return ControlManifest.from_mapping(value, expected_node, expected_revision)


def parse_release_offer(raw, expected_node=None, expected_version=None):
    """Parse a raw APP_RELEASE offer with its fixed manifest path."""
    if type(raw) is not bytes or not 1 <= len(raw) <= MAX_MANIFEST_BYTES:
        _error("INVALID_RELEASE_OFFER")
    value = _strict_json(raw)
    return ControlReleaseOffer.from_mapping(value, expected_node, expected_version)


def parse_desired_message(raw, expected_node=None, expected_revision=None):
    """Parse a desired message with optional transient download grant."""
    if type(raw) is not bytes or not 1 <= len(raw) <= MAX_MANIFEST_BYTES:
        _error("INVALID_DESIRED_MESSAGE")
    value = _strict_json(raw)
    if type(value) is not dict:
        _error("INVALID_DESIRED_MESSAGE")
    if set(value.keys()) == frozenset(("schema", "envelope", "payload")):
        kinds = {"HH-DIAGNOSTIC-DESIRED-v1": "DIAGNOSTIC_READ",
                 "HH-ADDRESS-DESIRED-v1": "ADDRESS_CHANGE", "HH-NETWORK-DESIRED-v1": "NETWORK_CHANGE"}
        kind = kinds.get(value["schema"])
        if kind is None or type(value["payload"]) is not str:
            _error("INVALID_DIAGNOSTIC_MESSAGE")
        try:
            payload = value["payload"].encode("ascii")
        except UnicodeError:
            _error("INVALID_DIAGNOSTIC_MESSAGE")
        if not 1 <= len(payload) <= (1536 if kind == "NETWORK_CHANGE" else 512):
            _error("INVALID_DIAGNOSTIC_MESSAGE")
        envelope = ControlEnvelope.from_mapping(value["envelope"])
        if envelope.kind != kind or (
            expected_node is not None and envelope.node != expected_node
        ):
            _error("INVALID_DIAGNOSTIC_MESSAGE")
        return {"network" if kind == "NETWORK_CHANGE" else "address" if kind == "ADDRESS_CHANGE" else "diagnostic": envelope,
                "payload": payload}
    if set(value.keys()) == frozenset(("manifest", "download_grant")):
        if type(value["manifest"]) is dict and value["manifest"].get("kind") == "APP_RELEASE":
            release = ControlReleaseOffer.from_mapping(value["manifest"], expected_node)
            return {"release": release, "download_grant": _validate_grant(value["download_grant"])}
        manifest = ControlManifest.from_mapping(value["manifest"], expected_node, expected_revision)
        return {"manifest": manifest, "download_grant": _validate_grant(value["download_grant"])}
    if set(value.keys()) == frozenset((
            "schema", "node", "epoch", "nonce", "seq", "kind", "revision",
            "payload_sha256", "signature", "download_path")):
        return {"manifest": ControlManifest.from_mapping(value, expected_node, expected_revision),
                "download_grant": None}
    if set(value.keys()) == frozenset((
            "schema", "node", "epoch", "nonce", "seq", "kind", "version",
            "package_sha256", "signature", "manifest_path")):
        return {"release": ControlReleaseOffer.from_mapping(value, expected_node),
                "download_grant": None}
    _error("INVALID_DESIRED_MESSAGE")


def verify_control_manifest(manifest, control_key, expected_node, expected_epoch,
                            current_nonce, min_seq, payload=None, expected_revision=None):
    """Verify the signed CONFIG manifest and, optionally, its raw payload."""
    if type(manifest) is dict:
        manifest = ControlManifest.from_mapping(manifest, expected_node, expected_revision)
    elif not isinstance(manifest, ControlManifest):
        _error("INVALID_MANIFEST_TYPE")
    verify_control_envelope(
        manifest.envelope(), control_key, expected_node, expected_epoch,
        current_nonce, min_seq, "CONFIG", payload,
    )
    if expected_revision is not None and manifest.revision != _validate_counter(
            expected_revision, "revision", 1):
        _error("MANIFEST_REVISION_MISMATCH")
    return manifest


def verify_release_offer(offer, control_key, expected_node, expected_epoch,
                         current_nonce, min_seq, payload=None, expected_version=None):
    """Verify an APP_RELEASE offer against the current node/session context."""
    if type(offer) is dict:
        offer = ControlReleaseOffer.from_mapping(offer, expected_node, expected_version)
    elif not isinstance(offer, ControlReleaseOffer):
        _error("INVALID_RELEASE_OFFER_TYPE")
    verify_control_envelope(
        offer.envelope(), control_key, expected_node, expected_epoch,
        current_nonce, min_seq, "APP_RELEASE", payload,
    )
    if expected_version is not None and offer.version != _validate_token(
            expected_version, "version", 32):
        _error("RELEASE_OFFER_VERSION_MISMATCH")
    return offer


def sign_control_envelope(control_key, node, epoch, nonce, seq, kind,
                          payload_sha256=None, payload=None):
    """Build a host-compatible signed envelope from raw payload or digest."""
    key = _validate_control_key(control_key)
    if payload is None and payload_sha256 is None:
        _error("PAYLOAD_HASH_REQUIRED")
    if payload is not None:
        calculated = sha256_payload(payload)
        if payload_sha256 is None:
            payload_sha256 = calculated
        elif payload_sha256 != calculated:
            _error("PAYLOAD_HASH_MISMATCH")
    node = _validate_node(node)
    epoch = _validate_counter(epoch, "epoch", 0)
    nonce = _validate_nonce(nonce)
    seq = _validate_counter(seq, "seq", 0)
    kind = _validate_kind(kind)
    payload_sha256 = _validate_hex(payload_sha256, "payload_sha256")
    signing = _signing_bytes(node, epoch, nonce, seq, kind, payload_sha256)
    signature = "".join(
        "0123456789abcdef"[byte >> 4] + "0123456789abcdef"[byte & 15]
        for byte in _hmac_sha256(key, signing)
    )
    return ControlEnvelope(node, epoch, nonce, seq, kind, payload_sha256, signature)


def verify_control_envelope(envelope, control_key, expected_node, expected_epoch,
                            current_nonce, min_seq, expected_kind, payload=None):
    """Verify target, epoch, nonce, sequence, purpose, digest, and HMAC."""
    key = _validate_control_key(control_key)
    expected_node = _validate_node(expected_node)
    expected_epoch = _validate_counter(expected_epoch, "epoch", 0)
    current_nonce = _validate_nonce(current_nonce)
    min_seq = _validate_counter(min_seq, "min_seq", 0)
    expected_kind = _validate_kind(expected_kind)
    if type(envelope) is dict:
        envelope = ControlEnvelope.from_mapping(envelope)
    elif not isinstance(envelope, ControlEnvelope):
        _error("INVALID_ENVELOPE_TYPE")
    if envelope.node != expected_node:
        _error("NODE_MISMATCH")
    if envelope.epoch != expected_epoch:
        _error("EPOCH_MISMATCH")
    if envelope.nonce != current_nonce:
        _error("NONCE_MISMATCH")
    if envelope.seq < min_seq:
        _error("SEQ_REPLAY")
    if envelope.kind != expected_kind:
        _error("KIND_MISMATCH")
    if payload is not None and envelope.payload_sha256 != sha256_payload(payload):
        _error("PAYLOAD_HASH_MISMATCH")
    expected_signature = "".join(
        "0123456789abcdef"[byte >> 4] + "0123456789abcdef"[byte & 15]
        for byte in _hmac_sha256(key, envelope.signing_bytes())
    )
    if not _constant_time_equal(envelope.signature, expected_signature):
        _error("INVALID_SIGNATURE")
    return envelope


def verify_snapshot_envelope(envelope, payload, control_key, expected_node,
                             expected_epoch, current_nonce, min_seq,
                             expected_kind="CONFIG"):
    """Verify a CONFIG envelope and structurally validate its raw snapshot."""
    verified = verify_control_envelope(
        envelope,
        control_key,
        expected_node,
        expected_epoch,
        current_nonce,
        min_seq,
        expected_kind,
        payload,
    )
    snapshot = strict_snapshot_validate(payload, expected_node)
    return verified, snapshot


def _strict_json(raw):
    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                _error("DUPLICATE_SNAPSHOT_KEY")
            result[key] = value
        return result

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_pairs)
    except TypeError:
        # Some older vendor ``json`` ports omit object_pairs_hook.  Structural
        # validation still remains strict; current CPython and ED1 releases
        # with the standard json module take the duplicate-key path above.
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            _error("INVALID_SNAPSHOT_JSON")
    except ControlRuntimeError:
        raise
    except Exception:
        _error("INVALID_SNAPSHOT_JSON")


def _strict_dict(value, keys, reason):
    if type(value) is not dict or set(value.keys()) != keys:
        _error(reason)


def _strict_optional_dict(value, required, optional, reason):
    if type(value) is not dict:
        _error(reason)
    keys = set(value.keys())
    if not required <= keys or not keys <= required | optional:
        _error(reason)


def _strict_identifier(value, reason):
    return _validate_token(value, reason.lower(), 64)


def _validate_snapshot_bus(value):
    required = frozenset(("bus_id",))
    optional = frozenset(("baudrate", "data_bits", "parity", "stop_bits"))
    _strict_optional_dict(value, required, optional, "INVALID_SNAPSHOT_BUS_FIELDS")
    _strict_identifier(value["bus_id"], "bus_id")
    baudrate = value.get("baudrate", 9600)
    if type(baudrate) is not int or baudrate not in (1200, 2400, 4800, 9600,
                                                     19200, 38400, 57600, 115200):
        _error("INVALID_SNAPSHOT_BAUDRATE")
    if type(value.get("data_bits", 8)) is not int or value.get("data_bits", 8) != 8:
        _error("INVALID_SNAPSHOT_DATA_BITS")
    if value.get("parity", "N") not in ("N", "E", "O") or type(value.get("parity", "N")) is not str:
        _error("INVALID_SNAPSHOT_PARITY")
    if type(value.get("stop_bits", 1)) is not int or value.get("stop_bits", 1) not in (1, 2):
        _error("INVALID_SNAPSHOT_STOP_BITS")


def _load_codec_validators():
    try:
        from template_codec import validate_block, validate_output, validate_outputs
        return validate_block, validate_output, validate_outputs
    except ImportError:
        _error("TEMPLATE_CODEC_UNAVAILABLE")


def _validate_snapshot_template(value):
    required = frozenset(("template_id", "version", "source_ref", "blocks", "outputs"))
    _strict_dict(value, required, "INVALID_SNAPSHOT_TEMPLATE_FIELDS")
    _strict_identifier(value["template_id"], "template_id")
    if type(value["version"]) is not int or value["version"] < 1 or value["version"] > MAX_COUNTER:
        _error("INVALID_SNAPSHOT_TEMPLATE_VERSION")
    if type(value["source_ref"]) is not str or not 1 <= len(value["source_ref"]) <= 512:
        _error("INVALID_SNAPSHOT_SOURCE_REF")
    blocks = value["blocks"]
    outputs = value["outputs"]
    if type(blocks) is not list or not 1 <= len(blocks) <= 32:
        _error("INVALID_SNAPSHOT_BLOCK_COUNT")
    if type(outputs) is not list or not 1 <= len(outputs) <= 64:
        _error("INVALID_SNAPSHOT_OUTPUT_COUNT")
    validate_block, validate_output, validate_outputs = _load_codec_validators()
    block_ids = set()
    for block in blocks:
        try:
            validate_block(block)
        except ValueError:
            _error("INVALID_SNAPSHOT_READ_BLOCK")
        if block["block_id"] in block_ids:
            _error("DUPLICATE_SNAPSHOT_READ_BLOCK")
        block_ids.add(block["block_id"])
    try:
        validate_outputs(outputs)
    except ValueError:
        _error("INVALID_SNAPSHOT_OUTPUT")
    for output in outputs:
        if output["block_id"] not in block_ids:
            _error("SNAPSHOT_OUTPUT_UNKNOWN_BLOCK")
        block = next(item for item in blocks if item["block_id"] == output["block_id"])
        try:
            validate_output(output, block)
        except ValueError:
            _error("INVALID_SNAPSHOT_OUTPUT")
    return value


def strict_snapshot_validate(payload, expected_node=None, max_devices=16,
                             max_channels=64, min_interval_seconds=10):
    """Parse and validate a raw ``HH-CONFIG-v1`` snapshot without mutation."""
    raw = _validate_payload(payload)
    if type(max_devices) is not int or not 1 <= max_devices <= 256:
        _error("INVALID_MAX_DEVICES")
    if type(max_channels) is not int or not 1 <= max_channels <= 1024:
        _error("INVALID_MAX_CHANNELS")
    if type(min_interval_seconds) is not int or not 1 <= min_interval_seconds <= 86400:
        _error("INVALID_MIN_INTERVAL")
    root = _strict_json(raw)
    required = frozenset(("schema", "revision", "node_id", "buses", "devices"))
    _strict_dict(root, required, "INVALID_SNAPSHOT_FIELDS")
    if root["schema"] != "HH-CONFIG-v1":
        _error("INVALID_SNAPSHOT_SCHEMA")
    if type(root["revision"]) is not int or not 1 <= root["revision"] <= MAX_COUNTER:
        _error("INVALID_SNAPSHOT_REVISION")
    node = _validate_node(root["node_id"])
    if expected_node is not None and node != _validate_node(expected_node):
        _error("SNAPSHOT_NODE_MISMATCH")
    buses = root["buses"]
    devices = root["devices"]
    if type(buses) is not list or not 1 <= len(buses) <= 4:
        _error("INVALID_SNAPSHOT_BUS_COUNT")
    if type(devices) is not list or len(devices) > max_devices:
        _error("SNAPSHOT_DEVICE_CAPACITY_EXCEEDED")
    bus_ids = set()
    for bus in buses:
        _validate_snapshot_bus(bus)
        if bus["bus_id"] in bus_ids:
            _error("DUPLICATE_SNAPSHOT_BUS")
        bus_ids.add(bus["bus_id"])
    device_required = frozenset(("asset_id", "point_id", "bus_id", "modbus_address",
                                 "template", "channels"))
    assets = set()
    addresses = set()
    channels_seen = set()
    total_channels = 0
    for device in devices:
        _strict_optional_dict(device, device_required, frozenset(("interval_seconds", "enabled")),
                              "INVALID_SNAPSHOT_DEVICE_FIELDS")
        _strict_identifier(device["asset_id"], "asset_id")
        _strict_identifier(device["point_id"], "point_id")
        _strict_identifier(device["bus_id"], "bus_id")
        if device["bus_id"] not in bus_ids:
            _error("SNAPSHOT_UNKNOWN_BUS")
        address = device["modbus_address"]
        if type(address) is not int or not 1 <= address <= 247:
            _error("INVALID_SNAPSHOT_MODBUS_ADDRESS")
        interval = device.get("interval_seconds", 30)
        if type(interval) is not int or not 1 <= interval <= 86400 or interval < min_interval_seconds:
            _error("INVALID_SNAPSHOT_INTERVAL")
        enabled = device.get("enabled", True)
        if type(enabled) is not bool:
            _error("INVALID_SNAPSHOT_DEVICE_ENABLED")
        asset = device["asset_id"]
        if asset in assets:
            _error("DUPLICATE_SNAPSHOT_ASSET")
        assets.add(asset)
        address_key = (device["bus_id"], address)
        if enabled and address_key in addresses:
            _error("SNAPSHOT_MODBUS_ADDRESS_CONFLICT")
        if enabled:
            addresses.add(address_key)
        template = _validate_snapshot_template(device["template"])
        channel_values = device["channels"]
        if type(channel_values) is not list or not 1 <= len(channel_values) <= 64:
            _error("INVALID_SNAPSHOT_CHANNEL_COUNT")
        output_keys = set(item["channel_key"] for item in template["outputs"])
        local_channel_keys = set()
        for channel in channel_values:
            required_channel = frozenset(("channel_id", "channel_key"))
            _strict_optional_dict(channel, required_channel,
                                  frozenset(("binding_revision", "enabled")),
                                  "INVALID_SNAPSHOT_CHANNEL_FIELDS")
            _strict_identifier(channel["channel_id"], "channel_id")
            _strict_identifier(channel["channel_key"], "channel_key")
            binding_revision = channel.get("binding_revision", 1)
            if type(binding_revision) is not int or not 1 <= binding_revision <= MAX_COUNTER:
                _error("INVALID_SNAPSHOT_BINDING_REVISION")
            channel_enabled = channel.get("enabled", True)
            if type(channel_enabled) is not bool:
                _error("INVALID_SNAPSHOT_CHANNEL_ENABLED")
            if channel["channel_id"] in channels_seen:
                _error("DUPLICATE_SNAPSHOT_CHANNEL_ID")
            if channel["channel_key"] in local_channel_keys or channel["channel_key"] not in output_keys:
                _error("INVALID_SNAPSHOT_CHANNEL_SELECTION")
            channels_seen.add(channel["channel_id"])
            local_channel_keys.add(channel["channel_key"])
        total_channels += len(channel_values)
        if total_channels > max_channels:
            _error("SNAPSHOT_CHANNEL_CAPACITY_EXCEEDED")
    return root


validate_snapshot = strict_snapshot_validate
validate_snapshot_payload = strict_snapshot_validate
verify_envelope = verify_control_envelope
sign_envelope = sign_control_envelope


__all__ = (
    "ALLOWED_KINDS", "CONTROL_MANIFEST_SCHEMA", "RELEASE_OFFER_SCHEMA",
    "ControlEnvelope", "ControlEnvelopeError", "ControlManifest",
    "ControlReleaseOffer",
    "ControlRuntimeError", "MAX_COUNTER", "MAX_CONTROL_KEY_LENGTH",
    "MAX_ENVELOPE_BYTES", "MAX_GRANT_TOKEN_LENGTH", "MAX_MANIFEST_BYTES",
    "MAX_NODE_LENGTH", "MAX_NONCE_LENGTH",
    "MAX_PAYLOAD_LENGTH", "MAX_SIGNING_BYTES", "MIN_CONTROL_KEY_LENGTH",
    "PROTOCOL_VERSION", "canonical_signing_bytes", "hmac_sha256",
    "fixed_download_path", "fixed_release_manifest_path", "hmac_sha256",
    "parse_control_manifest", "parse_desired_message", "parse_release_offer",
    "sha256_payload", "sign_control_envelope", "sign_envelope",
    "strict_snapshot_validate", "validate_snapshot", "validate_snapshot_payload",
    "verify_control_envelope", "verify_control_manifest", "verify_envelope",
    "verify_release_offer", "verify_snapshot_envelope",
)
