from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from test_mqtt_admin_postgres import db as db  # noqa: F401
from test_station_remote_postgres import migrated

from huahai_iot.remote_monitoring import default_bbox
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.pond_boundaries import PostgresPondStore

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(params=["PLATFORM_SUPER_ADMIN", "ORG_ADMIN"])
def pond_role(request):
    return request.param


@pytest.fixture
def pond_db(db, pond_role):
    repo, station_id, org = migrated(db, pond_role)
    config = {
        "enabled": True,
        "bbox_wgs84": default_bbox(111.9, 21.73),
        "revision": 1,
        "ownership_status": "CONFIRMED",
        "updated_at": datetime.now(UTC).isoformat(),
    }
    with psycopg.connect(db[0], autocommit=True) as connection:
        for name in [
            "screens/000_iam_isolation.sql",
            "screens/001_screens.sql",
            "sensor_config/001_configuration_journal.sql",
            "sensor_config/004_channel_telemetry.sql",
            "sensor_config/005_measurement_points.sql",
            "sensor_config/009_channel_public_read.sql",
            "remote_sensing/002_pond_boundaries.sql",
            "remote_sensing/003_pond_standard_records.sql",
            "remote_sensing/004_standard_binding_changes.sql",
        ]:
            text = (ROOT / "sql/postgresql" / name).read_text()
            connection.execute("\n".join(line for line in text.splitlines() if not line.startswith("\\")))
        from psycopg.types.json import Jsonb

        connection.execute(
            "UPDATE iot.stations SET remote_monitoring=%s WHERE station_id=%s", (Jsonb(config), station_id)
        )
    actor = repo.resolve_session(repo._current_token_hash.get(), datetime.now(UTC)).session.user_id
    station = repo.get_station(station_id)
    scope = "base-" + station_id.replace("-", "") + "-r1"
    return repo, station, scope, PostgresPondStore(repo), actor, db


def state(actor):
    p = {
        "pond_id": str(uuid4()),
        "label": "测试塘口",
        "source": "MANUAL",
        "created_by": actor,
        "created_at": datetime.now(UTC).isoformat(),
        "boundary": {
            "type": "Polygon",
            "coordinates": [
                [[111.899, 21.729], [111.9, 21.729], [111.9, 21.73], [111.899, 21.73], [111.899, 21.729]]
            ],
        },
    }
    return {"storage_version": 0, "entries": [p], "profiles": {}, "idempotency": {}}


def test_sql_persists_boundaries_with_cas_audit_and_no_direct_table_grants(pond_db):
    _, station, scope, store, actor, db = pond_db
    payload = state(actor)
    saved = store.save(station, scope, 0, payload)
    assert saved["storage_version"] == 1
    assert store.get(station, scope)["entries"] == payload["entries"]
    with pytest.raises(MetadataRepositoryError, match="reload"):
        store.save(station, scope, 0, payload)
    with psycopg.connect(db[0]) as connection:
        assert not connection.execute(
            "SELECT has_table_privilege('huahai_admin_login',"
            "'iot.remote_pond_boundaries','SELECT,INSERT,UPDATE,DELETE')"
        ).fetchone()[0]
        assert connection.execute(
            "SELECT relrowsecurity AND relforcerowsecurity FROM pg_class "
            "WHERE oid='iot.remote_pond_boundaries'::regclass"
        ).fetchone()[0]
        assert (
            connection.execute(
                "SELECT count(*) FROM iot.audit_logs "
                "WHERE object_type='remote_pond_boundary' AND object_id=%s",
                (payload["entries"][0]["pond_id"],),
            ).fetchone()[0]
            == 1
        )


@pytest.mark.parametrize("tamper", ["remove", "change", "outside", "other_scope"])
def test_sql_does_not_remove_or_change_confirmed_boundary_or_allow_wrong_scope(pond_db, tamper):
    _, station, scope, store, actor, _ = pond_db
    payload = state(actor)
    saved = store.save(station, scope, 0, payload)
    changed = deepcopy(saved)
    if tamper == "remove":
        changed["entries"] = []
    elif tamper == "change":
        changed["entries"][0]["label"] = "changed"
    elif tamper == "outside":
        new = state(actor)["entries"][0]
        for point in new["boundary"]["coordinates"][0]:
            point[0] += 1
        changed["entries"].append(new)
    else:
        scope = scope[:-1] + "2"
    with pytest.raises(MetadataRepositoryError):
        store.save(station, scope, 1, changed)
    assert (
        store.get(station, "base-" + station.station_id.replace("-", "") + "-r1")["entries"]
        == payload["entries"]
    )


