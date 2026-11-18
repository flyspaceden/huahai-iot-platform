"""Full logged-in HTTP flow: template -> point -> config -> edit, on real PG."""

# ruff: noqa: F401,F811 -- shared disposable fixtures
from pathlib import Path

import psycopg
from fastapi.testclient import TestClient
from test_mqtt_admin_postgres import db
from test_sensor_catalog import draft
from test_sensor_catalog_integration import catalog

from huahai_iot_admin.api import AdminSettings, create_admin_app
from huahai_iot_admin.postgres_repository import PostgresAdminRepository


def test_logged_in_operator_can_create_and_edit_without_second_approval(catalog):
    _, org, station, gateway, database = catalog
    root = Path(__file__).resolve().parents[2]
    with psycopg.connect(database[0]) as c:
        for name in (
            "004_channel_telemetry.sql", "005_measurement_points.sql", "006_sensor_documents.sql",
            "019_configuration_metric_preflight.sql",
        ):
            text = (root / "sql/postgresql/sensor_config" / name).read_text()
            c.execute("\n".join(line for line in text.splitlines() if not line.startswith("\\")))
        login_name = c.execute(
            "SELECT login_name FROM iam.admin_users WHERE display_name='MQTT tester'"
        ).fetchone()[0]
        node = c.execute("SELECT node_id FROM iot.gateways WHERE gateway_id=%s", (gateway,)).fetchone()[0]
    repo = PostgresAdminRepository(connect_factory=lambda: psycopg.connect(database[1]))
    client = TestClient(
        create_admin_app(
            repository=repo, settings=AdminSettings(require_login_mfa=False, sensor_config_enabled=True)
        ),
        base_url="https://iot-admin.huahainongke.com",
    )
    prefix = "/api/iot/admin/v1"
    assert client.get(prefix + f"/gateways/{gateway}/configuration").status_code == 401
    response = client.post(
        prefix + "/auth/login",
        json={"login_name": login_name, "password": "mqtt-local-integration-only"},
        headers={"Origin": "https://iot-admin.huahainongke.com"},
    )
    assert response.status_code == 200, response.text
    token = response.json()["data"]["csrf_token"]

    def post(path, body, key):
        result = client.post(
            prefix + path,
            json=body,
            headers={
                "Origin": "https://iot-admin.huahainongke.com",
                "X-CSRF-Token": token,
                "Idempotency-Key": key,
            },
        )
        assert result.status_code in (200, 201), result.text
        return result.json()["data"]

    source = draft(organization_id=org).model_dump(mode="json")
    created = post("/sensor-model-templates/drafts", source, "draft")
    published = post(
        f"/sensor-model-templates/drafts/{created['draft_id']}/publish",
        {"expected_revision": 1, "confirmed": True},
        "publish",
    )
    point = post("/measurement-points", {"station_id": station, "name": "一号棚"}, "point")
    target = {
        "node_id": node,
        "buses": [{"bus_id": "rs485-1"}],
        "devices": [
            {
                "asset_id": "http-probe",
                "point_id": point["point_id"],
                "bus_id": "rs485-1",
                "modbus_address": 1,
                "interval_seconds": 30,
                "template": published["template"],
                "channels": [
                    {"channel_id": "http-temperature", "channel_key": "soil_temperature_c"},
                    {"channel_id": "http-moisture", "channel_key": "soil_moisture_percent"},
                ],
            }
        ],
    }
    preview = post(
        f"/gateways/{gateway}/configuration/preview", {"desired": target, "expected_revision": 0}, "preview"
    )
    assert preview["device_applied"] is False
    saved = post(f"/gateways/{gateway}/configuration", {"desired": target, "expected_revision": 0}, "save")
    assert saved["revision"] == 1 and saved["reported_revision"] is None
    target["devices"][0]["interval_seconds"] = 60
    edited = post(f"/gateways/{gateway}/configuration", {"desired": target, "expected_revision": 1}, "edit")
    assert edited["revision"] == 2 and edited["sync_status"] == "WAITING_DEVICE"
    assert client.get(prefix + "/sensor-documents").status_code == 200
    assert client.get(prefix + f"/gateways/{gateway}/channel-telemetry").json()["data"] == []
    # Session cookies alone cannot bypass CSRF on the new API surface.
    assert (
        client.post(
            prefix + "/measurement-points", json={"station_id": station, "name": "缺少CSRF"}
        ).status_code
        == 403
    )
