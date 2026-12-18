"""塘级大屏真实SQL，仅显式隔离库；样本全部标为TEST_GENERATOR。"""

# ruff: noqa: F811 -- 受控旧fixture必须先由guard拦截日常库回退。

import hashlib
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_collection_postgres import collection_scene  # noqa: F401
from test_pond_maps_postgres import guarded_connections, iam_client, isolated_scene, maps_scene  # noqa: F401


@pytest.fixture
def pond_read_scene(request):
    guarded_connections()
    scene = request.getfixturevalue("collection_scene")
    assert scene.sql(
        "SELECT to_regprocedure('farm.screen_pond_history_channels(uuid,bigint,bigint)') AS rpc"
    )[0]["rpc"]
    return scene


def store(scene, when, value):
    gateway = scene.gateways[0]
    config = scene.payloads[gateway]["config"]
    device = config["devices"][0]
    channel = device["channels"][0]
    event, observed = str(uuid4()), int(when.timestamp() * 1000)
    frozen = {
        "gateway_id": gateway,
        "station_id": scene.s.ids["a"],
        "node_id": config["node_id"],
        "config_epoch": 1,
        "config_revision": 1,
        "binding_revision": 1,
        "asset_id": device["asset_id"],
        "point_id": device["point_id"],
        "channel_id": channel["channel_id"],
        "metric_code": 41206,
        "unit": "mg/L",
        "value": value,
        "quality": "SUSPECT",
        "calibration_state": "UNVERIFIED",
        "control_eligible": False,
        "source_type": "TEST_GENERATOR",
        "interval_seconds": 30,
    }
    scene.sql(
        "INSERT INTO iot.channel_ingest(event_id,gateway_id,station_id,message_id,payload_hash,"
        "canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state,stored_at) "
        "VALUES(%s,%s,%s,%s,%s,'{}',%s,%s,%s,%s,'STORED',now())",
        (
            event,
            gateway,
            scene.s.ids["a"],
            event,
            "a" * 64,
            Jsonb(frozen),
            hashlib.sha256((gateway + channel["channel_id"]).encode()).hexdigest(),
            observed,
            observed,
        ),
    )
    return event


def read(scene, unit, *, latest=False, start=None, end=None, point=None, output_unit=None, buckets=48):
    return scene.run(
        lambda tx: tx.one(
            "SELECT farm.screen_pond_telemetry(%s,41206,%s,%s,%s,NULL,NULL,%s,NULL,NULL,%s,%s) AS items",
            (scene.s.ids.get(unit, unit), start, end, latest, point, buckets, output_unit),
        )["items"]
    )


def interval(now, days=10):
    return int((now - timedelta(days=days)).timestamp() * 1000), int(now.timestamp() * 1000)


def test_bucket_keeps_last_real_sample_and_filters_point_and_unit_first(pond_read_scene):
    s, now = pond_read_scene, datetime.now(UTC)
    s.deploy(s.gateways[0], when=now - timedelta(days=3))
    s.register(when=now - timedelta(days=3))
    store(s, now - timedelta(hours=2), 2.1)
    store(s, now - timedelta(hours=1), 8.9)
    start, end = interval(now, 3)
    point = s.payloads[s.gateways[0]]["config"]["devices"][0]["point_id"]
    rows = read(s, "ua", start=start, end=end, point=point, output_unit="mg/L", buckets=1)
    assert [r["original"]["value_text"] for r in rows] == ["8.9"]
    assert rows[0]["original"]["source_type"] == "TEST_GENERATOR"
    assert rows[0]["original"]["control_eligible"] is False
    assert read(s, "ua", start=start, end=end, point=str(uuid4()), buckets=1) == []
    assert read(s, "ua", start=start, end=end, output_unit="ppm", buckets=1) == []


def test_moved_probe_retains_old_pond_history_but_never_old_latest(pond_read_scene):
    s, now = pond_read_scene, datetime.now(UTC)
    s.deploy(s.gateways[0], when=now - timedelta(days=6))
    s.register(when=now - timedelta(days=6))
    store(s, now - timedelta(days=5), 5.1)
    s.deploy(s.gateways[0], s.s.ids["ua2"], now - timedelta(days=4))
    store(s, now - timedelta(days=3), 6.2)
    start, end = interval(now)
    assert [r["original"]["value_text"] for r in read(s, "ua", start=start, end=end)] == ["5.1"]
    assert read(s, "ua", latest=True) == []
    history = s.run(
        lambda tx: tx.one(
            "SELECT farm.screen_pond_history_channels(%s,%s,%s) AS items",
            (s.s.ids["ua"], start, end),
        )["items"]
    )
    assert len(history) == 1 and history[0]["source_types"] == ["TEST_GENERATOR"]
    assert history[0]["unit"] == "mg/L" and history[0]["physical_asset_id"]
    s.deploy(s.gateways[0], s.s.ids["ua"], now - timedelta(days=2))
    assert read(s, "ua", latest=True) == []


def test_unauthorized_or_foreign_pond_never_returns_telemetry(pond_read_scene):
    s = pond_read_scene
    with pytest.raises(psycopg.Error, match="RESOURCE_NOT_FOUND"):
        read(s, str(uuid4()), latest=True)


