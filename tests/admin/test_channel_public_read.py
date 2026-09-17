"""Public v2 channel projection checks, including isolated PostgreSQL proof."""

# ruff: noqa: F401,F811 -- imported pytest fixtures are injected by name

from __future__ import annotations

import json
import time
from pathlib import Path

import psycopg
import pytest
from test_mqtt_admin_postgres import db  # noqa: F401
from test_sensor_config_journal import config, journal  # noqa: F401

from huahai_iot.channel_read import ChannelReadRepository
from huahai_iot.mqtt_v2 import crc16
from huahai_iot.mqtt_v2_storage import ChannelMQTTStore, process_channel_once
from huahai_iot.sensor_configuration import GatewayConfiguration

ROOT = Path(__file__).resolve().parents[2]


def _packet(
    node: str,
    *,
    channel_id: str,
    address: int,
    value_tenths: int,
    observed_at_ms: int,
    message_id: str,
    revision: int = 1,
) -> tuple[str, bytes]:
    frame_without_crc = bytes(
        (address, 3, 4, value_tenths >> 8, value_tenths & 0xFF, 0, 0)
    )
    frame = frame_without_crc + crc16(frame_without_crc)
    payload = {
        "schema": "HH-MQTT-v2",
        "message_id": message_id,
        "payload": {
            "node_id": node,
            "channel_id": channel_id,
            "config_epoch": 1,
            "config_revision": revision,
            "binding_revision": 1,
            "metric_code": 41301,
            "observed_at_ms": observed_at_ms,
            "value": value_tenths / 10,
            "raw_frame_hex": frame.hex(),
        },
    }
    return (
        f"huahai/v1/devices/{node}/telemetry",
        json.dumps(payload, separators=(",", ":")).encode("utf-8"),
    )


@pytest.fixture
def public_channel_setup(db, journal):
    config_repo, station, gateway, node = journal
    spec = config(node).model_dump(mode="json")
    second = json.loads(json.dumps(spec["devices"][0]))
    second["asset_id"] = "probe-2"
    second["point_id"] = "plot-2"
    second["modbus_address"] = 2
    second["channels"][0]["channel_id"] = "temperature-2"
    spec["devices"].append(second)
    config_repo.save(gateway, GatewayConfiguration.model_validate(spec), 0, "public-read")
    with psycopg.connect(db[0]) as connection:
        connection.execute((ROOT / "sql/postgresql/sensor_config/004_channel_telemetry.sql").read_text())
        connection.execute((ROOT / "sql/postgresql/sensor_config/005_measurement_points.sql").read_text())
        migration = (ROOT / "sql/postgresql/sensor_config/009_channel_public_read.sql").read_text()
        migration = "\n".join(
            line for line in migration.splitlines() if not line.lstrip().startswith("\\")
        )
        connection.execute(migration)
        connection.execute("UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_id=%s", (gateway,))
        connection.execute(
            "INSERT INTO iot.mqtt_identities(gateway_id,node_id,username,client_id,status,sync_status,"
            "source_policy,credential_version,expires_at) VALUES(%s,%s,%s,%s,'ACTIVE','SYNCED',"
            "'TEST_ONLY',1,now()+interval '1 day') ON CONFLICT DO NOTHING",
            (gateway, node, node, node),
        )
        station_code = connection.execute(
            "SELECT station_code FROM iot.stations WHERE station_id=%s", (station,)
        ).fetchone()[0]

    def ingress_connection():
        connection = psycopg.connect(db[0])
        connection.execute("SET ROLE huahai_mqtt")
        return connection

    def worker_connection():
        connection = psycopg.connect(db[0])
        connection.execute("SET ROLE huahai_worker")
        return connection

    store = ChannelMQTTStore(ingress_connection, authorize_offer=lambda *_: True)
    worker = ChannelMQTTStore(worker_connection, authorize_offer=lambda *_: True)
    return station, station_code, gateway, node, store, worker, db


def _store_packet(store, worker, packet):
    store.accept_raw(*packet)
    assert process_channel_once(worker, type("Writer", (), {"write_channel": lambda self, job: None})())


