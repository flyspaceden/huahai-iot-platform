"""Strict HH-MQTT-v1 framing around the unchanged v2.1 observation parser."""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from typing import Any

from .metric_catalog import MetricCatalogSnapshot
from .protocol import ProtocolMessage, ProtocolValidationError, SourceType, parse_jsonl_line

MAX_MQTT_PAYLOAD_BYTES = 4096
_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_TOPIC = re.compile(r"huahai/v1/devices/([A-Za-z0-9_-]{1,128})/telemetry\Z")


@dataclass(frozen=True, slots=True)
class MQTTPayload:
    node_id: str
    message_id: str
    payload_hash: str
    message: ProtocolMessage


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ProtocolValidationError("duplicate_json_key", "JSON object contains duplicate keys")
        result[key] = value
    return result


def _reject_constant(_value: str) -> None:
    raise ProtocolValidationError("non_finite_number", "JSON numbers must be finite")


def _finite_float(value: str) -> float:
    parsed = float(value)
    if not math.isfinite(parsed):
        _reject_constant(value)
    return parsed


def parse_mqtt_payload(
    topic: str,
    payload: bytes,
    *,
    source_type: SourceType,
    received_at: int | None = None,
    metric_catalog: MetricCatalogSnapshot | None = None,
) -> MQTTPayload:
    """Validate one MQTT PUBLISH; never infer a legacy schema or trust wire source.

    The caller supplies source_type from the registered identity. The hash is
    over canonical *wire payload*, before timestamp fallback or value coercion,
    so retries remain stable even when the device has no clock. Object ordering
    and JSON whitespace are ignored; distinct wire value types remain distinct.
    """
    match = _TOPIC.fullmatch(topic) if isinstance(topic, str) else None
    if match is None:
        raise ProtocolValidationError("invalid_mqtt_topic", "expected a registered telemetry topic")
    if not isinstance(payload, bytes):
        raise ProtocolValidationError("invalid_mqtt_payload", "MQTT payload must be bytes")
    if len(payload) > MAX_MQTT_PAYLOAD_BYTES:
        raise ProtocolValidationError("mqtt_payload_too_large", "MQTT payload exceeds 4096 bytes")
    try:
        envelope = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
            parse_float=_finite_float,
        )
    except UnicodeDecodeError as exc:
        raise ProtocolValidationError("invalid_utf8", "MQTT payload must be UTF-8") from exc
    except (ValueError, RecursionError) as exc:
        if isinstance(exc, ProtocolValidationError):
            raise
        raise ProtocolValidationError("invalid_json", "MQTT payload must be one JSON object") from exc
    if not isinstance(envelope, dict) or set(envelope) != {"schema", "message_id", "payload"}:
        raise ProtocolValidationError("invalid_mqtt_envelope", "expected schema, message_id and payload only")
    if envelope["schema"] != "HH-MQTT-v1":
        raise ProtocolValidationError("unsupported_mqtt_schema", "only HH-MQTT-v1 is enabled")
    message_id = envelope["message_id"]
    if not isinstance(message_id, str) or _IDENTIFIER.fullmatch(message_id) is None:
        raise ProtocolValidationError(
            "invalid_message_id", "message_id requires 1-128 ASCII letters/digits/_/-"
        )
    inner = envelope["payload"]
    if not isinstance(inner, dict):
        raise ProtocolValidationError("invalid_mqtt_inner_payload", "payload must be a v2.1 object")
    try:
        canonical = json.dumps(
            inner, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        encoded = canonical.encode("utf-8")
    except (ValueError, UnicodeEncodeError, RecursionError) as exc:
        raise ProtocolValidationError("invalid_json", "payload cannot be represented as UTF-8 JSON") from exc
    message = parse_jsonl_line(
        encoded + b"\n",
        source_type=source_type,
        received_at=received_at,
        max_line_bytes=MAX_MQTT_PAYLOAD_BYTES + 1,
        metric_catalog=metric_catalog,
    )
    node_id = match.group(1)
    # Compare the actual wire node too: the base parser trims whitespace for
    # legacy callers, but MQTT identity routing must never normalize aliases.
    if inner["data"]["node_id"] != node_id or message.node_id != node_id:
        raise ProtocolValidationError("mqtt_node_mismatch", "topic and payload nodes must match exactly")
    return MQTTPayload(node_id, message_id, hashlib.sha256(encoded).hexdigest(), message)