def map_event(scene, event, cutoff):
    """冻结一个明确事件，不能把基地全部历史作为运行时兜底。"""
    with scene.s.owner() as connection:
        connection.execute("SELECT set_config('farm.organization_id',%s,true)", (scene.s.ids["org"],))
        identity = connection.execute("SELECT farm.screen_pond_channel_identity(%s)", (event,)).fetchone()[0]
    manifest = str(uuid4())
    author = scene.sql(
        "SELECT created_by FROM iot.sensor_configuration_versions WHERE gateway_id=%s AND revision=1",
        (scene.gateways[0],),
    )[0]["created_by"]
    scene.sql(
        "INSERT INTO farm.legacy_pond_imports(manifest_id,organization_id,station_id,unit_id,cutoff_at,"
        "manifest_hash,manifest,imported_by_admin_id,reason) "
        "VALUES(%s,%s,%s,%s,%s,%s,'[]',%s,'本地合成映射验收')",
        (manifest, scene.s.ids["org"], scene.s.ids["a"], scene.s.ids["ua"], cutoff, "c" * 64, author),
    )
    scene.sql(
        "INSERT INTO farm.legacy_pond_import_items(manifest_id,organization_id,station_id,unit_id,"
        "kind,resource_id,original_identity_hash,original_identity) "
        "VALUES(%s,%s,%s,%s,'CHANNEL_EVENT',%s,encode(public.digest(convert_to(%s::jsonb::text,'UTF8'),'sha256'),'hex'),%s)",
        (
            manifest,
            scene.s.ids["org"],
            scene.s.ids["a"],
            scene.s.ids["ua"],
            event,
            Jsonb(identity),
            Jsonb(identity),
        ),
    )


def test_import_is_exact_and_does_not_override_a_later_proved_deployment(pond_read_scene):
    s, now = pond_read_scene, datetime.now(UTC)
    mapped = store(s, now - timedelta(days=6), 3.1)
    store(s, now - timedelta(days=5), 4.2)
    map_event(s, mapped, now - timedelta(days=4))
    start, end = interval(now)
    assert [r["original"]["value_text"] for r in read(s, "ua", start=start, end=end)] == ["3.1"]
    assert read(s, "ua", latest=True) == []
    s.deploy(s.gateways[0], s.s.ids["ua2"], now - timedelta(days=3))
    s.register(when=now - timedelta(days=3))
    assert [r["original"]["value_text"] for r in read(s, "ua", start=start, end=end)] == ["3.1"]
    assert read(s, "ua2", start=start, end=end) == []
    assert read(s, "ua", latest=True) == []


def test_runtime_has_no_direct_legacy_mapping_table_or_private_identity_access(pond_read_scene):
    s = pond_read_scene
    for statement in [
        "SELECT * FROM farm.legacy_pond_import_items",
        "SELECT farm.screen_pond_channel_identity(%s)",
    ]:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            s.run(lambda tx, query=statement: tx.all(query, (str(uuid4()),) if "%s" in query else ()))


def current_catalog(scene, unit, user=None):
    return scene.run(
        lambda tx: tx.one("SELECT farm.screen_pond_current_channels(%s) AS items", (unit,))["items"],
        user=user,
    )


def test_current_catalog_exact_scope_and_relocation(pond_read_scene):
    s, now = pond_read_scene, datetime.now(UTC)
    ids = s.s.ids
    s.sql(
        """INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by)
        SELECT organization_id,membership_id,%s,%s FROM farm.company_memberships
        WHERE organization_id=%s AND user_id=%s""",
        (ids["ua"], ids["user"], ids["org"], ids["peer"]),
    )
    s.deploy(s.gateways[0], when=now - timedelta(days=3))
    s.register(when=now - timedelta(days=3))
    selected = current_catalog(s, ids["ua"], ids["peer"])
    assert {row["metric_code"] for row in selected} == {41201, 41206}
    assert all(row["collection_provenance"]["unit_id"] == ids["ua"] for row in selected)
    with pytest.raises(psycopg.Error, match="RESOURCE_NOT_FOUND"):
        current_catalog(s, ids["ua2"], ids["peer"])

    s.deploy(s.gateways[0], ids["ua2"], now - timedelta(days=1))
    assert current_catalog(s, ids["ua"], ids["peer"]) == []
    moved = current_catalog(s, ids["ua2"])
    assert {row["gateway_id"] for row in moved} == {s.gateways[0]}
    assert all(row["collection_provenance"]["unit_id"] == ids["ua2"] for row in moved)


def test_current_catalog_legacy_binding_never_exposes_another_pond_in_same_base(pond_read_scene):
    s = pond_read_scene
    ids, gateway = s.s.ids, s.gateways[0]
    point = s.payloads[gateway]["config"]["devices"][0]["point_id"]
    second = str(uuid4())
    with s.s.owner() as connection:
        connection.execute(
            """INSERT INTO iot.measurement_points(point_id,station_id,name,created_by)
            SELECT %s,%s,'已绑定的旧测点',created_by FROM iot.sensor_configuration_versions
            WHERE gateway_id=%s AND revision=1""",
            (point, ids["a"], gateway),
        )
        connection.execute(
            """INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name)
            VALUES(%s,%s,%s,%s,'POND','同基地另一口塘')""",
            (second, ids["org"], ids["a"], ids["ga"]),
        )
        connection.execute(
            """INSERT INTO farm.unit_point_bindings(organization_id,station_id,unit_id,point_id,valid_from)
            VALUES(%s,%s,%s,%s,now()-interval '1 day')""",
            (ids["org"], ids["a"], second, point),
        )
    assert current_catalog(s, ids["ua"]) == []
    rows = current_catalog(s, second)
    assert {row["point_id"] for row in rows} == {point}
    assert {row["metric_code"] for row in rows} == {41201, 41206}
    assert all("collection_provenance" not in row for row in rows)
