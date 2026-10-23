"""V1 replay uses server-owned receive-time interpretation, without a live DB."""

import json
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from test_worker import _FakeInbox, _FakeWriter, _tags

from huahai_iot.database import ClaimedInboxMessage, InboxStatus, message_fingerprint
from huahai_iot.metric_catalog import (
    MetricCatalogError,
    build_snapshot,
    catalog_scope,
    restore_binding_snapshot,
)
from huahai_iot.mqtt_ingest import MQTTIngestRunner
from huahai_iot.mqtt_payload_adapter import parse_mqtt_payload
from huahai_iot.mqtt_storage import FrozenMQTTBindingResolver, PostgresMQTTStore
from huahai_iot.protocol import Quality, SourceType
from huahai_iot.worker import InboxPayloadMismatch, TelemetryWorker

CODE, VERSION = 41206, "00000000-0000-0000-0000-000000000061"
TOPIC = "huahai/v1/devices/synthetic/telemetry"
NOW = datetime.now(UTC)


def catalog(maximum=2000, *, name="接收时目录名称", version=VERSION):
    return build_snapshot(
        [
            {
                "code": CODE,
                "name": name,
                "unit": "mg/L",
                "value_type": "NUMBER",
                "registry_status": "ACTIVE",
                "version_id": version,
                "version_no": 2,
                "metadata": {},
                "valid_min": 0,
                "valid_max": maximum,
            }
        ]
    )


def wire(value=1500):
    return json.dumps(
        {
            "schema": "HH-MQTT-v1",
            "message_id": "sample",
            "payload": {
                "code": CODE,
                "type": "json",
                "data": {
                    "node_id": "synthetic",
                    "timestamp": int(NOW.timestamp()),
                    "value": value,
                },
            },
        }
    ).encode()


def claimed(message):
    return ClaimedInboxMessage(
        message_id=str(uuid4()),
        trace_id=str(uuid4()),
        fingerprint=message_fingerprint(message),
        node_id=message.node_id,
        metric_code=message.code,
        source_type=message.source_type,
        quality=message.quality,
        time_source=message.time_source,
        raw_json=message.raw_json,
        status=InboxStatus.PROCESSING,
        attempts=1,
        received_at=datetime.fromtimestamp(message.received_at, UTC),
        lease_until=NOW + timedelta(minutes=5),
    )


class FrozenCursor:
    def __init__(self, frozen):
        self.frozen = frozen

    def execute(self, sql, params):
        self.sql = sql

    def fetchone(self):
        if "SELECT metric_snapshot" in self.sql:
            return ({"runtime_binding": self.frozen},)
        return (
            _tags(None).__dict__
            if hasattr(_tags(None), "__dict__")
            else {field: getattr(_tags(None), field) for field in _tags(None).__dataclass_fields__},
        )


def resolver(monkeypatch, frozen):
    result = FrozenMQTTBindingResolver(
        lambda: pytest.fail("no real DB"), lambda _: pytest.fail("no fallback")
    )

    @contextmanager
    def transaction():
        yield FrozenCursor(frozen)

    monkeypatch.setattr(result.store, "_transaction", transaction)
    return result


@pytest.mark.parametrize("value", [6.8, 1500])
def test_worker_uses_receive_time_frozen_name_sanity_and_version(monkeypatch, value):
    accepted = catalog()
    message = parse_mqtt_payload(
        TOPIC,
        wire(value),
        source_type=SourceType.TEST_GENERATOR,
        received_at=int(NOW.timestamp()),
        metric_catalog=accepted,
    ).message
    assert message.quality == Quality.GOOD
    record = claimed(message)
    inbox, writer = _FakeInbox([record]), _FakeWriter()
    frozen = accepted.get(CODE).freeze()
    with catalog_scope(catalog(5, name="后来的不相干目录")):
        report = TelemetryWorker(inbox, writer, resolver(monkeypatch, frozen)).process_once()
    assert report.processed == 1 and not report.failures
    restored = writer.calls[0][0]
    assert restored.metric.name == "接收时目录名称" and restored.quality == Quality.GOOD
    assert restored.value == value and message_fingerprint(restored) == record.fingerprint
    assert report.persisted[0].metric == "接收时目录名称"


