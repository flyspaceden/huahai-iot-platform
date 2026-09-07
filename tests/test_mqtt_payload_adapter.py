import json

import pytest

from huahai_iot.mqtt_payload_adapter import parse_mqtt_payload
from huahai_iot.protocol import ProtocolValidationError, SourceType, TimeSource

TOPIC = "huahai/v1/devices/pilot-ed1-001/telemetry"
NOW = 1788628207


def envelope():
    return {
        "schema": "HH-MQTT-v1",
        "message_id": "ed1-001-0001",
        "payload": {
            "code": 41206,
            "type": "json",
            "data": {
                "node_id": "pilot-ed1-001",
                "timestamp": NOW,
                "value": 6.8,
            },
        },
    }


def parse(data=None, *, topic=TOPIC, received_at=NOW):
    payload = (
        json.dumps(envelope() if data is None else data).encode() if not isinstance(data, bytes) else data
    )
    return parse_mqtt_payload(topic, payload, source_type=SourceType.TEST_GENERATOR, received_at=received_at)


def test_valid_protocol_and_server_source():
    result = parse()
    assert result.node_id == "pilot-ed1-001"
    assert result.message_id == "ed1-001-0001"
    assert result.message.value == 6.8
    assert result.message.source_type is SourceType.TEST_GENERATOR
    assert len(result.payload_hash) == 64


def test_hash_ignores_envelope_id_whitespace_key_order_and_receive_time():
    data = envelope()
    first = parse(data)
    data["message_id"] = "another-id"
    second = parse(json.dumps(data, sort_keys=True, indent=2).encode(), received_at=NOW + 50)
    assert first.payload_hash == second.payload_hash
    data["payload"]["data"]["value"] = 7
    assert parse(data).payload_hash != first.payload_hash


def test_missing_timestamp_hash_stable_without_fabricated_clock():
    data = envelope()
    del data["payload"]["data"]["timestamp"]
    first, second = parse(data), parse(data, received_at=NOW + 5)
    assert first.payload_hash == second.payload_hash
    assert first.message.time_source is TimeSource.SERVER_RECEIVE
    assert first.message.timestamp != second.message.timestamp


@pytest.mark.parametrize(
    "topic",
    [
        "huahai/v1/devices/+/telemetry",
        "huahai/v1/devices/a/b/telemetry",
        TOPIC + "/",
        TOPIC + "\n",
        "huahai/v1/devices/node/receipts",
        "huahai/v1/devices/ /telemetry",
    ],
)
def test_reject_topics(topic):
    with pytest.raises(ProtocolValidationError, match="invalid_mqtt_topic"):
        parse(topic=topic)


@pytest.mark.parametrize("message_id", ["", "a/b", "a+", "a#", " a", "a\n", "a" * 129, 1, None])
def test_reject_invalid_message_id(message_id):
    data = envelope()
    data["message_id"] = message_id
    with pytest.raises(ProtocolValidationError, match="invalid_message_id"):
        parse(data)


@pytest.mark.parametrize("node", ["other-node", " pilot-ed1-001 "])
def test_reject_node_mismatch(node):
    data = envelope()
    data["payload"]["data"]["node_id"] = node
    with pytest.raises(ProtocolValidationError, match="mqtt_node_mismatch"):
        parse(data)


@pytest.mark.parametrize(
    "raw",
    [
        b"[]",
        b"{}{}",
        b"\xff",
        b'{"schema":1,"schema":2}',
        b'{"a":{"x":1,"x":2}}',
        b'{"a":NaN}',
        b'{"a":1e999}',
        b'{"a":Infinity}',
        b"[" * 1500 + b"]" * 1500,
    ],
)
def test_bad_json(raw):
    with pytest.raises(ProtocolValidationError):
        parse(raw)


def test_reject_size_in_utf8_bytes():
    with pytest.raises(ProtocolValidationError, match="mqtt_payload_too_large"):
        parse(b" " * 4097)
    wire = json.dumps(envelope()).encode()
    assert parse(wire + b" " * (4096 - len(wire))).message.value == 6.8


def test_reject_unknown_envelope_and_legacy():
    data = envelope()
    data["source_type"] = "DEVICE"
    with pytest.raises(ProtocolValidationError, match="invalid_mqtt_envelope"):
        parse(data)
    with pytest.raises(ProtocolValidationError, match="invalid_mqtt_envelope"):
        parse(envelope()["payload"])
    data = envelope()
    data["schema"] = "HH-v2.1-legacy"
    with pytest.raises(ProtocolValidationError, match="unsupported_mqtt_schema"):
        parse(data)


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("timestamp", NOW * 1000, "future_timestamp"),
        ("value", True, "invalid_value_type"),
    ],
)
def test_reuses_protocol_validation(field, value, reason):
    data = envelope()
    data["payload"]["data"][field] = value
    with pytest.raises(ProtocolValidationError, match=reason):
        parse(data)


def test_unknown_metric_and_invalid_unicode():
    data = envelope()
    data["payload"]["code"] = 49999
    with pytest.raises(ProtocolValidationError, match="unknown_production_code"):
        parse(data)
    data = envelope()
    data["payload"]["extra"] = "\ud800"
    with pytest.raises(ProtocolValidationError, match="invalid_json"):
        parse(data)
