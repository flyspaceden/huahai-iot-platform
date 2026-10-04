"""Isolated PostgreSQL v2 channel identity, old bindings and receipt verification."""

# ruff: noqa: F811 -- imported pytest fixtures
import json
import time
from pathlib import Path

import psycopg
import pytest
from test_mqtt_admin_postgres import db  # noqa: F401
from test_sensor_config_journal import config, journal  # noqa: F401

from huahai_iot.mqtt_storage import MQTTStoreRejected
from huahai_iot.mqtt_v2_storage import ChannelMQTTStore, process_channel_once
from huahai_iot.sensor_configuration import GatewayConfiguration


@pytest.fixture
def channel_setup(db, journal):
    repo, station, gateway, node = journal
    spec = config(node).model_dump(mode="json")
    second = json.loads(json.dumps(spec["devices"][0]))
    second["asset_id"] = "probe-2"
    second["point_id"] = "plot-2"
    second["modbus_address"] = 2
    second["channels"][0]["channel_id"] = "temperature-2"
    spec["devices"].append(second)
    repo.save(gateway, GatewayConfiguration.model_validate(spec), 0, "v2-setup")
    root = Path(__file__).resolve().parents[2]
    with psycopg.connect(db[0]) as c:
        c.execute((root / "sql/postgresql/sensor_config/004_channel_telemetry.sql").read_text())
        c.execute("UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_id=%s", (gateway,))
        c.execute(
            """INSERT INTO iot.mqtt_identities(gateway_id,node_id,username,client_id,status,sync_status,
          source_policy,credential_version,expires_at) VALUES(%s,%s,%s,%s,'ACTIVE','SYNCED','TEST_ONLY',1,
          now()+interval '1 day')""",
            (gateway, node, node, node),
        )

    def factory():
        conn = psycopg.connect(db[0])
        conn.execute("SET ROLE huahai_mqtt")
        return conn

    def worker_factory():
        conn = psycopg.connect(db[0])
        conn.execute("SET ROLE huahai_worker")
        return conn

    store = ChannelMQTTStore(factory, authorize_offer=lambda *_: True)
    worker = ChannelMQTTStore(worker_factory, authorize_offer=lambda *_: True)
    return repo, store, worker, gateway, node, spec


def packet(
    node,
    *,
    message="v2-1",
    channel="temperature-1",
    revision=1,
    frame="010304011a0000da08",
    observed=None,
    value=28.2,
):
    body = dict(
        schema="HH-MQTT-v2",
        message_id=message,
        payload=dict(
            node_id=node,
            channel_id=channel,
            config_epoch=1,
            config_revision=revision,
            binding_revision=1,
            metric_code=41301,
            observed_at_ms=observed or int(time.time() * 1000),
            value=value,
            raw_frame_hex=frame,
        ),
    )
    return f"huahai/v1/devices/{node}/telemetry", json.dumps(body).encode()


def test_two_channels_same_time_and_same_channel_same_time_do_not_overwrite(db, channel_setup):
    _, store, _, _, node, _ = channel_setup
    from huahai_iot.mqtt_v2 import crc16

    frame = bytes.fromhex("020304011a0000")
    frame = (frame + crc16(frame)).hex()
    now = int(time.time() * 1000)
    for message, channel, raw in [
        ("a", "temperature-1", "010304011a0000da08"),
        ("b", "temperature-2", frame),
        ("c", "temperature-1", "010304011a0000da08"),
    ]:
        assert (
            store.accept_raw(*packet(node, message=message, channel=channel, frame=raw, observed=now))[
                "status"
            ]
            == "QUEUED"
        )
    with psycopg.connect(db[0]) as c:
        rows = c.execute("SELECT stream_key,storage_ts_ms,observed_at_ms FROM iot.channel_ingest").fetchall()
        assert len(rows) == 3 and len({(r[0], r[1]) for r in rows}) == 3
        assert {r[2] for r in rows} == {now}


def test_receipt_stored_only_after_successful_worker_and_retry_stable(db, channel_setup):
    _, store, worker, _, node, _ = channel_setup
    sample = packet(node)
    first = store.accept_raw(*sample)
    assert first["status"] == "QUEUED"
    assert store.accept_raw(*sample) == first

    class Failed:
        def write_channel(self, _):
            raise RuntimeError("isolated writer failure")

    with pytest.raises(RuntimeError):
        process_channel_once(worker, Failed())
    assert store.pending_receipts()[0]["payload"]["status"] == "QUEUED"
    with psycopg.connect(db[0]) as c:
        c.execute("UPDATE iot.channel_ingest SET lease_until=now()-interval '1 second'")
    writes = []

    class Writer:
        def write_channel(self, job):
            writes.append(job)

    assert process_channel_once(worker, Writer())
    assert store.pending_receipts()[0]["payload"]["status"] == "STORED"
    assert store.accept_raw(*sample)["status"] == "STORED"
    assert len(writes) == 1