def test_sql_profile_can_change_but_requires_own_point_and_confirmed_pond(pond_db):
    _, station, scope, store, actor, db = pond_db
    saved = store.save(station, scope, 0, state(actor))
    pid = saved["entries"][0]["pond_id"]
    saved["profiles"][pid] = {
        "water_type": "BRACKISH",
        "point_id": None,
        "updated_at": datetime.now(UTC).isoformat(),
    }
    saved["profile_pond_id"] = pid
    next_state = store.save(station, scope, 1, saved)
    assert next_state["storage_version"] == 2 and next_state["entries"] == saved["entries"]
    with psycopg.connect(db[0]) as connection:
        point = str(
            connection.execute(
                "INSERT INTO iot.measurement_points(station_id,name,created_by) "
                "VALUES(%s,'测试塘测点',%s) RETURNING point_id",
                (station.station_id, actor),
            ).fetchone()[0]
        )
    next_state["profiles"][pid]["point_id"] = point
    result = store.save(station, scope, 2, next_state)
    result["profiles"][pid]["point_id"] = str(uuid4())
    with pytest.raises(MetadataRepositoryError):
        store.save(station, scope, 3, result)


def test_background_checks_persist_events_idempotently_and_profile_change_cannot_resolve_warning(pond_db):
    from datetime import timedelta
    from psycopg.types.json import Jsonb

    _, station, scope, store, actor, db = pond_db
    saved = store.save(station, scope, 0, state(actor))
    pid = saved["entries"][0]["pond_id"]
    profile = {"water_type": "FRESH", "point_id": None, "updated_at": datetime.now(UTC).isoformat()}
    saved["profiles"][pid] = profile
    saved["profile_pond_id"] = pid
    store.save(station, scope, 1, saved)
    with psycopg.connect(db[0], autocommit=True) as c:
        packet = c.execute("SELECT iot.pond_standard_inputs()").fetchone()[0]
        assert len(packet["ponds"]) == 1 and packet["ponds"][0]["readings"] == []
        packet["checked_at"] = (datetime.now(UTC) - timedelta(seconds=3)).isoformat()
        assert c.execute("SELECT iot.pond_standard_record(%s)", (Jsonb(packet),)).fetchone()[0] == 1
        assert c.execute("SELECT iot.pond_standard_record(%s)", (Jsonb(packet),)).fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM iot.remote_pond_standard_events").fetchone()[0] == 1
        packet["checked_at"] = (datetime.now(UTC) - timedelta(seconds=2)).isoformat()
        c.execute("SELECT iot.pond_standard_record(%s)", (Jsonb(packet),))
        assert c.execute("SELECT count(*) FROM iot.remote_pond_standard_events").fetchone()[0] == 1
        # 保存后过时的配置批次不可覆盖新配置。
        saved = store.get(station, scope)
        saved["profiles"][pid]["water_type"] = "BRACKISH"
        saved["profiles"][pid]["updated_at"] = datetime.now(UTC).isoformat()
        store.save(station, scope, 2, saved)
        packet["checked_at"] = datetime.now(UTC).isoformat()
        assert c.execute("SELECT iot.pond_standard_record(%s)", (Jsonb(packet),)).fetchone()[0] == 0
        packet = c.execute("SELECT iot.pond_standard_inputs()").fetchone()[0]
        c.execute("SELECT iot.pond_standard_record(%s)", (Jsonb(packet),))
    result = store.checks(station, scope, pid)
    assert result["latest"]["profile"]["water_type"] == "BRACKISH"
    assert result["events"][0]["kind"] == "PROFILE_CHANGED"
    assert all(e["kind"] != "RECOVERED" for e in result["events"])
    with psycopg.connect(db[0]) as c:
        assert not c.execute(
            "SELECT has_function_privilege('huahai_admin_login','iot.pond_standard_record(jsonb)','EXECUTE')"
        ).fetchone()[0]
        assert not c.execute(
            "SELECT has_table_privilege('huahai_admin_login',"
            "'iot.remote_pond_standard_events','SELECT,INSERT,UPDATE,DELETE')"
        ).fetchone()[0]


