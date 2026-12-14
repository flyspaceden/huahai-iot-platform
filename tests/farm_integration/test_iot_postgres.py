"""Exercise the real restricted role against the task-only PostgreSQL instance."""
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from huahai_iot_admin.farm_read import FarmIotReader
from huahai_iot_farm.local_fixture import LOCAL_IDS, LOCAL_PROFILES

PRIVATE = Path(__file__).resolve().parents[2] / ".local" / "farm-dev"


@pytest.fixture
def source():
    if not (PRIVATE / "owner-dsn").exists():
        pytest.skip("task-local PostgreSQL not configured")
    owner = psycopg.connect((PRIVATE / "owner-dsn").read_text())
    assert owner.info.dbname == "huahai_farm_local_20261015"
    ids = LOCAL_IDS
    station = ids["station_id"]
    unit = {"unit_id": ids["unit_a_id"], "station_id": station, "organization_id": ids["organization_id"]}
    actor = {"user_id": LOCAL_PROFILES["farmer"]}
    uid, gateway, point = uuid4(), uuid4(), uuid4()
    key = uuid4().hex
    now = datetime.now(UTC)
    owner.execute("INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash) VALUES(%s,%s,'Test fixture','$argon2id$unusable-fixture')", (uid, key))
    owner.execute("INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,serial_no) VALUES(%s,%s,%s,%s,%s)",
                  (gateway, station, key, key, key))
    owner.execute("INSERT INTO iot.gateway_credentials(gateway_id,version_no,credential_hash,hash_key_version,valid_from,created_by) VALUES(%s,1,%s,'test',now()-interval '1 day',%s)", (gateway, "1" * 64, uid))
    owner.execute("UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_id=%s", (gateway,))
    owner.execute("INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) VALUES(%s,%s,%s,%s)", (point, station, key, uid))
    owner.execute("INSERT INTO farm.unit_point_bindings(organization_id,station_id,unit_id,point_id,valid_from) VALUES(%s,%s,%s,%s,%s)",
                  (ids["organization_id"], station, unit["unit_id"], point, now - timedelta(days=1)))
    payload = {"buses": [{"bus_id": "rs485-1"}], "devices": [{
                "asset_id": key, "point_id": str(point), "enabled": True, "bus_id": "rs485-1", "modbus_address": 1,
                "channels": [{"channel_id": "do", "channel_key": "do", "binding_revision": 1, "enabled": True}],
                "template": {"outputs": [{"channel_key": "do", "metric_code": 41206, "unit": "mg/L"}]}}]}
    for revision in (1, 2):
        owner.execute("INSERT INTO iot.sensor_configuration_versions(gateway_id,revision,node_id,station_id,canonical_payload,payload_hash,created_by) VALUES(%s,%s,%s,%s,%s,%s,%s)",
                      (gateway, revision, key, station, json.dumps(payload), str(revision) * 64, uid))
    owner.execute("INSERT INTO iot.sensor_configuration_state(gateway_id,desired_revision,reported_revision,reported_hash,sync_status) VALUES(%s,2,1,%s,'WAITING_DEVICE')", (gateway, "1" * 64))
    for offset, revision, value in [(-120, 1, "6.5"), (-20, 1, "6.7"), (-10, 2, "99")]:
        when = now + timedelta(seconds=offset)
        milliseconds = int(when.timestamp() * 1000)
        frozen = {"asset_id": key, "point_id": str(point), "channel_id": "do", "binding_revision": 1,
                  "config_revision": revision, "metric_code": 41206, "unit": "mg/L", "value": value,
                  "source_type": "TEST_GENERATOR", "quality": "SUSPECT", "calibration_state": "UNVERIFIED", "control_eligible": False}
        owner.execute("INSERT INTO iot.channel_ingest(gateway_id,station_id,message_id,payload_hash,canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state,stored_at) VALUES(%s,%s,%s,%s,'{}',%s,%s,%s,%s,'STORED',%s)",
                      (gateway, station, uuid4().hex, "3" * 64, Jsonb(frozen), key.ljust(64, "0"), milliseconds, milliseconds, when))
    for evidence, title in [({"point_id": str(point)}, key + " unit alert"), ({}, key + " station alert")]:
        owner.execute("INSERT INTO iot.alerts(station_id,alert_type,severity,title,message,evidence,triggered_at) VALUES(%s,'TEST','INFO',%s,'Local test only',%s,%s)", (station, title, Jsonb(evidence), now))
    owner.commit()
    def connect():
        return psycopg.connect((PRIVATE / "runtime-dsn").read_text())
    yield FarmIotReader(connect), actor, unit, str(gateway), key, connect
    owner.close()


def test_latest_uses_reported_revision_and_preserves_truth_quality(source):
    reader, actor, unit, gateway, _, _ = source
    result = reader(actor, unit["organization_id"], unit, "snapshot", {})
    own = [row for row in result["items"] if row["gateway_id"] == gateway]
    assert len(own) == 1 and own[0]["value"] == "6.7"
    assert own[0]["quality"] == "SUSPECT" and own[0]["calibration_state"] == "UNVERIFIED"
    assert own[0]["source_type"] == "TEST_GENERATOR" and not own[0]["control_eligible"]
    assert own[0]["config_revision"] == 1
    assert result["tdengine_queried"] is False


def test_alert_scope_and_bounded_actual_observation_sampling(source):
    reader, actor, unit, gateway, key, connect = source
    alerts = reader(actor, unit["organization_id"], unit, "alerts", {})["items"]
    assert any(row["title"] == key + " unit alert" for row in alerts)
    assert not any(row["title"] == key + " station alert" for row in alerts)
    series = reader(actor, unit["organization_id"], unit, "series", {"gateway_id": gateway, "channel_id": "do", "buckets": "2"})
    assert 1 <= len(series["items"]) <= 2
    assert series["sampling"] == "LAST_OBSERVATION_PER_BUCKET"
    with connect() as connection:
        assert connection.execute("SELECT has_table_privilege(current_user,'iot.channel_ingest','SELECT')").fetchone() == (False,)
