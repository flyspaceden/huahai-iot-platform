"""New numeric metrics through real V2 parsing/decoding and a fake durable inbox."""

import json
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pydantic import ValidationError
from test_metric_catalog import CODE, VERSION, output, row

from huahai_iot.metric_catalog import MetricCatalogError, build_snapshot, catalog_scope
from huahai_iot.mqtt_ingest import MQTTIngestRunner, load_ingest_metric_catalog
from huahai_iot.mqtt_storage import MQTTStoreRejected
from huahai_iot.mqtt_v2 import crc16, parse_v2, resolve_sample
from huahai_iot.mqtt_v2_storage import ChannelMQTTStore
from huahai_iot.sensor_configuration import ConfigurationError, GatewayConfiguration

GATEWAY, STATION = "gateway", "station"
NOW = int(datetime.now(UTC).timestamp() * 1000)
TOPIC = "huahai/v1/devices/synthetic/telemetry"


def configuration():
    return {
        "node_id": "synthetic",
        "buses": [{"bus_id": "bus"}],
        "devices": [
            {
                "asset_id": "asset",
                "point_id": "point",
                "bus_id": "bus",
                "modbus_address": 1,
                "interval_seconds": 30,
                "template": {
                    "template_id": "synthetic-only",
                    "version": 1,
                    "source_ref": "synthetic:catalog-test",
                    "blocks": [{"block_id": "read", "function": 3, "start": 0, "count": 1}],
                    "outputs": [output()],
                },
                "channels": [{"channel_id": "channel", "channel_key": "synthetic", "binding_revision": 1}],
            }
        ],
    }


def packet(value=42):
    prefix = bytes([1, 3, 2]) + value.to_bytes(2, "big")
    return json.dumps(
        {
            "schema": "HH-MQTT-v2",
            "message_id": "synthetic-message",
            "payload": {
                "node_id": "synthetic",
                "channel_id": "channel",
                "config_epoch": 1,
                "config_revision": 1,
                "binding_revision": 1,
                "metric_code": CODE,
                "observed_at_ms": NOW,
                "value": float(value),
                "raw_frame_hex": (prefix + crc16(prefix)).hex(),
            },
        }
    ).encode()


class Cursor:
    def __init__(self, *, version_id=VERSION, registry_status="ACTIVE"):
        self.version_id, self.registry_status = version_id, registry_status
        self.result, self.frozen, self.writes = None, None, []

    def execute(self, sql, params=()):
        if "SELECT canonical_payload,payload_hash,station_id" in sql:
            self.result = (
                json.dumps({**configuration(), "schema": "configuration", "revision": 1}),
                "immutable-config-hash",
                STATION,
                "synthetic",
            )
        elif "SELECT d.unit,d.registry_status,s.data_truth" in sql:
            self.result = ("synthetic-unit", self.registry_status, "TEST_ONLY", self.version_id)
        elif "INSERT INTO iot.channel_stream_clock" in sql:
            self.result = (NOW,)
            self.writes.append("clock")
        elif "INSERT INTO iot.channel_ingest" in sql:
            self.frozen = json.loads(params[5])
            self.result = ("event",)
            self.writes.append("inbox")
        elif "INSERT INTO iot.channel_receipts" in sql:
            self.result = None
            self.writes.append("receipt")
        elif (
            sql.startswith("SELECT pg_advisory")
            or "FROM iot.channel_ingest" in sql
            or "FROM iot.mqtt_received" in sql
        ):
            self.result = None
        else:
            raise AssertionError(sql)

    def fetchone(self):
        return self.result


def store(monkeypatch, snapshot, *, cursor=None, loader=None):
    import huahai_iot.mqtt_v2_storage as module

    cursor = cursor or Cursor()
    loaded = []

    def load(current):
        assert current is cursor
        loaded.append(current)
        return snapshot

    target = ChannelMQTTStore(
        lambda: pytest.fail("不访问实际DB"),
        authorize_offer=lambda *_: True,
        metric_catalog_loader=loader or load,
    )
    monkeypatch.setattr(target, "_source", lambda *_: (GATEWAY, STATION, "TEST_GENERATOR"))
    monkeypatch.setattr(module, "collection_provenance", lambda *args, **kwargs: None)

    @contextmanager
    def transaction():
        yield cursor

    monkeypatch.setattr(target, "_transaction", transaction)
    return target, cursor, loaded


def test_real_v2_parser_decoder_and_fake_inbox_freeze_exact_runtime_version(monkeypatch):
    snapshot = build_snapshot([row()])
    target, cursor, loaded = store(monkeypatch, snapshot)
    assert target.accept_raw(TOPIC, packet())["status"] == "QUEUED"
    assert len(loaded) == 1 and cursor.writes == ["clock", "inbox", "receipt"]
    assert cursor.frozen["value"] == 42 and cursor.frozen["unit"] == "synthetic-unit"
    assert cursor.frozen["metric_version_id"] == VERSION
    assert cursor.frozen["catalog_hash"] == snapshot.catalog_hash
    assert cursor.frozen["quality"] == "SUSPECT" and cursor.frozen["calibration_state"] == "UNVERIFIED"
    assert cursor.frozen["control_eligible"] is False