def test_background_inputs_use_only_current_revision_and_frozen_original_unit(pond_db):
    import json
    from datetime import timedelta
    from psycopg.types.json import Jsonb
    from huahai_iot.pond_standards import checked_reading

    _, station, scope, store, actor, db = pond_db
    saved = store.save(station, scope, 0, state(actor))
    pid = saved["entries"][0]["pond_id"]
    with psycopg.connect(db[0], autocommit=True) as c:
        point = str(
            c.execute(
                "INSERT INTO iot.measurement_points(station_id,name,created_by) "
                "VALUES(%s,'isolated pond',%s) RETURNING point_id",
                (station.station_id, actor),
            ).fetchone()[0]
        )
        gateway, node = c.execute(
            "SELECT gateway_id::text,node_id FROM iot.gateways WHERE station_id=%s LIMIT 1",
            (station.station_id,),
        ).fetchone()
        c.execute("UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_id=%s", (gateway,))
        now = datetime.now(UTC)
        observed = int(now.timestamp() * 1000)
        saved["profiles"][pid] = {
            "water_type": "FRESH",
            "point_id": point,
            "updated_at": (now - timedelta(minutes=1)).isoformat(),
        }
        saved["profile_pond_id"] = pid
        store.save(station, scope, 1, saved)
        channel, asset = str(uuid4()), str(uuid4())
        config = {
            "devices": [
                {
                    "asset_id": asset,
                    "point_id": point,
                    "enabled": True,
                    "channels": [
                        {"channel_id": channel, "channel_key": "do", "binding_revision": 1, "enabled": True}
                    ],
                    "template": {"outputs": [{"channel_key": "do", "metric_code": 41206, "unit": "mg/L"}]},
                }
            ]
        }
        for rev in [1, 2]:
            c.execute(
                "INSERT INTO iot.sensor_configuration_versions(gateway_id,revision,node_id,station_id,canonical_payload,payload_hash,created_by) VALUES(%s,%s,%s,%s,%s,%s,%s)",
                (gateway, rev, node, station.station_id, json.dumps(config), str(rev) * 64, actor),
            )
            frozen = {
                "station_id": station.station_id,
                "gateway_id": gateway,
                "node_id": node,
                "point_id": point,
                "asset_id": asset,
                "channel_id": channel,
                "config_revision": rev,
                "binding_revision": 1,
                "metric_code": 41206,
                "unit": "mg/L",
                "quality": "GOOD",
                "calibration_state": "VERIFIED",
                "source_type": "DEVICE",
                "value": 2,
                "observed_at_ms": observed,
            }
            # 仅隔离库构造已核准证据；不修改真实设备质量。
            c.execute(
                "INSERT INTO iot.channel_ingest(gateway_id,station_id,message_id,payload_hash,canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state,stored_at) VALUES(%s,%s,%s,%s,'{}',%s,%s,%s,%s,'STORED',now())",
                (
                    gateway,
                    station.station_id,
                    str(uuid4()),
                    "a" * 64,
                    Jsonb(frozen),
                    str(rev) * 64,
                    observed + rev,
                    observed,
                ),
            )
        c.execute(
            "INSERT INTO iot.sensor_configuration_state(gateway_id,reported_revision,reported_hash,sync_status) VALUES(%s,2,%s,'APPLIED')",
            (gateway, "2" * 64),
        )
        packet = c.execute("SELECT iot.pond_standard_inputs()").fetchone()[0]
        items = packet["ponds"][0]["readings"]
        assert len(items) == 1 and items[0]["original"]["config_revision"] == 2
        result = checked_reading(items[0]["original"], items[0]["expected"], "FRESH", now)
        assert result["status"] == "WARNING" and result["evidence"]["event_id"]
        packet["ponds"][0]["readings"] = [result]
        assert c.execute("SELECT iot.pond_standard_record(%s)", (Jsonb(packet),)).fetchone()[0] == 1
        # 旧DO告警消失、只剩正常pH，必须记配置变更而非恢复。
        from copy import deepcopy

        old_result = deepcopy(packet["ponds"][0]["readings"][0])
        ph = deepcopy(old_result)
        ph.update(metric_code=41202, value=7, unit="—", status="NO_INSTANT_LIMIT_WARNING")
        ph["channel_id"] = str(uuid4())
        ph["evidence"]["expected"].update(channel_id=ph["channel_id"], metric_code=41202, unit="—")
        packet["checked_at"] = (now + timedelta(milliseconds=100)).isoformat()
        packet["ponds"][0]["readings"] = [ph]
        c.execute("SELECT iot.pond_standard_record(%s)", (Jsonb(packet),))
        assert (
            c.execute(
                "SELECT kind FROM iot.remote_pond_standard_events ORDER BY checked_at DESC LIMIT 1"
            ).fetchone()[0]
            == "PROFILE_CHANGED"
        )
        packet["checked_at"] = (now + timedelta(milliseconds=200)).isoformat()
        packet["ponds"][0]["readings"] = [deepcopy(old_result)]
        c.execute("SELECT iot.pond_standard_record(%s)", (Jsonb(packet),))
        # 同channel的绑定修订变化，即使新值正常也不能冒充旧测量恢复。
        changed = deepcopy(old_result)
        changed["status"] = "NO_INSTANT_LIMIT_WARNING"
        changed["evidence"]["expected"]["binding_revision"] = 2
        packet["checked_at"] = (now + timedelta(milliseconds=250)).isoformat()
        packet["ponds"][0]["readings"] = [changed]
        c.execute("SELECT iot.pond_standard_record(%s)", (Jsonb(packet),))
        assert (
            c.execute(
                "SELECT kind FROM iot.remote_pond_standard_events ORDER BY checked_at DESC LIMIT 1"
            ).fetchone()[0]
            == "PROFILE_CHANGED"
        )
        packet["checked_at"] = (now + timedelta(milliseconds=300)).isoformat()
        packet["ponds"][0]["readings"] = [deepcopy(old_result)]
        c.execute("SELECT iot.pond_standard_record(%s)", (Jsonb(packet),))
        before_count = c.execute("SELECT count(*) FROM iot.remote_pond_standard_events").fetchone()[0]
        # 仅展示名称变化不算物理绑定变化，也不生成伪配置事件。
        packet["checked_at"] = (now + timedelta(milliseconds=350)).isoformat()
        packet["ponds"][0]["readings"][0]["evidence"]["expected"]["point_name"] = "new display name"
        c.execute("SELECT iot.pond_standard_record(%s)", (Jsonb(packet),))
        assert c.execute("SELECT count(*) FROM iot.remote_pond_standard_events").fetchone()[0] == before_count
        packet["checked_at"] = (now + timedelta(milliseconds=500)).isoformat()
        packet["ponds"][0]["readings"][0]["status"] = "NO_INSTANT_LIMIT_WARNING"
        packet["ponds"][0]["readings"][0]["value"] = 6
        c.execute("SELECT iot.pond_standard_record(%s)", (Jsonb(packet),))
        assert (
            c.execute(
                "SELECT kind FROM iot.remote_pond_standard_events ORDER BY checked_at DESC LIMIT 1"
            ).fetchone()[0]
            == "RECOVERED"
        )
        # 后续过期/质量不足只能变证据不足，不能制造恢复事件。
        packet["checked_at"] = (now + timedelta(seconds=1)).isoformat()
        packet["ponds"][0]["readings"][0]["status"] = "INSUFFICIENT"
        c.execute("SELECT iot.pond_standard_record(%s)", (Jsonb(packet),))
        assert (
            c.execute(
                "SELECT kind FROM iot.remote_pond_standard_events ORDER BY checked_at DESC LIMIT 1"
            ).fetchone()[0]
            == "INSUFFICIENT"
        )
        # 已应用配置撤销后，旧输入批次不可写入。
        c.execute(
            "UPDATE iot.sensor_configuration_state SET reported_revision=1,reported_hash=%s WHERE gateway_id=%s",
            ("1" * 64, gateway),
        )
        packet["checked_at"] = (now + timedelta(seconds=2)).isoformat()
        assert c.execute("SELECT iot.pond_standard_record(%s)", (Jsonb(packet),)).fetchone()[0] == 0
    assert store.checks(station, scope, pid)["events"][0]["status"] == "INSUFFICIENT"