def test_public_read_keeps_same_metric_channels_and_ignores_late_latest(
    public_channel_setup,
):
    station, station_code, gateway, node, store, worker, db = public_channel_setup
    now = int(time.time() * 1000)
    _store_packet(
        store, worker,
        _packet(
            node,
            channel_id="temperature-1",
            address=1,
            value_tenths=282,
            observed_at_ms=now - 120_000,
            message_id="public-old",
        ),
    )
    _store_packet(
        store, worker,
        _packet(
            node,
            channel_id="temperature-1",
            address=1,
            value_tenths=290,
            observed_at_ms=now - 30_000,
            message_id="public-new",
        ),
    )
    _store_packet(
        store, worker,
        _packet(
            node,
            channel_id="temperature-2",
            address=2,
            value_tenths=275,
            observed_at_ms=now - 60_000,
            message_id="public-second",
        ),
    )
    # A late packet is materialized but cannot replace the newest observed
    # value for channel-1.
    _store_packet(
        store, worker,
        _packet(
            node,
            channel_id="temperature-1",
            address=1,
            value_tenths=250,
            observed_at_ms=now - 180_000,
            message_id="public-late",
        ),
    )
    def public_connection():
        connection = psycopg.connect(db[0])
        connection.execute("SET ROLE huahai_runtime")
        return connection

    reader = ChannelReadRepository(public_connection)
    assert reader.read(station_code, max_points_per_channel=3)["active_v2_nodes"] == []
    assert reader.read(station_code, max_points_per_channel=3)["latest"] == []
    with psycopg.connect(db[0]) as connection:
        connection.execute(
            "UPDATE iot.sensor_configuration_state SET sync_status='APPLIED',reported_revision=1 "
            "WHERE gateway_id=%s",
            (gateway,),
        )
    result = reader.read(station_code, max_points_per_channel=3)
    latest = {item["channel_id"]: item for item in result["latest"]}
    assert set(latest) == {"temperature-1", "temperature-2"}
    assert latest["temperature-1"]["metric_code"] == latest["temperature-2"]["metric_code"] == 41301
    assert latest["temperature-1"]["value"] == 29.0
    assert latest["temperature-2"]["value"] == 27.5
    assert result["active_v2_nodes"] == [node]
    assert len([item for item in result["trends"] if item["channel_id"] == "temperature-1"]) == 3
    assert all("raw_json" not in item and "canonical_payload" not in item for item in result["latest"])

    with psycopg.connect(db[0]) as connection:
        connection.execute("SET ROLE huahai_runtime")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute("SELECT * FROM iot.channel_ingest")


def test_public_read_accepts_station_uuid_and_requires_stored_rows(public_channel_setup):
    station, _station_code, _gateway, node, store, worker, db = public_channel_setup
    now = int(time.time() * 1000)
    packet = _packet(
        node,
        channel_id="temperature-1",
        address=1,
        value_tenths=282,
        observed_at_ms=now,
        message_id="public-uuid",
    )
    store.accept_raw(*packet)

    def public_connection():
        connection = psycopg.connect(db[0])
        connection.execute("SET ROLE huahai_runtime")
        return connection

    reader = ChannelReadRepository(public_connection)
    assert reader.read(str(station))["latest"] == []
    process_channel_once(worker, type("Writer", (), {"write_channel": lambda self, job: None})())
    # A STORED observation without a reported configuration is valid durable
    # evidence but is not exposed as current dashboard data.
    assert reader.read(str(station))["latest"] == []
    with psycopg.connect(db[0]) as connection:
        connection.execute(
            "UPDATE iot.sensor_configuration_state SET sync_status='APPLIED',reported_revision=1 "
            "WHERE gateway_id=%s",
            (_gateway,),
        )
    assert reader.read(str(station))["latest"][0]["channel_id"] == "temperature-1"