@pytest.mark.parametrize("status", ["PENDING_CONFIRMATION", "DEPRECATED"])
def test_unenabled_or_deprecated_metric_never_reaches_the_durable_inbox(monkeypatch, status):
    target, cursor, _ = store(monkeypatch, build_snapshot([row(registry_status=status)]))
    with pytest.raises(MQTTStoreRejected):
        target.accept_raw(TOPIC, packet())
    assert cursor.writes == [] and cursor.frozen is None


def test_actual_selected_input_rechecks_current_version_before_any_write(monkeypatch):
    target, cursor, _ = store(monkeypatch, build_snapshot([row()]), cursor=Cursor(version_id="changed"))
    with pytest.raises(MetricCatalogError, match="V2_METRIC_CATALOG_CHANGED"):
        target.accept_raw(TOPIC, packet())
    assert cursor.writes == []


def test_background_store_loads_fresh_snapshot_instead_of_inheriting_old_context(monkeypatch):
    active = build_snapshot([row()])
    disabled = build_snapshot([row(registry_status="DEPRECATED")])
    target, cursor, loaded = store(monkeypatch, disabled)
    with catalog_scope(active), pytest.raises(MQTTStoreRejected):
        target.accept_raw(TOPIC, packet())
    assert len(loaded) == 1 and cursor.writes == []


def test_registry_loader_failure_cannot_fallback_or_acknowledge_a_new_input(monkeypatch):
    def unavailable(_cursor):
        raise RuntimeError("private connection error")

    target, cursor, _ = store(monkeypatch, build_snapshot([row()]), loader=unavailable)
    client = Mock()
    with pytest.raises(MetricCatalogError, match="METRIC_CATALOG_UNAVAILABLE"):
        MQTTIngestRunner(client, target).process_one(
            SimpleNamespace(topic=TOPIC, payload=packet(), qos=1, retain=False, mid=1)
        )
    client.ack.assert_not_called()
    assert cursor.writes == []


def test_cli_loader_uses_only_the_canonical_runtime_rpc_and_fails_closed():
    class ReadCursor:
        def execute(self, sql):
            assert sql == "SELECT iot.runtime_metric_catalog()"

        def fetchone(self):
            return ([row()],)

    assert load_ingest_metric_catalog(ReadCursor()).get_metric(CODE) is not None

    class MissingCursor(ReadCursor):
        def fetchone(self):
            return None

    with pytest.raises(MetricCatalogError, match="METRIC_CATALOG_UNAVAILABLE"):
        load_ingest_metric_catalog(MissingCursor())


def test_cli_and_application_snapshots_use_the_same_supported_weather_family():
    value = row()
    value["metadata"]["execution_contract"]["source_family"] = "WEATHER_OBSERVED"

    class ReadCursor:
        def execute(self, sql):
            assert sql == "SELECT iot.runtime_metric_catalog()"

        def fetchone(self):
            return ([value],)

    snapshot = load_ingest_metric_catalog(ReadCursor())
    expected = build_snapshot([value], supported_source_families=("WATER", "WEATHER_OBSERVED"))
    assert snapshot.catalog_hash == expected.catalog_hash
    assert snapshot.get(CODE).rule_sources == ("WEATHER_OBSERVED",)
    assert snapshot.get_metric(CODE) is not None


@pytest.mark.parametrize("value", [None, {}, "[]"])
def test_cli_catalog_rpc_rejects_non_array_without_falling_back(value):
    cursor = SimpleNamespace(execute=lambda _: None, fetchone=lambda: (value,))
    with pytest.raises(MetricCatalogError, match="METRIC_CATALOG_UNAVAILABLE"):
        load_ingest_metric_catalog(cursor)


def test_updated_sanity_applies_to_future_decode_and_does_not_mutate_frozen_old_input(monkeypatch):
    first = build_snapshot([row()])
    target, cursor, _ = store(monkeypatch, first)
    target.accept_raw(TOPIC, packet())
    old = dict(cursor.frozen)
    stricter = build_snapshot([row(valid_max=40, version_no=2)])
    target, cursor, _ = store(monkeypatch, stricter)
    with pytest.raises(MQTTStoreRejected, match="DECODED_VALUE_INVALID"):
        target.accept_raw(TOPIC, packet())
    assert cursor.writes == [] and old["value"] == 42 and old["metric_version"] == 1


def test_archived_unselected_disabled_channel_does_not_grant_current_publish_or_sample_access():
    body = configuration()
    body["devices"][0]["template"]["outputs"].append(output(channel_key="old", metric_code=41256))
    active = build_snapshot([row(), row(code=41256, registry_status="DEPRECATED")])
    with pytest.raises(ValidationError):
        GatewayConfiguration.model_validate(body, context={"metric_catalog": active})
    archived = GatewayConfiguration.model_validate(
        body, context={"metric_catalog": active, "catalog_archive": True}
    )
    result = resolve_sample(parse_v2(TOPIC, packet()), archived, now_ms=NOW, metric_catalog=active)
    assert result["metric_code"] == CODE
    disabled = build_snapshot(
        [row(registry_status="DEPRECATED"), row(code=41256, registry_status="DEPRECATED")]
    )
    with pytest.raises(ConfigurationError):
        resolve_sample(parse_v2(TOPIC, packet()), archived, now_ms=NOW, metric_catalog=disabled)