def test_frozen_binding_checksum_and_original_raw_fingerprint_are_still_verified():
    accepted = catalog()
    frozen = accepted.get(CODE).freeze()
    broken = {**frozen, "metric_name": "篡改"}
    with pytest.raises(MetricCatalogError, match="METRIC_FROZEN_BINDING_INVALID"):
        restore_binding_snapshot(broken)
    message = parse_mqtt_payload(
        TOPIC,
        wire(),
        source_type=SourceType.TEST_GENERATOR,
        received_at=int(NOW.timestamp()),
        metric_catalog=accepted,
    ).message
    record = claimed(message)
    with pytest.raises(InboxPayloadMismatch):
        TelemetryWorker._restore_and_verify(
            replace(record, fingerprint="0" * 64), metric_catalog=restore_binding_snapshot(frozen)
        )


class V1Cursor:
    rowcount = 1

    def __init__(self, *, locked_version=VERSION):
        self.locked_version, self.result, self.writes = locked_version, None, []

    def execute(self, sql, params=()):
        if "SELECT i.source_policy" in sql:
            self.result = (
                "TEST_ONLY",
                "synthetic",
                "synthetic",
                "ACTIVE",
                "SYNCED",
                NOW + timedelta(days=1),
                "ACTIVE",
                "ACTIVE",
                "ACTIVE",
                "TEST_ONLY",
                "TEST_GENERATOR",
                False,
                "TEST_ONLY",
                1,
            )
        elif "SELECT i.gateway_id::text,i.credential_version" in sql:
            self.result = [
                (
                    "gateway",
                    1,
                    "org",
                    "station",
                    "station-code",
                    "gateway-code",
                    "sensor",
                    "sensor-code",
                    "AQUACULTURE",
                    "calibration",
                    NOW + timedelta(days=1),
                    {"definition": {"current_version_id": self.locked_version, "unit": "mg/L"}},
                )
            ]
        elif "INSERT INTO iot.mqtt_received" in sql:
            self.writes.append("received")
            self.result = ("receive-id",)
        elif "INSERT INTO iot.ingest_messages" in sql:
            self.writes.append("inbox")
            self.result = None
        elif "INSERT INTO iot.mqtt_bindings" in sql:
            self.writes.append("binding")
            self.frozen = json.loads(params[-1])["runtime_binding"]
            self.result = None
        elif "INSERT INTO iot.mqtt_receipts" in sql:
            self.writes.append("receipt")
        elif sql.startswith("SELECT") or sql.lstrip().startswith("UPDATE"):
            self.result = None
        else:
            raise AssertionError(sql)

    def fetchone(self):
        return self.result

    def fetchall(self):
        return self.result


def test_v1_transaction_loads_once_and_freezes_the_same_snapshot_used_for_quality(monkeypatch):
    snapshots = [catalog(1000), catalog(5, name="较新目录")]
    cursor, calls = V1Cursor(), []

    def load(current):
        calls.append(current)
        return snapshots[len(calls) - 1]

    target = PostgresMQTTStore(lambda: pytest.fail("no DB"), metric_catalog_loader=load)

    @contextmanager
    def transaction():
        yield cursor

    monkeypatch.setattr(target, "_transaction", transaction)
    assert target.accept_raw(TOPIC, wire(6.8))["status"] == "QUEUED"
    assert calls == [cursor] and cursor.frozen["catalog_hash"] == snapshots[0].catalog_hash
    assert cursor.frozen["physical_sanity"] == [0.0, 1000.0]


def test_v1_catalog_change_after_parse_is_retryable_and_never_durably_rejected_or_acked(monkeypatch):
    cursor = V1Cursor(locked_version="changed")
    target = PostgresMQTTStore(lambda: pytest.fail("no DB"), metric_catalog_loader=lambda _: catalog())

    @contextmanager
    def transaction():
        yield cursor

    monkeypatch.setattr(target, "_transaction", transaction)
    client = Mock()
    with pytest.raises(MetricCatalogError, match="V1_METRIC_CATALOG_CHANGED"):
        MQTTIngestRunner(client, target).process_one(
            SimpleNamespace(topic=TOPIC, payload=wire(6.8), qos=1, retain=False, mid=1)
        )
    assert cursor.writes == []
    client.ack.assert_not_called()