def test_public_latest_uses_reported_enabled_revision_and_keeps_old_until_ack(
    public_channel_setup,
    journal,
):
    station, station_code, gateway, node, store, worker, db = public_channel_setup
    config_repo, _station, _gateway, _node = journal
    now = int(time.time() * 1000)
    _store_packet(
        store,
        worker,
        _packet(
            node,
            channel_id="temperature-1",
            address=1,
            value_tenths=282,
            observed_at_ms=now,
            message_id="reported-revision-one",
        ),
    )

    def public_connection():
        connection = psycopg.connect(db[0])
        connection.execute("SET ROLE huahai_runtime")
        return connection

    reader = ChannelReadRepository(public_connection)
    with psycopg.connect(db[0]) as connection:
        connection.execute(
            "UPDATE iot.sensor_configuration_state SET sync_status='APPLIED',reported_revision=1 "
            "WHERE gateway_id=%s",
            (gateway,),
        )
    assert {item["channel_id"] for item in reader.read(station_code)["latest"]} == {"temperature-1"}

    # A period-only edit is persisted through the real repository, which leaves
    # the desired target WAITING_DEVICE while reported revision 1 remains live.
    current = json.loads(config_repo.get(gateway)["payload"])
    period_edit = json.loads(json.dumps(current))
    period_edit["devices"][0]["interval_seconds"] = 60
    period_result = config_repo.save(
        gateway,
        GatewayConfiguration.model_validate(
            {key: value for key, value in period_edit.items() if key not in {"schema", "revision"}}
        ),
        1,
        "period-edit",
    )
    assert period_result["revision"] == 2 and period_result["sync_status"] == "WAITING_DEVICE"
    assert config_repo.get(gateway)["reported_revision"] == 1

    # A revision-2 sample may be STORED before its report/ACK.  A projection
    # keyed only by gateway/channel would incorrectly replace the still-current
    # revision-1 latest row.
    _store_packet(
        store,
        worker,
        _packet(
            node,
            channel_id="temperature-1",
            address=1,
            value_tenths=290,
            observed_at_ms=now - 2_000,
            message_id="reported-revision-two",
            revision=2,
        ),
    )
    current_latest = reader.read(station_code)["latest"]
    assert current_latest[0]["config_revision"] == 1

    with psycopg.connect(db[0]) as connection:
        connection.execute(
            "UPDATE iot.sensor_configuration_state SET reported_revision=2, sync_status='FAILED' "
            "WHERE gateway_id=%s",
            (gateway,),
        )
    changed_latest = reader.read(station_code)["latest"]
    assert changed_latest[0]["config_revision"] == 2
    assert {item["config_revision"] for item in reader.read(station_code)["trends"]} == {1, 2}

    # Disable the currently reported channel through the real repository.  A
    # desired-but-unreported revision still leaves revision 2 visible.
    current = json.loads(config_repo.get(gateway)["payload"])
    disabled = json.loads(json.dumps(current))
    disabled["devices"][0]["channels"][0]["enabled"] = False
    disabled_result = config_repo.save(
        gateway,
        GatewayConfiguration.model_validate(
            {key: value for key, value in disabled.items() if key not in {"schema", "revision"}}
        ),
        2,
        "disable-current",
    )
    assert disabled_result["sync_status"] == "WAITING_DEVICE"
    assert {item["channel_id"] for item in reader.read(station_code)["latest"]} == {"temperature-1"}

    with psycopg.connect(db[0]) as connection:
        connection.execute(
            "UPDATE iot.sensor_configuration_state SET reported_revision=3, sync_status='FAILED' "
            "WHERE gateway_id=%s",
            (gateway,),
        )
    assert reader.read(station_code)["latest"] == []


def test_public_read_sql_has_narrow_runtime_rpc_and_observed_time_ordering():
    sql = (ROOT / "sql/postgresql/sensor_config/009_channel_public_read.sql").read_text()
    assert "CREATE OR REPLACE FUNCTION service_rpc.sensor_channel_public_read" in sql
    assert "TO huahai_runtime" in sql
    assert "state = 'STORED'" in sql
    assert "observed_at_ms DESC, storage_ts_ms DESC, event_id DESC" in sql
    assert "active_v2_nodes" in sql
    assert 'version.revision = state.reported_revision' in sql
    assert "sensor_configuration_versions" in sql
    assert "channel_public_latest" in sql
    assert "CHANNEL_READ_TOO_MANY_CHANNELS" in sql
    assert "observed_at_ms BETWEEN greatest" in sql
    assert "state.sync_status = 'APPLIED'" not in sql
    assert "config_revision)" in sql
    assert "ON iot.channel_public_latest TO huahai_runtime" not in sql
    assert "ON iot.channel_ingest TO huahai_runtime" not in sql
    assert "GRANT SELECT,INSERT,UPDATE ON iot.channel_public_latest TO huahai_channel_read_rpc_owner" in sql
    assert "raw_json" not in sql