@pytest.mark.parametrize("kind", ["AQUACULTURE", "CROP", "LIVESTOCK", "POULTRY", "LAB", "MIXED"])
def test_registered_soil_channel_ingestion_is_independent_of_business_category(db, channel_setup, kind):
    _, store, worker, gateway, node, _ = channel_setup
    with psycopg.connect(db[0]) as c:
        c.execute(
            "UPDATE iot.stations SET station_type=%s WHERE station_id="
            "(SELECT station_id FROM iot.gateways WHERE gateway_id=%s)",
            (kind, gateway),
        )
    sample = packet(node, message="category-independent")
    assert store.accept_raw(*sample)["status"] == "QUEUED"
    writes = []

    class Writer:
        def write_channel(self, job):
            writes.append(job)

    assert process_channel_once(worker, Writer())
    assert store.accept_raw(*sample)["status"] == "STORED"
    assert writes[0]["frozen"]["quality"] == "SUSPECT"
    assert writes[0]["frozen"]["calibration_state"] == "UNVERIFIED"
    assert writes[0]["frozen"]["control_eligible"] is False


def test_old_config_buffer_uses_original_binding_and_bad_value_rejected(channel_setup):
    repo, store, _, gateway, node, spec = channel_setup
    spec["devices"][0]["modbus_address"] = 3
    spec["devices"][0]["channels"][0]["binding_revision"] = 2
    repo.save(gateway, GatewayConfiguration.model_validate(spec), 1, "edit-address")
    assert store.accept_raw(*packet(node))["status"] == "QUEUED"
    with pytest.raises(MQTTStoreRejected, match="V2_VALUE_MISMATCH"):
        store.accept_raw(*packet(node, message="wrong", value=100))
    with pytest.raises(MQTTStoreRejected, match="V2_BINDING_MISMATCH"):
        store.accept_raw(*packet(node, message="wrong-version", revision=2))


def test_offered_config_and_current_identity_are_required(db, channel_setup):
    _, store, _, gateway, node, _ = channel_setup
    store.authorize_offer = lambda *_: False
    with pytest.raises(MQTTStoreRejected, match="V2_CONFIGURATION_NOT_OFFERED"):
        store.accept_raw(*packet(node))
    store.authorize_offer = lambda *_: True
    store.accept_raw(*packet(node))
    with psycopg.connect(db[0]) as c:
        c.execute("UPDATE iot.mqtt_identities SET status='REVOKED' WHERE gateway_id=%s", (gateway,))
    with pytest.raises(MQTTStoreRejected, match="SOURCE_ADMISSION_DENIED"):
        store.accept_raw(*packet(node))


def test_admin_latest_uses_projection_and_history_keeps_004_fallback(db, channel_setup):
    repo, store, worker, gateway, node, _spec = channel_setup
    from huahai_iot.mqtt_v2 import crc16

    now = int(time.time() * 1000)
    for message_id, value, observed in (
        ("admin-old", 28.2, now - 60_000),
        ("admin-new", 29.0, now - 30_000),
    ):
        value_tenths = int(round(value * 10))
        frame = bytes((1, 3, 4, value_tenths >> 8, value_tenths & 0xFF, 0, 0))
        frame = (frame + crc16(frame)).hex()
        store.accept_raw(
            *packet(
                node,
                message=message_id,
                value=value,
                observed=observed,
                frame=frame,
            )
        )
    process_channel_once(worker, type("Writer", (), {"write_channel": lambda self, job: None})())
    process_channel_once(worker, type("Writer", (), {"write_channel": lambda self, job: None})())
    station = repo.repository.get_gateway(str(gateway)).station_id
    station_record = repo.repository.get_station(str(station))

    def admin_read(statement, params=()):
        return repo.repository._protected_rpc(
            "gateway.read",
            statement,
            params,
            organization_id=station_record.organization_id,
            station_id=str(station),
        )

    # 004 remains usable in a minimal install before 009 is present.
    fallback = admin_read(
        "SELECT admin_rpc.channel_telemetry(%s::uuid)",
        (gateway,),
    )
    assert len(fallback) == 1 and fallback[0]["message_id"] == "admin-new"

    root = Path(__file__).resolve().parents[2]
    with psycopg.connect(db[0]) as connection:
        connection.execute((root / "sql/postgresql/sensor_config/005_measurement_points.sql").read_text())
        migration = (root / "sql/postgresql/sensor_config/009_channel_public_read.sql").read_text()
        connection.execute(
            "\n".join(line for line in migration.splitlines() if not line.lstrip().startswith("\\"))
        )

    projected = admin_read(
        "SELECT admin_rpc.channel_telemetry(%s::uuid)",
        (gateway,),
    )
    assert len(projected) == 1 and projected[0]["message_id"] == "admin-new"

    # Explicit history windows retain the bounded 004 historical path.
    history = admin_read(
        "SELECT admin_rpc.channel_telemetry(%s::uuid,%s,%s,%s,%s)",
        (gateway, None, now - 90_000, 10, now),
    )
    assert {item["message_id"] for item in history} == {"admin-old", "admin-new"}
