"""Durable control-plane orchestration for gateway configuration offers.

This module is the side-effect boundary between a device-control transport and
the durable repository.  It deliberately does not open sockets, write a
database, or generate credentials.  Callers inject a key vault, an MQTT
publisher, an optional short-lived download-grant issuer, and a repository
whose methods commit their own bounded state transitions before publishing.

The device-control topics are intentionally narrower than the legacy telemetry
topics::

    huahai/control/v1/devices/{node}/{hello,desired,ack,reported}

An offer contains a signed, <=4 KiB manifest and a fixed HTTPS *path*; it does
not contain the configuration body.  A grant token, when supplied by the
injected issuer, is included only in the transient publish bytes and the
repository receives its SHA-256 hash.  A successful offer publish is still not
an applied-device acknowledgement.  ACK acceptance and reported-state
advancement remain authoritative repository decisions.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final, Literal, Protocol

from .config_control import ControlEnvelope, ControlEnvelopeError, sign_control_envelope

ControlChannel = Literal["hello", "desired", "ack", "reported", "diagnostic"]
ControlStatus = Literal[
    "RECEIVED",
    "VALIDATED",
    "APPLYING",
    "APPLIED",
    "APPLIED_WITH_WARNINGS",
    "REJECTED",
    "FAILED",
    "ROLLED_BACK",
]

CONTROL_TOPIC_PREFIX: Final = "huahai/control/v1/devices"
DOWNLOAD_PATH_TEMPLATE: Final = "/api/iot/control/v1/devices/{node}/configuration/{revision}/payload"
MAX_NODE_LENGTH: Final = 64
MAX_NONCE_LENGTH: Final = 128
MAX_BOOT_ID_LENGTH: Final = 128
MAX_MANIFEST_BYTES: Final = 4 * 1024
MAX_CONFIG_PAYLOAD_BYTES: Final = 32 * 1024
MAX_CAPABILITIES_BYTES: Final = 4 * 1024
MAX_ACK_ERROR_LENGTH: Final = 128
MAX_GRANT_TOKEN_LENGTH: Final = 512
MAX_COUNTER: Final = (1 << 63) - 1

_NODE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z")
_NONCE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
_BOOT_ID_RE = _NONCE_RE
_HASH_RE = re.compile(r"[0-9a-f]{64}\Z")
_GRANT_RE = re.compile(r"[!-~]{1,512}\Z")
_CHANNELS = frozenset(("hello", "desired", "ack", "reported", "diagnostic"))
_ACK_STATUSES = frozenset(
    (
        "RECEIVED",
        "VALIDATED",
        "APPLYING",
        "APPLIED",
        "APPLIED_WITH_WARNINGS",
        "REJECTED",
        "FAILED",
        "ROLLED_BACK",
    )
)
_HELLO_FIELDS = frozenset(
    ("node", "epoch", "boot_nonce", "boot_id", "reported_revision", "reported_hash", "capabilities")
)
_ACK_REQUIRED_FIELDS = frozenset(
    (
        "node",
        "epoch",
        "seq",
        "ack_seq",
        "nonce",
        "boot_id",
        "revision",
        "payload_sha256",
        "status",
    )
)
_ACK_FIELDS = _ACK_REQUIRED_FIELDS | {"error_code"}


class ConfigDispatchError(ValueError):
    """Stable, non-secret failure from the pure dispatch contract."""

    def __init__(self, reason_code: str):
        self.reason_code = reason_code
        super().__init__(reason_code)


def _token(value: object, *, field: str, pattern: re.Pattern[str], maximum: int) -> str:
    if type(value) is not str:
        raise ConfigDispatchError(f"INVALID_{field.upper()}_TYPE")
    if not value:
        raise ConfigDispatchError(f"EMPTY_{field.upper()}")
    if len(value) > maximum:
        raise ConfigDispatchError(f"{field.upper()}_TOO_LONG")
    if not value.isascii() or not pattern.fullmatch(value):
        raise ConfigDispatchError(f"INVALID_{field.upper()}")
    return value


def _node(value: object) -> str:
    return _token(value, field="node", pattern=_NODE_RE, maximum=MAX_NODE_LENGTH)


def _nonce(value: object) -> str:
    return _token(value, field="nonce", pattern=_NONCE_RE, maximum=MAX_NONCE_LENGTH)


def _boot_id(value: object) -> str:
    return _token(value, field="boot_id", pattern=_BOOT_ID_RE, maximum=MAX_BOOT_ID_LENGTH)


def _counter(value: object, *, field: str, minimum: int = 0) -> int:
    if type(value) is not int:
        raise ConfigDispatchError(f"INVALID_{field.upper()}_TYPE")
    if value < minimum:
        raise ConfigDispatchError(f"INVALID_{field.upper()}")
    if value > MAX_COUNTER:
        raise ConfigDispatchError(f"{field.upper()}_TOO_LARGE")
    return value


def _hash(value: object, *, field: str = "payload_sha256") -> str:
    if type(value) is not str:
        raise ConfigDispatchError(f"INVALID_{field.upper()}_TYPE")
    if not _HASH_RE.fullmatch(value):
        raise ConfigDispatchError(f"INVALID_{field.upper()}")
    return value


def _manifest_json(raw: bytes) -> dict[str, object]:
    def unique_pairs(pairs: list[tuple[object, object]]) -> dict[object, object]:
        result: dict[object, object] = {}
        for key, value in pairs:
            if key in result:
                raise ConfigDispatchError("DUPLICATE_MANIFEST_KEY")
            result[key] = value
        return result

    try:
        value = json.loads(raw.decode("ascii"), object_pairs_hook=unique_pairs)
    except ConfigDispatchError:
        raise
    except (UnicodeDecodeError, ValueError, TypeError) as exc:
        raise ConfigDispatchError("INVALID_MANIFEST") from exc
    if not isinstance(value, dict):
        raise ConfigDispatchError("INVALID_MANIFEST")
    return value


def control_topic(node: str, channel: ControlChannel) -> str:
    """Build one exact per-node control topic; wildcards are never accepted."""

    checked_node = _node(node)
    if type(channel) is not str or channel not in _CHANNELS:
        raise ConfigDispatchError("INVALID_CONTROL_CHANNEL")
    return f"{CONTROL_TOPIC_PREFIX}/{checked_node}/{channel}"


@dataclass(frozen=True, slots=True)
class ParsedControlTopic:
    node: str
    channel: ControlChannel


def parse_control_topic(topic: str) -> ParsedControlTopic:
    """Parse only an exact control topic, rejecting wildcards and extra paths."""

    if type(topic) is not str or len(topic) > 256 or not topic.isascii():
        raise ConfigDispatchError("INVALID_CONTROL_TOPIC")
    parts = topic.split("/")
    if len(parts) != 6 or tuple(parts[:4]) != ("huahai", "control", "v1", "devices"):
        raise ConfigDispatchError("INVALID_CONTROL_TOPIC")
    node = _node(parts[4])
    channel = parts[5]
    if channel not in _CHANNELS:
        raise ConfigDispatchError("INVALID_CONTROL_CHANNEL")
    return ParsedControlTopic(node=node, channel=channel)  # type: ignore[arg-type]


def control_acls(node: str) -> tuple[dict[str, object], ...]:
    """Return the least-privilege device ACLs for one exact node."""

    return (
        {
            "acltype": "publishClientSend",
            "topic": control_topic(node, "hello"),
            "allow": True,
        },
        {
            "acltype": "subscribeLiteral",
            "topic": control_topic(node, "desired"),
            "allow": True,
        },
        {
            "acltype": "publishClientReceive",
            "topic": control_topic(node, "desired"),
            "allow": True,
        },
        {
            "acltype": "publishClientSend",
            "topic": control_topic(node, "ack"),
            "allow": True,
        },
        {
            "acltype": "publishClientSend",
            "topic": control_topic(node, "reported"),
            "allow": True,
        },
        {
            "acltype": "publishClientSend",
            "topic": control_topic(node, "diagnostic"),
            "allow": True,
        },
    )


def fixed_download_path(node: str, revision: int) -> str:
    """Return the only configuration download path emitted by this module."""

    checked_node = _node(node)
    checked_revision = _counter(revision, field="revision", minimum=1)
    return DOWNLOAD_PATH_TEMPLATE.format(node=checked_node, revision=checked_revision)


@dataclass(frozen=True, slots=True)
class GatewayHello:
    node: str
    control_epoch: int
    boot_nonce: str
    boot_id: str
    reported_revision: int | None
    reported_hash: str | None
    capabilities: Mapping[str, object]

    @classmethod
    def from_mapping(cls, value: Mapping[str, object], *, expected_node: str | None = None) -> GatewayHello:
        if not isinstance(value, Mapping) or frozenset(value.keys()) != _HELLO_FIELDS:
            raise ConfigDispatchError("INVALID_HELLO_FIELDS")
        node = _node(value["node"])
        if expected_node is not None and node != _node(expected_node):
            raise ConfigDispatchError("HELLO_NODE_MISMATCH")
        reported_revision = value["reported_revision"]
        if reported_revision is not None:
            reported_revision = _counter(reported_revision, field="reported_revision")
        reported_hash = value["reported_hash"]
        if reported_hash is not None:
            reported_hash = _hash(reported_hash)
        if (reported_revision is None) != (reported_hash is None):
            raise ConfigDispatchError("INVALID_REPORTED_CONFIGURATION")
        capabilities = value["capabilities"]
        if not isinstance(capabilities, Mapping) or len(capabilities) > 64:
            raise ConfigDispatchError("INVALID_CAPABILITIES")
        try:
            encoded = json.dumps(
                capabilities, ensure_ascii=True, sort_keys=True, separators=(",", ":")
            ).encode("ascii")
        except (TypeError, ValueError, UnicodeEncodeError) as exc:
            raise ConfigDispatchError("INVALID_CAPABILITIES") from exc
        if len(encoded) > MAX_CAPABILITIES_BYTES:
            raise ConfigDispatchError("CAPABILITIES_TOO_LARGE")
        return cls(
            node=node,
            control_epoch=_counter(value["epoch"], field="epoch"),
            boot_nonce=_nonce(value["boot_nonce"]),
            boot_id=_boot_id(value["boot_id"]),
            reported_revision=reported_revision,
            reported_hash=reported_hash,
            capabilities=dict(capabilities),
        )


@dataclass(frozen=True, slots=True)
class ConfigAck:
    node: str
    control_epoch: int
    offer_seq: int
    ack_seq: int
    nonce: str
    boot_id: str
    revision: int
    payload_sha256: str
    status: ControlStatus
    error_code: str | None = None

    @classmethod
    def from_mapping(cls, value: Mapping[str, object], *, expected_node: str | None = None) -> ConfigAck:
        if not isinstance(value, Mapping) or frozenset(value.keys()) not in {
            _ACK_REQUIRED_FIELDS,
            _ACK_FIELDS,
        }:
            raise ConfigDispatchError("INVALID_ACK_FIELDS")
        node = _node(value["node"])
        if expected_node is not None and node != _node(expected_node):
            raise ConfigDispatchError("ACK_NODE_MISMATCH")
        status = value["status"]
        if type(status) is not str or status not in _ACK_STATUSES:
            raise ConfigDispatchError("INVALID_ACK_STATUS")
        error_code = value.get("error_code")
        if error_code is not None:
            error_code = _token(
                error_code,
                field="error_code",
                pattern=re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z"),
                maximum=MAX_ACK_ERROR_LENGTH,
            )
        return cls(
            node=node,
            control_epoch=_counter(value["epoch"], field="epoch"),
            offer_seq=_counter(value["seq"], field="seq"),
            ack_seq=_counter(value["ack_seq"], field="ack_seq"),
            nonce=_nonce(value["nonce"]),
            boot_id=_boot_id(value["boot_id"]),
            revision=_counter(value["revision"], field="revision", minimum=1),
            payload_sha256=_hash(value["payload_sha256"]),
            status=status,  # type: ignore[arg-type]
            error_code=error_code,
        )


@dataclass(frozen=True, slots=True)
class TrustedCompiledTarget:
    """A compiled target read from the immutable journal, not an inline draft."""

    gateway_id: str
    node: str
    revision: int
    payload: bytes
    payload_sha256: str

    def __post_init__(self) -> None:
        if type(self.gateway_id) is not str or not self.gateway_id or len(self.gateway_id) > 128:
            raise ConfigDispatchError("INVALID_GATEWAY_ID")
        checked_node = _node(self.node)
        checked_revision = _counter(self.revision, field="revision", minimum=1)
        if type(self.payload) is not bytes:
            raise ConfigDispatchError("INVALID_PAYLOAD_TYPE")
        if len(self.payload) > MAX_CONFIG_PAYLOAD_BYTES:
            raise ConfigDispatchError("CONFIG_PAYLOAD_TOO_LARGE")
        checked_hash = _hash(self.payload_sha256)
        if hashlib.sha256(self.payload).hexdigest() != checked_hash:
            raise ConfigDispatchError("TARGET_PAYLOAD_HASH_MISMATCH")
        object.__setattr__(self, "node", checked_node)
        object.__setattr__(self, "revision", checked_revision)
        object.__setattr__(self, "payload_sha256", checked_hash)


@dataclass(frozen=True, slots=True)
class ControlState:
    gateway_id: str
    node: str
    control_epoch: int
    current_boot_nonce: str
    boot_id: str
    next_seq: int
    last_ack_seq: int = -1
    reported_revision: int | None = None
    reported_hash: str | None = None

    def __post_init__(self) -> None:
        if type(self.gateway_id) is not str or not self.gateway_id or len(self.gateway_id) > 128:
            raise ConfigDispatchError("INVALID_GATEWAY_ID")
        object.__setattr__(self, "node", _node(self.node))
        object.__setattr__(self, "control_epoch", _counter(self.control_epoch, field="epoch"))
        object.__setattr__(self, "current_boot_nonce", _nonce(self.current_boot_nonce))
        object.__setattr__(self, "boot_id", _boot_id(self.boot_id))
        object.__setattr__(self, "next_seq", _counter(self.next_seq, field="next_seq", minimum=1))
        object.__setattr__(
            self, "last_ack_seq", _counter(self.last_ack_seq, field="last_ack_seq", minimum=-1)
        )
        if self.reported_revision is not None:
            object.__setattr__(
                self, "reported_revision", _counter(self.reported_revision, field="reported_revision")
            )
        if self.reported_hash is not None:
            object.__setattr__(self, "reported_hash", _hash(self.reported_hash))
        if (self.reported_revision is None) != (self.reported_hash is None):
            raise ConfigDispatchError("INVALID_REPORTED_CONFIGURATION")


@dataclass(frozen=True, slots=True)
class OfferManifest:
    node: str
    control_epoch: int
    nonce: str
    seq: int
    revision: int
    payload_sha256: str
    signature: str
    raw: bytes

    def __post_init__(self) -> None:
        if type(self.raw) is not bytes or len(self.raw) > MAX_MANIFEST_BYTES:
            raise ConfigDispatchError("MANIFEST_SIZE_EXCEEDED")
        body = _manifest_json(self.raw)
        expected = {
            "schema": "HH-CONTROL-MANIFEST-v1",
            "node": _node(self.node),
            "epoch": _counter(self.control_epoch, field="epoch"),
            "nonce": _nonce(self.nonce),
            "seq": _counter(self.seq, field="seq"),
            "kind": "CONFIG",
            "revision": _counter(self.revision, field="revision", minimum=1),
            "payload_sha256": _hash(self.payload_sha256),
            "signature": self.signature,
            "download_path": fixed_download_path(self.node, self.revision),
        }
        if body != expected:
            raise ConfigDispatchError("MANIFEST_FIELDS_INVALID")
        if type(self.signature) is not str or not _HASH_RE.fullmatch(self.signature):
            raise ConfigDispatchError("INVALID_SIGNATURE")

    def envelope(self) -> ControlEnvelope:
        """Return the exact CONFIG control envelope represented by this manifest."""

        return ControlEnvelope(
            node=self.node,
            epoch=self.control_epoch,
            nonce=self.nonce,
            seq=self.seq,
            kind="CONFIG",
            payload_sha256=self.payload_sha256,
            signature=self.signature,
        )

    def to_mapping(self) -> dict[str, object]:
        return dict(_manifest_json(self.raw))


@dataclass(frozen=True, slots=True)
class OfferReservation:
    gateway_id: str
    node: str
    control_epoch: int
    nonce: str
    seq: int
    revision: int
    payload_sha256: str
    offer_id: str | None = None
    manifest: OfferManifest | None = None

    def __post_init__(self) -> None:
        if type(self.gateway_id) is not str or not self.gateway_id or len(self.gateway_id) > 128:
            raise ConfigDispatchError("INVALID_GATEWAY_ID")
        object.__setattr__(self, "node", _node(self.node))
        object.__setattr__(self, "control_epoch", _counter(self.control_epoch, field="epoch"))
        object.__setattr__(self, "nonce", _nonce(self.nonce))
        object.__setattr__(self, "seq", _counter(self.seq, field="seq"))
        object.__setattr__(self, "revision", _counter(self.revision, field="revision", minimum=1))
        object.__setattr__(self, "payload_sha256", _hash(self.payload_sha256))
        if self.manifest is not None and (
            self.manifest.node,
            self.manifest.control_epoch,
            self.manifest.nonce,
            self.manifest.seq,
            self.manifest.revision,
            self.manifest.payload_sha256,
        ) != (
            self.node,
            self.control_epoch,
            self.nonce,
            self.seq,
            self.revision,
            self.payload_sha256,
        ):
            raise ConfigDispatchError("OFFER_MANIFEST_BINDING_MISMATCH")


@dataclass(frozen=True, slots=True)
class OfferRecord(OfferReservation):
    offer_id: str
    published_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class DownloadGrant:
    token: str = field(repr=False)
    expires_at: datetime

    def __post_init__(self) -> None:
        if type(self.token) is not str or not _GRANT_RE.fullmatch(self.token):
            raise ConfigDispatchError("INVALID_DOWNLOAD_GRANT")
        if len(self.token) > MAX_GRANT_TOKEN_LENGTH:
            raise ConfigDispatchError("DOWNLOAD_GRANT_TOO_LONG")
        if not isinstance(self.expires_at, datetime) or self.expires_at.tzinfo is None:
            raise ConfigDispatchError("DOWNLOAD_GRANT_EXPIRY_INVALID")

    @property
    def token_hash(self) -> str:
        return hashlib.sha256(self.token.encode("ascii")).hexdigest()


@dataclass(frozen=True, slots=True)
class AckResult:
    accepted: bool
    advanced: bool
    reason_code: str
    duplicate: bool = False


@dataclass(frozen=True, slots=True)
class OfferedConfiguration:
    gateway_id: str
    node: str
    control_epoch: int
    seq: int
    revision: int
    payload_sha256: str


@dataclass(frozen=True, slots=True)
class HelloResult:
    state: ControlState
    offer: OfferRecord | None
    published: bool
    reason_code: str


class ControlKeyVault(Protocol):
    def get_control_key(self, node: str) -> bytes: ...


class MqttPublisher(Protocol):
    def publish(self, topic: str, payload: bytes, *, qos: int, retain: bool) -> object: ...


class DownloadGrantIssuer(Protocol):
    def issue(self, *, node: str, revision: int, payload_sha256: str) -> DownloadGrant: ...


class DispatchRepository(Protocol):
    def register_hello(self, hello: GatewayHello) -> ControlState: ...

    def latest_desired(self, node: str) -> TrustedCompiledTarget | None: ...

    def get_download(self, node: str, revision: int, token_hash: str) -> TrustedCompiledTarget | None: ...

    def reserve_offer(
        self, *, node: str, control_epoch: int, nonce: str, revision: int, payload_sha256: str
    ) -> OfferReservation: ...

    def store_offer(self, reservation: OfferReservation, manifest: OfferManifest) -> OfferRecord: ...

    def store_download_grant(self, offer_id: str, token_hash: str, expires_at: datetime) -> None: ...

    def mark_offer_published(self, offer_id: str) -> None: ...

    def mark_offer_failed(self, offer_id: str, reason_code: str) -> None: ...

    def record_ack(self, ack: ConfigAck) -> AckResult: ...

    def offered_configuration(
        self, gateway_id: str, control_epoch: int, revision: int, payload_sha256: str
    ) -> OfferedConfiguration | None: ...

    def authorize_offer(
        self, cursor: Any, gateway_id: str, control_epoch: int, revision: int, payload_sha256: str
    ) -> bool: ...


def build_config_manifest(
    *,
    control_key: bytes,
    node: str,
    control_epoch: int,
    nonce: str,
    seq: int,
    revision: int,
    payload_sha256: str,
) -> OfferManifest:
    """Sign a config offer from a trusted compiled target's immutable hash."""

    checked_node = _node(node)
    checked_epoch = _counter(control_epoch, field="epoch")
    checked_nonce = _nonce(nonce)
    checked_seq = _counter(seq, field="seq")
    checked_revision = _counter(revision, field="revision", minimum=1)
    checked_hash = _hash(payload_sha256)
    envelope: ControlEnvelope = sign_control_envelope(
        control_key=control_key,
        node=checked_node,
        epoch=checked_epoch,
        nonce=checked_nonce,
        seq=checked_seq,
        kind="CONFIG",
        payload_sha256=checked_hash,
    )
    body = {
        "schema": "HH-CONTROL-MANIFEST-v1",
        "node": checked_node,
        "epoch": checked_epoch,
        "nonce": checked_nonce,
        "seq": checked_seq,
        "kind": "CONFIG",
        "revision": checked_revision,
        "payload_sha256": checked_hash,
        "signature": envelope.signature,
        "download_path": fixed_download_path(checked_node, checked_revision),
    }
    try:
        raw = json.dumps(body, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")
    except (TypeError, UnicodeEncodeError) as exc:
        raise ConfigDispatchError("INVALID_MANIFEST") from exc
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ConfigDispatchError("MANIFEST_SIZE_EXCEEDED")
    return OfferManifest(
        node=checked_node,
        control_epoch=checked_epoch,
        nonce=checked_nonce,
        seq=checked_seq,
        revision=checked_revision,
        payload_sha256=checked_hash,
        signature=envelope.signature,
        raw=raw,
    )


def _manifest_with_grant(manifest: OfferManifest, grant: DownloadGrant | None) -> bytes:
    if grant is None:
        return manifest.raw
    try:
        body = _manifest_json(manifest.raw)
        body = {"manifest": body, "download_grant": grant.token}
        raw = json.dumps(body, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")
    except (TypeError, UnicodeDecodeError, ValueError) as exc:
        raise ConfigDispatchError("INVALID_MANIFEST") from exc
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ConfigDispatchError("MANIFEST_SIZE_EXCEEDED")
    return raw


def _publisher_succeeded(result: object) -> bool:
    if result is True:
        return True
    if result is False or result is None:
        return False
    if hasattr(result, "rc") and result.rc != 0:
        return False
    is_published = getattr(result, "is_published", None)
    if callable(is_published):
        if is_published() is True:
            return True
        wait_for_publish = getattr(result, "wait_for_publish", None)
        if callable(wait_for_publish):
            wait_for_publish(timeout=5)
            return is_published() is True
        return False
    if is_published is True:
        return True
    wait = getattr(result, "wait", None)
    if callable(wait):
        return wait(timeout=5) is True
    return False


class ConfigDispatchService:
    """Coordinate hello -> durable offer -> publish and validated ACK paths."""

    def __init__(
        self,
        repository: DispatchRepository,
        *,
        key_vault: ControlKeyVault,
        publisher: MqttPublisher,
        download_grant_issuer: DownloadGrantIssuer | None = None,
    ) -> None:
        self.repository = repository
        self.key_vault = key_vault
        self.publisher = publisher
        self.download_grant_issuer = download_grant_issuer

    def handle_hello(
        self, topic: str, message: Mapping[str, object], *, state: ControlState | None = None
    ) -> HelloResult:
        parsed = parse_control_topic(topic)
        if parsed.channel != "hello":
            raise ConfigDispatchError("HELLO_TOPIC_REQUIRED")
        hello = GatewayHello.from_mapping(message, expected_node=parsed.node)
        state = state or self.repository.register_hello(hello)
        if (
            state.node != hello.node
            or state.control_epoch != hello.control_epoch
            or state.current_boot_nonce != hello.boot_nonce
            or state.boot_id != hello.boot_id
        ):
            raise ConfigDispatchError("HELLO_STATE_BINDING_MISMATCH")
        target = self.repository.latest_desired(hello.node)
        if target is None:
            return HelloResult(
                state=state,
                offer=None,
                published=False,
                reason_code="NO_DESIRED_CONFIGURATION",
            )
        if target.gateway_id != state.gateway_id or target.node != state.node:
            raise ConfigDispatchError("TARGET_GATEWAY_BINDING_MISMATCH")
        if state.reported_revision == target.revision and state.reported_hash == target.payload_sha256:
            return HelloResult(state=state, offer=None, published=False, reason_code="ALREADY_REPORTED")

        reservation = self.repository.reserve_offer(
            node=state.node,
            control_epoch=state.control_epoch,
            nonce=state.current_boot_nonce,
            revision=target.revision,
            payload_sha256=target.payload_sha256,
        )
        if reservation.manifest is None:
            try:
                key = self.key_vault.get_control_key(state.node)
                manifest = build_config_manifest(
                    control_key=key,
                    node=state.node,
                    control_epoch=state.control_epoch,
                    nonce=state.current_boot_nonce,
                    seq=reservation.seq,
                    revision=target.revision,
                    payload_sha256=target.payload_sha256,
                )
            except ConfigDispatchError:
                raise
            except ControlEnvelopeError as error:
                raise ConfigDispatchError("CONTROL_KEY_UNAVAILABLE") from error
            except Exception as error:
                raise ConfigDispatchError("CONTROL_KEY_UNAVAILABLE") from error
            offer = self.repository.store_offer(reservation, manifest)
        else:
            offer = OfferRecord(
                gateway_id=reservation.gateway_id,
                node=reservation.node,
                control_epoch=reservation.control_epoch,
                nonce=reservation.nonce,
                seq=reservation.seq,
                revision=reservation.revision,
                payload_sha256=reservation.payload_sha256,
                offer_id=reservation.offer_id or "",
                manifest=reservation.manifest,
            )
        if not offer.offer_id or offer.manifest is None:
            raise ConfigDispatchError("OFFER_RECORD_INVALID")
        if (
            offer.gateway_id,
            offer.node,
            offer.control_epoch,
            offer.nonce,
            offer.seq,
            offer.revision,
            offer.payload_sha256,
        ) != (
            state.gateway_id,
            state.node,
            state.control_epoch,
            state.current_boot_nonce,
            reservation.seq,
            target.revision,
            target.payload_sha256,
        ):
            raise ConfigDispatchError("OFFER_RECORD_BINDING_MISMATCH")

        grant = None
        if self.download_grant_issuer is not None:
            try:
                grant = self.download_grant_issuer.issue(
                    node=offer.node,
                    revision=offer.revision,
                    payload_sha256=offer.payload_sha256,
                )
                if not isinstance(grant, DownloadGrant):
                    raise ConfigDispatchError("INVALID_DOWNLOAD_GRANT")
            except ConfigDispatchError:
                raise
            except Exception as error:
                raise ConfigDispatchError("DOWNLOAD_GRANT_UNAVAILABLE") from error
            # 临时持久化故障保持原错误类型，由同一offer安全重投。
            self.repository.store_download_grant(offer.offer_id, grant.token_hash, grant.expires_at)

        published_payload = _manifest_with_grant(offer.manifest, grant)
        try:
            published = self.publisher.publish(
                control_topic(offer.node, "desired"), published_payload, qos=1, retain=False
            )
            if not _publisher_succeeded(published):
                raise RuntimeError("publisher rejected offer")
            self.repository.mark_offer_published(offer.offer_id)
        except Exception:
            with suppress(Exception):
                self.repository.mark_offer_failed(offer.offer_id, "PUBLISH_FAILED")
            return HelloResult(state=state, offer=offer, published=False, reason_code="PUBLISH_FAILED")
        return HelloResult(state=state, offer=offer, published=True, reason_code="OFFER_PUBLISHED")

    def handle_ack(self, topic: str, message: Mapping[str, object]) -> AckResult:
        parsed = parse_control_topic(topic)
        if parsed.channel != "ack":
            raise ConfigDispatchError("ACK_TOPIC_REQUIRED")
        ack = ConfigAck.from_mapping(message, expected_node=parsed.node)
        result = self.repository.record_ack(ack)
        if not isinstance(result, AckResult):
            raise ConfigDispatchError("ACK_RESULT_INVALID")
        return result


__all__ = [
    "AckResult",
    "ConfigAck",
    "ConfigDispatchError",
    "ConfigDispatchService",
    "ControlChannel",
    "ControlStatus",
    "ControlKeyVault",
    "ControlState",
    "DispatchRepository",
    "DownloadGrant",
    "DownloadGrantIssuer",
    "DOWNLOAD_PATH_TEMPLATE",
    "GatewayHello",
    "HelloResult",
    "MAX_MANIFEST_BYTES",
    "MqttPublisher",
    "OfferManifest",
    "OfferRecord",
    "OfferReservation",
    "OfferedConfiguration",
    "ParsedControlTopic",
    "TrustedCompiledTarget",
    "control_acls",
    "control_topic",
    "fixed_download_path",
    "parse_control_topic",
    "build_config_manifest",
]
