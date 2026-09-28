"""Real PostgreSQL proof for provisional water EC without global activation."""

# ruff: noqa: F401,F811 -- shared disposable-DB fixtures
import json
import time
from pathlib import Path

import psycopg
import pytest
from test_mqtt_admin_postgres import db
from test_sensor_config_journal import config, journal

from huahai_iot.mqtt_storage import MQTTStoreRejected
from huahai_iot.mqtt_v2_storage import ChannelMQTTStore, process_channel_once
from huahai_iot.sensor_configuration import GatewayConfiguration


ROOT = Path(__file__).resolve().parents[2]


def test_field_unverified_water_ec_stores_suspect_but_other_truth_does_not(db, journal):
    repository, station, gateway, node = journal
    spec = config(node).model_dump(mode="json")
    device = spec["devices"][0]
    device["modbus_address"] = 2
    device["template"]["blocks"] = [
        {"block_id": "both", "function": 3, "start": 0, "count": 1}
    ]
    output = device["template"]["outputs"][0]
    output.update(metric_code=41204, unit="μS/cm", data_type="s16", byte_order="AB",
                  scale=1, offset=0, reject_negative=True)
    device["template"]["outputs"] = [output]
    device["channels"] = [{"channel_id": "water-ec-1", "channel_key": output["channel_key"],
                           "binding_revision": 1, "enabled": True}]
    repository.save(gateway, GatewayConfiguration.model_validate(spec), 0, "field-ec")
    with psycopg.connect(db[0]) as connection:
        connection.execute((ROOT / "sql/postgresql/sensor_config/004_channel_telemetry.sql").read_text())
        connection.execute(
            "UPDATE iot.stations SET station_type='MIXED',data_truth='FIELD_UNVERIFIED',"
            "source_type='ADMIN_MANAGED' WHERE station_id=%s", (station,),
        )
        status = connection.execute(
            "SELECT registry_status FROM iot.metric_definitions WHERE code=41204"
        ).fetchone()[0]
    assert status == "PENDING_CONFIRMATION"

    def ingress_connection():
        connection = psycopg.connect(db[0])
        connection.execute("SET ROLE huahai_mqtt")
        return connection

    def worker_connection():
        connection = psycopg.connect(db[0])
        connection.execute("SET ROLE huahai_worker")
        return connection

    store = ChannelMQTTStore(ingress_connection, authorize_offer=lambda *_: True,
                             allow_device=True)
    # This test isolates metric policy after the separately tested device
    # identity/admission boundary has resolved the authenticated source.
    store._source = lambda _cursor, _node: (gateway, station, "DEVICE")

    def sample(message):
        return f"huahai/v1/devices/{node}/telemetry", json.dumps({
            "schema": "HH-MQTT-v2", "message_id": message,
            "payload": {
                "node_id": node, "channel_id": "water-ec-1", "config_epoch": 1,
                "config_revision": 1, "binding_revision": 1, "metric_code": 41204,
                "observed_at_ms": int(time.time() * 1000), "value": 2,
                "raw_frame_hex": "02030200027d85",
            },
        }).encode()

    assert store.accept_raw(*sample("field-ec-one"))["status"] == "QUEUED"
    worker = ChannelMQTTStore(worker_connection, authorize_offer=lambda *_: True)
    writer = type("Writer", (), {"write_channel": lambda self, job: None})()
    assert process_channel_once(worker, writer)
    with psycopg.connect(db[0]) as connection:
        row = connection.execute(
            "SELECT state,frozen->>'quality',frozen->>'calibration_state',"
            "frozen->>'control_eligible' FROM iot.channel_ingest WHERE message_id='field-ec-one'"
        ).fetchone()
        unchanged = connection.execute(
            "SELECT registry_status FROM iot.metric_definitions WHERE code=41204"
        ).fetchone()[0]
        connection.execute(
            "UPDATE iot.stations SET data_truth='FIELD_VERIFIED' WHERE station_id=%s", (station,)
        )
    assert row == ("STORED", "SUSPECT", "UNVERIFIED", "false")
    assert unchanged == "PENDING_CONFIRMATION"
    with pytest.raises(MQTTStoreRejected, match="V2_METRIC_UNAVAILABLE"):
        store.accept_raw(*sample("field-ec-unreviewed-context"))
