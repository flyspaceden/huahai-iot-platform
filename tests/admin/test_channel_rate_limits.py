"""The v2 planned message rate must fit actual broker admission policy."""

# ruff: noqa: F401,F811 -- shared isolated fixtures
import copy
from pathlib import Path

import psycopg
from test_channel_telemetry import channel_setup
from test_control_pipeline import acknowledgement, control_setup, hello
from test_mqtt_admin_postgres import db
from test_sensor_config_journal import journal

from huahai_iot.config_dispatch import control_topic
from huahai_iot.mqtt_rate_limit import PostgresMQTTRateLimiter
from huahai_iot.sensor_configuration import GatewayConfiguration


def limiter(database):
    with psycopg.connect(database[0]) as c:
        c.execute(
            (
                Path(__file__).resolve().parents[2]
                / "sql/postgresql/sensor_config/010_channel_rate_limits.sql"
            ).read_text()
        )

    def connection():
        c = psycopg.connect(database[0])
        c.execute("SET ROLE huahai_mqtt")
        return c

    return PostgresMQTTRateLimiter(connection, channel_configuration=True)


def test_unapplied_config_keeps_legacy_60_per_minute(control_setup, db):
    _, _, _, _, _, _, node, _ = control_setup
    rate = limiter(db)
    topic = f"huahai/v1/devices/{node}/telemetry"
    assert all(rate.check(topic).allowed for _ in range(60))
    assert rate.check(topic).reason_code == "RATE_LIMIT"


def test_applied_64_channel_plan_has_bounded_derived_quota(control_setup, db):
    config, _, _, service, sent, gateway, node, spec = control_setup
    base = copy.deepcopy(spec["devices"][0])
    base["template"]["template_id"] = "quota-template"
    output = base["template"]["outputs"][0]
    base["template"]["outputs"] = [{**output, "channel_key": f"temp-{i}"} for i in range(4)]
    spec["devices"] = []
    for index in range(16):
        device = copy.deepcopy(base)
        device.update(asset_id=f"quota-{index}", point_id=f"p-{index}", modbus_address=index + 1)
        device["channels"] = [
            {
                "channel_id": f"quota-{index}-{i}",
                "channel_key": f"temp-{i}",
                "binding_revision": 1,
                "enabled": True,
            }
            for i in range(4)
        ]
        spec["devices"].append(device)
    config.save(gateway, GatewayConfiguration.model_validate(spec), 1, "quota-plan")
    service.handle_hello(control_topic(node, "hello"), hello(node))
    service.handle_ack(control_topic(node, "ack"), acknowledgement(node, sent[0][1]["manifest"]))
    rate = limiter(db)
    topic = f"huahai/v1/devices/{node}/telemetry"
    assert all(rate.check(topic).allowed for _ in range(65))
    with psycopg.connect(db[0]) as c:
        size = c.execute(
            "SELECT cardinality(accepted_at) FROM iot.channel_rate_buckets WHERE gateway_id=%s", (gateway,)
        ).fetchone()[0]
        assert size == 65
