"""仅父代理显式一次性库：真实归属查询/角色/控制 SQL；不调用MQTT或设备。"""

# ruff: noqa: F811 -- pytest 显式导入的受控fixture。

import hashlib
import json
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_collection_postgres import (
    activate_synthetic_gateway,
    collection_scene,  # noqa: F401
    strict_configuration_scene,  # noqa: F401
)
from test_pond_maps_postgres import guarded_connections, iam_client, isolated_scene, maps_scene  # noqa: F401

from huahai_iot_farm import collection_models as models
from huahai_iot_farm import collection_repository as repository
from huahai_iot_farm import collection_service as service


@pytest.fixture
def reads_scene(request):
    guarded_connections()  # 永远先于旧scene；不能回退日常本地DSN。
    scene = request.getfixturevalue("collection_scene")
    assert scene.sql("SELECT to_regprocedure('farm.collection_assert_control_plan(text)') AS rpc")[0]["rpc"]
    return scene


def store(scene, when, value, *, binding=1, metric_reference=None):
    gateway = scene.gateways[0]
    config = scene.payloads[gateway]["config"]
    device, event = config["devices"][0], str(uuid4())
    channel = device["channels"][0]
    observed = int(when.timestamp() * 1000)
    frozen = {
        "gateway_id": gateway,
        "station_id": scene.s.ids["a"],
        "node_id": config["node_id"],
        "config_epoch": 1,
        "config_revision": 1,
        "binding_revision": binding,
        "asset_id": device["asset_id"],
        "point_id": device["point_id"],
        "channel_id": channel["channel_id"],
        "metric_code": 41206,
        "unit": "mg/L",
        "value": value,
        "quality": "SUSPECT",
        "calibration_state": "UNVERIFIED",
        "control_eligible": False,
        "source_type": "DEVICE",
        "interval_seconds": 30,
    }
    if metric_reference is not None:
        frozen.update(metric_reference)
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
            hashlib.sha256((gateway + channel["channel_id"] + str(binding)).encode()).hexdigest(),
            observed,
            observed,
        ),
    )
    return event


def telemetry(scene, unit, *, latest, start=None, end=None):
    return scene.run(
        lambda tx: tx.one(
            "SELECT farm.iot_unit_telemetry(%s,41206,%s,%s,%s,NULL,NULL,200) AS value",
            (scene.s.ids[unit], start, end, latest),
        )["value"]
    )


def register(scene, when):
    scene.deploy(scene.gateways[0], when=when)
    scene.register(when=when)


def confirm(scene):
    gateway = scene.gateways[0]
    context = scene.run(lambda tx: repository.control_context(tx, gateway))
    body = scene.command(
        models.ControlReconfirmation,
        [("GATEWAY", gateway)],
        generation=context["control_generation"],
        deployment_version=context["deployment_version"],
        unit_id=context["unit_id"],
        equipment_set_hash=context["equipment_set_hash"],
    )
    return scene.run(lambda tx: service.reconfirm(tx, gateway, body))


def plan(scene):
    batch, identifier = str(uuid4()), "collection-plan-" + uuid4().hex
    scene.sql(
        "INSERT INTO iot.production_batches(batch_id,station_id,batch_code,species,start_date) "
        "VALUES(%s,%s,%s,'synthetic',current_date)",
        (batch, scene.s.ids["a"], batch),
    )
    scene.sql(
        "INSERT INTO iot.feeding_plans(plan_id,batch_id,target_kg,planned_windows,"
        "factors,gateway_id,expires_at) "
        "VALUES(%s,%s,1,'[]','{}',%s,now()+interval '1 hour')",
        (identifier, batch, scene.gateways[0]),
    )
    return identifier, batch


def test_a_to_b_to_a_history_and_current_share_exact_period_resolver(reads_scene):
    scene, now = reads_scene, datetime.now(UTC)
    register(scene, now - timedelta(days=6))
    scene.deploy(scene.gateways[0], scene.s.ids["ua2"], now - timedelta(days=4))
    scene.deploy(scene.gateways[0], scene.s.ids["ua"], now - timedelta(days=2))
    for days, value in [(5, 5.1), (3, 6.2), (1, 7.3)]:
        store(scene, now - timedelta(days=days), value)
    current = telemetry(scene, "ua", latest=True)
    assert [row["original"]["value_text"] for row in current] == ["7.3"]
    assert current[0]["collection_provenance"]["is_current"] is True
    assert current[0]["original"]["quality"] == "SUSPECT"
    assert current[0]["original"]["control_eligible"] is False
    assert telemetry(scene, "ua2", latest=True) == []
    start, end = int((now - timedelta(days=7)).timestamp() * 1000), int(now.timestamp() * 1000)
    assert [
        r["original"]["value_text"] for r in telemetry(scene, "ua", latest=False, start=start, end=end)
    ] == ["5.1", "7.3"]
    assert [
        r["original"]["value_text"] for r in telemetry(scene, "ua2", latest=False, start=start, end=end)
    ] == ["6.2"]
    technical = scene.sql("SELECT station_id FROM iot.gateways WHERE gateway_id=%s", (scene.gateways[0],))[0]
    assert str(technical["station_id"]) == scene.s.ids["a"]


def test_return_to_a_without_new_sample_is_waiting_not_old_a_latest(reads_scene):
    scene, now = reads_scene, datetime.now(UTC)
    register(scene, now - timedelta(days=6))
    store(scene, now - timedelta(days=5), 5.1)
    scene.deploy(scene.gateways[0], scene.s.ids["ua2"], now - timedelta(days=4))
    scene.deploy(scene.gateways[0], scene.s.ids["ua"], now - timedelta(days=2))
    assert telemetry(scene, "ua", latest=True) == []
    result = scene.run(
        lambda tx: tx.one(
            "SELECT farm.overview_iot(%s::uuid[],ARRAY[]::uuid[],ARRAY[41206]) AS value",
            ([scene.s.ids["ua"]],),
        )["value"]
    )
    rows = [r for r in result["readings"] if r["gateway_id"] == scene.gateways[0]]
    assert len(rows) == 1 and rows[0]["value_text"] is None and rows[0]["observed_at"] is None


def test_direct_technical_station_rewrite_is_blocked_and_keeps_proven_readings(reads_scene):
    scene, now = reads_scene, datetime.now(UTC)
    register(scene, now - timedelta(days=3))
    store(scene, now - timedelta(hours=1), 5.1)
    assert telemetry(scene, "ua", latest=True)
    with pytest.raises(psycopg.errors.RaiseException, match="GATEWAY_MOVE_REQUIRES_MIGRATION"):
        scene.sql(
            "UPDATE iot.gateways SET station_id=%s WHERE gateway_id=%s", (scene.s.ids["b"], scene.gateways[0])
        )
    assert str(scene.sql("SELECT station_id FROM iot.gateways WHERE gateway_id=%s", (scene.gateways[0],))[0]["station_id"]) == scene.s.ids["a"]
    assert [row["original"]["value_text"] for row in telemetry(scene, "ua", latest=True)] == ["5.1"]
    rows = telemetry(
        scene,
        "ua",
        latest=False,
        start=int((now - timedelta(days=2)).timestamp() * 1000),
        end=int(now.timestamp() * 1000),
    )
    assert [row["original"]["value_text"] for row in rows] == ["5.1"]


def test_unproven_binding_is_not_recovered_by_legacy_point_binding(reads_scene):
    scene, now = reads_scene, datetime.now(UTC)
    register(scene, now - timedelta(days=6))
    device = scene.payloads[scene.gateways[0]]["config"]["devices"][0]
    scene.sql(
        "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) SELECT %s,%s,%s,created_by "
        "FROM iot.sensor_configuration_versions WHERE gateway_id=%s AND revision=1",
        (device["point_id"], scene.s.ids["a"], "source-" + uuid4().hex, scene.gateways[0]),
    )
    scene.sql(
        "INSERT INTO farm.unit_point_bindings(organization_id,station_id,unit_id,point_id,valid_from) "
        "VALUES(%s,%s,%s,%s,%s)",
        (
            scene.s.ids["org"],
            scene.s.ids["a"],
            scene.s.ids["ua"],
            device["point_id"],
            now - timedelta(days=7),
        ),
    )
    store(scene, now - timedelta(hours=1), 9.9, binding=999)
    assert telemetry(scene, "ua", latest=True) == []


def test_public_projection_uses_current_business_station_and_keeps_quality(reads_scene):
    from huahai_iot_admin.metadata_repository import MetadataRepositoryError
    from huahai_iot_admin.models import AdminSession
    from huahai_iot_admin.postgres_repository import PostgresPhase2Repository

    scene, now = reads_scene, datetime.now(UTC)
    node = scene.payloads[scene.gateways[0]]["config"]["node_id"]

    def public_read(station):
        with scene.s.owner() as connection:
            connection.execute("SET SESSION AUTHORIZATION huahai_runtime")
            assert connection.execute(
                "SELECT current_user,rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user"
            ).fetchone() == ("huahai_runtime", False, False)
            assert not connection.execute(
                "SELECT current_setting('farm.organization_id',true)"
            ).fetchone()[0]
            return connection.execute(
                "SELECT service_rpc.sensor_channel_public_read(%s::text,120)", (station,)
            ).fetchone()[0]

    store(scene, now - timedelta(days=4), 5.1)
    legacy = public_read(scene.s.ids["a"])
    assert node in legacy["active_v2_nodes"]  # 009旧latest无node_id，仍从其准确配置归档保留节点。
    register(scene, now - timedelta(days=3))
    scene.allow_cross_base()
    scene.deploy(scene.gateways[0], scene.s.ids["ub"], now - timedelta(days=2))
    store(scene, now - timedelta(minutes=30), 6.2)
    a, b = (public_read(scene.s.ids[key]) for key in ("a", "b"))
    assert not any(r["gateway_id"] == scene.gateways[0] for r in a["latest"])
    current = [r for r in b["latest"] if r["gateway_id"] == scene.gateways[0]]
    assert len(current) == 1 and current[0]["value"] == 6.2 and current[0]["quality"] == "SUSPECT"
    assert current[0]["calibration_state"] == "UNVERIFIED" and current[0]["control_eligible"] is False
    assert node not in a["active_v2_nodes"] and node in b["active_v2_nodes"]

    # IAM后台同样没有farm公司上下文；原scope RPC仍须动态授权，不能被新scope CTE误清空。
    _, admin_id, _ = iam_client(scene.s, role="VIEWER", stations=("a", "b"))

    def restricted_admin():
        connection = scene.s.owner()
        try:
            connection.execute("SET SESSION AUTHORIZATION huahai_admin_login")
            assert connection.execute(
                "SELECT current_user,rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user"
            ).fetchone() == ("huahai_admin_login", False, False)
            assert not connection.execute(
                "SELECT current_setting('farm.organization_id',true)"
            ).fetchone()[0]
            connection.commit()  # 原repository自行开始事务，不能夹带预检事务。
            return connection
        except Exception:
            connection.close()
            raise

    metadata = PostgresPhase2Repository(connect_factory=restricted_admin)
    with scene.s.owner() as connection:
        version = connection.execute(
            "SELECT version FROM iam.admin_users WHERE user_id=%s", (admin_id,)
        ).fetchone()[0]
    session = AdminSession(
        session_id=str(uuid4()), family_id=str(uuid4()), user_id=admin_id, user_version=version,
        token_hash=uuid4().hex * 2, csrf_hash=uuid4().hex * 2, issued_at=now, last_seen_at=now,
        idle_expires_at=now + timedelta(minutes=15), absolute_expires_at=now + timedelta(hours=1),
        auth_time=now, mfa_assurance=False,
    )
    metadata.create_session(session)
    assert metadata.resolve_session(session.token_hash, now).state.value == "ACTIVE"

    def catalog():
        return metadata._protected_rpc(
            "station.read", "SELECT admin_rpc.screen_channels(%s::uuid)", (scene.s.ids["b"],),
            organization_id=scene.s.ids["org"], station_id=scene.s.ids["b"],
        )

    moved = [row for row in catalog() if row["gateway_id"] == scene.gateways[0]]
    assert len(moved) == 2 and all(
        row["collection_provenance"]["business_station_id"] == scene.s.ids["b"] for row in moved
    )
    with scene.s.owner() as connection:
        connection.execute(
            "UPDATE iam.user_station_scopes SET valid_until=clock_timestamp() "
            "WHERE user_id=%s AND station_id=%s AND valid_until IS NULL",
            (admin_id, scene.s.ids["b"]),
        )
    with pytest.raises(MetadataRepositoryError) as denied:
        catalog()
    assert denied.value.status_code in {403, 404}
    with scene.s.owner() as connection:
        connection.execute("SET SESSION AUTHORIZATION huahai_farm_runtime")
        with pytest.raises(psycopg.Error, match="RESOURCE_NOT_FOUND"):
            connection.execute(
                "SELECT farm.resolve_collection_source(%s,1,1,%s,%s,%s,1,%s,41206)",
                (scene.gateways[0], scene.payloads[scene.gateways[0]]["hash"],
                 scene.payloads[scene.gateways[0]]["config"]["devices"][0]["asset_id"],
                 scene.payloads[scene.gateways[0]]["config"]["devices"][0]["channels"][0]["channel_id"], now),
            )  # runtime缺公司仍硬拒，不能借内部NULL分支读来源。


def test_pending_company_with_foreign_active_configuration_never_resolves_foreign_sources(
    strict_configuration_scene,
):
    """多租户真实SQL：foreign完整合成来源可触发严格404，但不应参与本公司空监测查询。"""
    from copy import deepcopy

    from huahai_iot.sensor_configuration import (
        CapabilityProfile,
        GatewayConfiguration,
        compile_configuration,
    )

    scene, now = strict_configuration_scene, datetime.now(UTC)
    foreign_org, foreign_station, foreign_gateway, foreign_point = [str(uuid4()) for _ in range(4)]
    source = deepcopy(json.loads(scene.before[scene.gateways[0]]))
    source.pop("schema")
    source.pop("revision")
    source["node_id"] = "foreign-" + foreign_gateway
    source["devices"][0].update(asset_id="foreign-" + foreign_gateway, point_id=foreign_point)
    for channel in source["devices"][0]["channels"]:
        channel["channel_id"] = "foreign-" + uuid4().hex
    compiled = compile_configuration(
        GatewayConfiguration.model_validate(source), 1, CapabilityProfile(max_buses=1)
    )
    config = json.loads(compiled.payload)
    device = config["devices"][0]
    output = next(value for value in device["template"]["outputs"] if value["metric_code"] == 41302)
    channel = next(value for value in device["channels"] if value["channel_key"] == output["channel_key"])
    observed = int(now.timestamp() * 1000)
    event_id = str(uuid4())
    frozen = {
        "gateway_id": foreign_gateway, "station_id": foreign_station, "node_id": config["node_id"],
        "asset_id": device["asset_id"], "point_id": foreign_point, "channel_id": channel["channel_id"],
        "config_epoch": 1, "config_revision": 1, "binding_revision": channel["binding_revision"],
        "metric_code": output["metric_code"], "unit": output["unit"], "value": 20.0,
        "quality": "SUSPECT", "calibration_state": "UNVERIFIED", "control_eligible": False,
        "source_type": "TEST_GENERATOR", "interval_seconds": 30,
    }
    with scene.s.owner() as connection:
        connection.execute(
            "INSERT INTO iot.organizations(organization_id,name,source_type,data_truth) "
            "VALUES(%s,'foreign-isolation','TEST_GENERATOR','TEST_ONLY')", (foreign_org,),
        )
        connection.execute(
            "UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (foreign_org,)
        )
        connection.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type,"
            "source_type,data_truth) "
            "VALUES(%s,%s,%s,'foreign-isolation','AQUACULTURE','TEST_GENERATOR','TEST_ONLY')",
            (foreign_station, foreign_org, "FOREIGN-" + foreign_station),
        )
        connection.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (foreign_station,))
        connection.execute(
            "INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,auth_status) "
            "VALUES(%s,%s,%s,%s,'PENDING')",
            (foreign_gateway, foreign_station, "FOREIGN-" + foreign_gateway, config["node_id"]),
        )
        activate_synthetic_gateway(connection, foreign_gateway, scene.admin_id)
        connection.execute(
            "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) "
            "VALUES(%s,%s,'foreign-synthetic-point',%s)", (foreign_point, foreign_station, scene.admin_id),
        )
        connection.execute(
            "INSERT INTO iot.sensor_configuration_versions(gateway_id,revision,node_id,station_id,"
            "canonical_payload,payload_hash,created_by) VALUES(%s,1,%s,%s,%s,%s,%s)",
            (foreign_gateway, config["node_id"], foreign_station, compiled.payload.decode(), compiled.sha256,
             scene.admin_id),
        )
        connection.execute(
            "INSERT INTO iot.sensor_configuration_state(gateway_id,desired_revision,reported_revision,"
            "reported_hash,sync_status) VALUES(%s,1,1,%s,'APPLIED')", (foreign_gateway, compiled.sha256),
        )  # 仅TEST_ONLY夹具的reported快照；不冒硬件ACK。
        connection.execute(
            "INSERT INTO iot.channel_ingest(event_id,gateway_id,station_id,message_id,payload_hash,"
            "canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state,stored_at) "
            "VALUES(%s,%s,%s,%s,%s,'{}',%s,%s,%s,%s,'STORED',now())",
            (event_id, foreign_gateway, foreign_station, event_id, "a" * 64, Jsonb(frozen),
             hashlib.sha256(event_id.encode()).hexdigest(), observed, observed),
        )
        evidence = {**frozen, "observed_at": now.isoformat()}
        connection.execute(
            "INSERT INTO iot.alerts(station_id,metric_code,alert_type,severity,title,message,"
            "evidence,triggered_at) "
            "VALUES(%s,41302,'SYNTHETIC','INFO','foreign-isolation','do not project across company',%s,%s)",
            (foreign_station, Jsonb({"collection_provenance": {"source": evidence}}), now),
        )
        before = connection.execute(
            "SELECT canonical_payload,frozen,state FROM iot.channel_ingest WHERE event_id=%s", (event_id,)
        ).fetchone()
        own = connection.execute(
            "SELECT g.auth_status,s.reported_revision FROM iot.gateways g "
            "JOIN iot.sensor_configuration_state s USING(gateway_id) WHERE g.gateway_id=ANY(%s::uuid[])",
            (scene.gateways,),
        ).fetchall()
        assert own == [("PENDING", None), ("PENDING", None)]

    def read(tx):
        assert tx.one(
            "SELECT current_user AS actor,rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user"
        ) == {"actor": "huahai_farm_runtime", "rolsuper": False, "rolbypassrls": False}
        assert tx.one(
            "SELECT has_table_privilege(current_user,'iot.gateways','SELECT') AS allowed"
        )["allowed"] is False
        return tx.one(
            "SELECT farm.overview_iot(%s::uuid[],ARRAY[]::uuid[],ARRAY[41302]) AS value",
            ([scene.s.ids["ua"]],),
        )["value"]

    assert scene.run(read) == {"readings": [], "alerts": []}
    assert scene.run(
        lambda tx: tx.one(
            "SELECT farm.iot_unit_telemetry(%s,41302,NULL,NULL,true,NULL,NULL,200) AS value",
            (scene.s.ids["ua"],),
        )["value"]
    ) == []
    with pytest.raises(psycopg.Error, match="RESOURCE_NOT_FOUND"):
        scene.run(
            lambda tx: repository.resolve_collection(
                tx, foreign_gateway, 1, compiled.sha256, device["asset_id"], channel["channel_id"],
                channel["binding_revision"], now, config_epoch=1, metric_code=41302,
            )
        )
    with scene.s.owner() as connection:
        assert connection.execute(
            "SELECT canonical_payload,frozen,state FROM iot.channel_ingest WHERE event_id=%s", (event_id,)
        ).fetchone() == before


def test_mqtt_role_can_resolve_but_login_cannot_execute_private_all_tenant_reader(reads_scene):
    scene, now = reads_scene, datetime.now(UTC)
    register(scene, now - timedelta(days=2))
    gateway = scene.gateways[0]
    device = scene.payloads[gateway]["config"]["devices"][0]
    with scene.s.owner() as connection:
        connection.execute("SET LOCAL ROLE huahai_mqtt")
        result = connection.execute(
            "SELECT farm.resolve_collection_source(%s,1,1,%s,%s,%s,1,%s,41206)",
            (
                gateway,
                scene.payloads[gateway]["hash"],
                device["asset_id"],
                device["channels"][0]["channel_id"],
                now,
            ),
        ).fetchone()[0]
        assert result["resolution_state"] == "RESOLVED"
    with scene.s.owner() as connection:
        connection.execute("SET LOCAL ROLE huahai_admin_login")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute(
                "SELECT * FROM farm.collection_channel_rows(%s,NULL,NULL,NULL,true)", (scene.s.ids["a"],)
            )
    for signature in [
        "farm.collection_can_read_sensor_current(uuid)",
        "farm.collection_can_read_gateway_at(uuid,timestamptz)",
        "farm.collection_saved_monitor_events(uuid,uuid)",
    ]:
        assert scene.sql(
            "SELECT has_function_privilege('huahai_farm_runtime',%s,'EXECUTE') AS allowed", (signature,)
        )[0]["allowed"] is False
    assert scene.sql(
        "SELECT has_function_privilege('huahai_farm_water_read_owner',"
        "'farm.collection_monitor_event_time(text)','EXECUTE') AS allowed"
    )[0]["allowed"] is True


def test_old_plan_cannot_revive_after_reconfirmation_and_snapshot_is_immutable(reads_scene):
    scene, now = reads_scene, datetime.now(UTC)
    identifier, _ = plan(scene)  # 纳管前的计划绝不回填一个新代次。
    register(scene, now - timedelta(days=2))
    with pytest.raises(psycopg.Error, match="COLLECTION_CONTROL_PAUSED"):
        scene.sql("SELECT farm.collection_assert_control_plan(%s)", (identifier,))
    confirm(scene)
    with pytest.raises(psycopg.Error, match="COLLECTION_CONTROL_STALE"):
        scene.sql("SELECT farm.collection_assert_control_plan(%s)", (identifier,))
    with pytest.raises(psycopg.Error, match="history"):
        scene.sql(
            "UPDATE farm.collection_control_targets SET target_context='{}' WHERE plan_id=%s", (identifier,)
        )


def test_actual_insert_and_same_dispatch_trigger_function_reject_stale_temp_probe(reads_scene):
    scene, now = reads_scene, datetime.now(UTC)
    register(scene, now - timedelta(days=2))
    identifier, _ = plan(scene)
    command = "collection-command-" + uuid4().hex
    query = (
        "INSERT INTO iot.feeding_commands(command_id,plan_id,code,node_id,duration_sec,"
        "payload,idempotency_key,expires_at) "
        "VALUES(%s,%s,30212,%s,1,%s,%s,now()+interval '1 hour')"
    )
    node = scene.payloads[scene.gateways[0]]["config"]["node_id"]
    args = (
        command,
        identifier,
        node,
        Jsonb({"code": 30212, "type": "json", "data": {"node_id": node, "duration_sec": 1}}),
        command,
    )
    with pytest.raises(psycopg.Error, match="COLLECTION_CONTROL_PAUSED"):
        scene.sql(query, args)
    assert (
        scene.sql("SELECT count(*) AS n FROM iot.feeding_commands WHERE plan_id=%s", (identifier,))[0]["n"]
        == 0
    )
    # 此TEST_ONLY夹具没有独立审核/六类GOOD证据/有效投饵标定，原门不准造PENDING。
    # 临时表只提供TG_OP UPDATE输入，不是iot命令，也不声称合格命令派发闭环。
    confirm(scene)
    scene.deploy(scene.gateways[0], scene.s.ids["ua2"], now - timedelta(days=1))
    confirm(scene)
    with scene.s.owner() as connection:
        connection.execute(
            "CREATE TEMP TABLE collection_dispatch_probe(plan_id text NOT NULL,status text NOT NULL) "
            "ON COMMIT DROP"
        )
        connection.execute(
            "INSERT INTO pg_temp.collection_dispatch_probe(plan_id,status) VALUES(%s,'PENDING')",
            (identifier,),
        )
        connection.execute(
            "CREATE TRIGGER collection_dispatch_probe_fence BEFORE UPDATE OF status "
            "ON pg_temp.collection_dispatch_probe FOR EACH ROW "
            "EXECUTE FUNCTION farm.collection_command_fence()"
        )
        assert connection.execute(
            "SELECT probe.tgfoid=actual.tgfoid FROM pg_trigger probe CROSS JOIN pg_trigger actual "
            "WHERE probe.tgrelid='pg_temp.collection_dispatch_probe'::regclass "
            "AND probe.tgname='collection_dispatch_probe_fence' "
            "AND actual.tgrelid='iot.feeding_commands'::regclass "
            "AND actual.tgname='collection_command_current_generation'"
        ).fetchone() == (True,)
        # savepoint回滚失败探针；状态变更已在打开临时表连接前完成。
        with pytest.raises(psycopg.Error, match="COLLECTION_CONTROL_STALE"), connection.transaction():
            connection.execute(
                "UPDATE pg_temp.collection_dispatch_probe SET status='DISPATCHED' WHERE plan_id=%s",
                (identifier,),
            )
        assert connection.execute(
            "SELECT status FROM pg_temp.collection_dispatch_probe WHERE plan_id=%s", (identifier,)
        ).fetchone() == ("PENDING",)
    # ON COMMIT DROP且connection关闭；真实iot命令表的trigger从未停用。
    guards = scene.sql(
        "SELECT tgname,tgenabled,pg_get_triggerdef(oid) AS definition,"
        "pg_get_functiondef(tgfoid) AS body FROM pg_trigger "
        "WHERE tgrelid='iot.feeding_commands'::regclass AND tgname=ANY(%s)",
        (["collection_command_current_generation", "feeding_command_update_guard"],),
    )
    assert {guard["tgname"] for guard in guards} == {
        "collection_command_current_generation", "feeding_command_update_guard",
    }
    assert all(guard["tgenabled"] == "O" for guard in guards)
    fence = next(guard for guard in guards if guard["tgname"] == "collection_command_current_generation")
    assert "BEFORE INSERT OR UPDATE OF status" in fence["definition"]
    assert "NEW.status='DISPATCHED'" in fence["body"] and "collection_assert_control_plan" in fence["body"]
    original = next(guard for guard in guards if guard["tgname"] == "feeding_command_update_guard")
    assert "v1 forbids DISPATCHED/ACKNOWLEDGED/EXECUTING/SUCCEEDED transitions" in original["body"]
    assert (
        scene.sql("SELECT to_regprocedure('admin_rpc.dispatch_feeding_command(text)') AS rpc")[0]["rpc"]
        is None
    )


def test_current_reconfirmation_does_not_upgrade_original_plan_approval(reads_scene):
    scene, now = reads_scene, datetime.now(UTC)
    register(scene, now - timedelta(days=2))
    identifier, batch = plan(scene)
    rounds = scene.sql(
        "SELECT c.cycle_id,c.open_record_id,r.revision_id FROM farm.unit_cycles c "
        "JOIN farm.record_revisions r ON r.record_id=c.open_record_id "
        "WHERE c.organization_id=%s AND c.unit_id=%s AND c.state='OPEN' AND c.closed_at IS NULL "
        "ORDER BY r.revision_no DESC LIMIT 1",
        (scene.s.ids["org"], scene.s.ids["ua"]),
    )
    assert len(rounds) == 1  # 复用maps_scene通过真实STOCK API创建的当前轮次，不造并行OPEN轮次。
    cycle, record, revision = (
        rounds[0]["cycle_id"], rounds[0]["open_record_id"], rounds[0]["revision_id"],
    )
    scene.sql(
        "INSERT INTO farm.batch_profiles(batch_id,organization_id,station_id,created_from_record_id) "
        "VALUES(%s,%s,%s,%s)",
        (batch, scene.s.ids["org"], scene.s.ids["a"], record),
    )
    scene.sql(
        "INSERT INTO farm.cycle_batch_links(organization_id,station_id,cycle_id,batch_id,"
        "introduced_by_revision_id,valid_from,basis) VALUES(%s,%s,%s,%s,%s,now(),'DIRECT')",
        (scene.s.ids["org"], scene.s.ids["a"], cycle, batch, revision),
    )
    confirm(scene)
    scene.sql("SELECT farm.collection_assert_control_plan(%s)", (identifier,))
    command, node = (
        "collection-quality-" + uuid4().hex,
        scene.payloads[scene.gateways[0]]["config"]["node_id"],
    )
    with pytest.raises(psycopg.Error) as error:
        scene.sql(
            "INSERT INTO iot.feeding_commands(command_id,plan_id,code,node_id,duration_sec,payload,"
            "idempotency_key,expires_at) VALUES(%s,%s,30212,%s,1,%s,%s,now()+interval '1 hour')",
            (
                command,
                identifier,
                node,
                Jsonb({"code": 30212, "type": "json", "data": {"node_id": node, "duration_sec": 1}}),
                command,
            ),
        )
    assert "approved" in str(error.value).lower()
    assert (
        scene.sql("SELECT count(*) AS n FROM iot.feeding_commands WHERE plan_id=%s", (identifier,))[0]["n"]
        == 0
    )


def test_restricted_ingress_crc_signed_offer_stored_and_late_sample_use_same_resolver(
    strict_configuration_scene,
):
    """真实PG角色/签名offer/收件与worker租约，内存writer不冒TDengine或硬件ACK。"""
    from copy import deepcopy

    from huahai_iot.config_dispatch import GatewayHello, build_config_manifest
    from huahai_iot.mqtt_storage import MQTTStoreRejected
    from huahai_iot.mqtt_v2 import crc16, parse_v2
    from huahai_iot.mqtt_v2_storage import ChannelMQTTStore, process_channel_once
    from huahai_iot_admin.config_dispatch_repository import ConfigDispatchRepository
    from huahai_iot_farm import collection_configuration as configuration

    scene = strict_configuration_scene
    view = scene.run(lambda tx: configuration.plan(tx, scene.move["change_id"], scene.adapter))["target"]
    body = configuration.ConfigurationImport(
        client_command_id=uuid4(),
        reason="仅合成PG采集链路",
        side="TARGET",
        expected_change_id=scene.move["change_id"],
        expected_config_revision=view["expected_config_revision"],
        plan_hash=view["plan_hash"],
    )
    saved = scene.run(lambda tx: configuration.import_plan(tx, scene.move["change_id"], body, scene.adapter))
    gateway = scene.gateways[1]
    actual = json.loads(scene.configurations.get(gateway)["payload"])
    node, device = actual["node_id"], actual["devices"][0]
    output = next(o for o in device["template"]["outputs"] if o["metric_code"] == 41302)
    channel = next(c for c in device["channels"] if c["channel_key"] == output["channel_key"])
    scene.activate(gateway)
    with scene.s.owner() as connection:
        connection.execute(
            "INSERT INTO iot.mqtt_identities(gateway_id,node_id,username,client_id,status,sync_status,"
            "source_policy,credential_version,expires_at) "
            "VALUES(%s,%s,%s,%s,'ACTIVE','SYNCED','TEST_ONLY',1,now()+interval '1 day')",
            (gateway, node, node, node),
        )

    def restricted(role):
        assert role in {"huahai_mqtt", "huahai_worker", "huahai_config_dispatch"}

        def connect():
            connection = scene.s.owner()
            try:
                # 仅显式一次性库；后续全部SQL以真实受限service身份执行。
                connection.execute("SET SESSION AUTHORIZATION " + role)
                assert connection.execute(
                    "SELECT current_user,rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user"
                ).fetchone() == (role, False, False)
                return connection
            except Exception:
                connection.close()
                raise

        return connect

    dispatch = ConfigDispatchRepository(restricted("huahai_config_dispatch"))
    hello = GatewayHello(node, 1, "synthetic-nonce", "synthetic-boot", None, None, {})
    state = dispatch.register_hello(hello)
    target = dispatch.latest_desired(node)
    reservation = dispatch.reserve_offer(
        node=node,
        control_epoch=state.control_epoch,
        nonce=state.current_boot_nonce,
        revision=target.revision,
        payload_sha256=target.payload_sha256,
    )
    manifest = build_config_manifest(
        control_key=b"synthetic-only-control-key-32bytes",
        node=node,
        control_epoch=reservation.control_epoch,
        nonce=reservation.nonce,
        seq=reservation.seq,
        revision=reservation.revision,
        payload_sha256=reservation.payload_sha256,
    )
    dispatch.store_offer(reservation, manifest)  # 只保存签名offer，不publish、不伪造ACK。

    def move(unit, when):
        expected = scene.run(lambda tx: repository.expected(tx, {("GATEWAY", gateway)}))
        command = models.DeploymentMove(
            client_command_id=uuid4(),
            reason="合成断电前后归属",
            expected=expected,
            target_unit_id=scene.s.ids[unit],
            occurred_at=when,
        )
        return scene.run(lambda tx: service.deploy(tx, gateway, command))

    def instant():
        return datetime.fromtimestamp(int(time.time() * 1000) / 1000, UTC)

    move("ua", instant())
    time.sleep(0.005)
    before = instant()
    time.sleep(0.005)
    move("ub", instant())
    time.sleep(0.005)
    after = instant()
    frame = bytes([device["modbus_address"], 3, 4, 0, 20, 0, 25])
    frame = (frame + crc16(frame)).hex()

    def packet(observed, *, message=None, epoch=1, raw_frame=frame):
        value = {
            "schema": "HH-MQTT-v2",
            "message_id": message or uuid4().hex,
            "payload": {
                "node_id": node,
                "channel_id": channel["channel_id"],
                "config_epoch": epoch,
                "config_revision": target.revision,
                "binding_revision": 1,
                "metric_code": output["metric_code"],
                "observed_at_ms": int(observed.timestamp() * 1000),
                "value": 20.0,
                "raw_frame_hex": raw_frame,
            },
        }
        return f"huahai/v1/devices/{node}/telemetry", json.dumps(value).encode()

    ingress = ChannelMQTTStore(restricted("huahai_mqtt"), authorize_offer=dispatch.authorize_offer)
    pending = [ingress.accept_raw(*packet(when)) for when in (before, after)]
    ids = [row["trace_id"] for row in pending]
    assert all(row["status"] == "QUEUED" for row in pending)
    with scene.s.owner() as connection:
        original = connection.execute(
            "SELECT event_id::text,canonical_payload,frozen FROM iot.channel_ingest "
            "WHERE event_id=ANY(%s::uuid[]) ORDER BY observed_at_ms",
            (ids,),
        ).fetchall()
    assert [row[2]["collection_provenance"]["unit_id"] for row in original] == [
        scene.s.ids["ua"],
        scene.s.ids["ub"],
    ]
    assert all(row[2]["station_id"] == scene.s.ids["b"] for row in original)  # 技术来源未改。
    assert all(row[2]["quality"] == "SUSPECT" and row[2]["control_eligible"] is False for row in original)
    written = []

    class MemoryOnlyWriter:
        def write_channel(self, job):
            assert job["event_id"] in ids and job["frozen"]["gateway_id"] == gateway
            written.append(deepcopy(job))

    worker = ChannelMQTTStore(restricted("huahai_worker"), authorize_offer=lambda *_: False)
    for _ in ids:
        assert process_channel_once(worker, MemoryOnlyWriter())
    assert len(written) == 2
    with scene.s.owner() as connection:
        durable = connection.execute(
            "SELECT event_id::text,canonical_payload,frozen FROM iot.channel_ingest "
            "WHERE event_id=ANY(%s::uuid[]) ORDER BY observed_at_ms",
            (ids,),
        ).fetchall()
        assert durable == original
        assert (
            connection.execute(
                "SELECT bool_and(state='STORED') FROM iot.channel_ingest WHERE event_id=ANY(%s::uuid[])",
                (ids,),
            ).fetchone()[0]
            is True
        )
    metric = output["metric_code"]
    start, end = (
        int((before - timedelta(seconds=1)).timestamp() * 1000),
        int((after + timedelta(seconds=1)).timestamp() * 1000),
    )
    for unit in ("ua", "ub"):
        rows = scene.run(
            lambda tx, unit=unit: tx.one(
                "SELECT farm.iot_unit_telemetry(%s,%s,%s,%s,false,NULL,NULL,200) AS value",
                (scene.s.ids[unit], metric, start, end),
            )["value"]
        )
        assert len(rows) == 1 and rows[0]["collection_provenance"]["unit_id"] == scene.s.ids[unit]
    # 原期望配置仍WAITING_DEVICE，不能把本例存储成功冒充配置ACK或实时资格。
    assert saved["sync_status"] == "WAITING_DEVICE"
    assert scene.configurations.get(gateway)["reported_revision"] is None
    expired = packet(before - timedelta(days=8))
    archive = ingress.accept_raw(*expired)
    assert archive["status"] == "ARCHIVED" and archive["reason_code"] == "OFFLINE_WINDOW_EXPIRED"
    assert ingress.accept_raw(*expired) == archive
    with scene.s.owner() as connection:
        state, stored_at, canonical = connection.execute(
            "SELECT state,stored_at,canonical_payload FROM iot.channel_ingest WHERE event_id=%s",
            (archive["trace_id"],),
        ).fetchone()
    assert (state, stored_at, canonical) == ("DEAD", None, parse_v2(*expired).canonical)
    for sample, reason in [
        (packet(datetime.now(UTC) + timedelta(minutes=2)), "V2_TIMESTAMP_OUTSIDE_WINDOW"),
        (packet(after, epoch=99), "V2_CONFIGURATION_NOT_OFFERED"),
        (
            packet(after, raw_frame=frame[:-2] + ("00" if frame[-2:] != "00" else "01")),
            "V2_SENSOR_FRAME_INVALID",
        ),
    ]:
        with pytest.raises(MQTTStoreRejected, match=reason):
            ingress.accept_raw(*sample)
    replay = packet(after, message=pending[1]["message_id"])
    assert parse_v2(*replay).envelope.message_id == pending[1]["message_id"]
    with scene.s.owner() as connection:
        connection.execute("UPDATE iot.mqtt_identities SET status='REVOKED' WHERE gateway_id=%s", (gateway,))
    with pytest.raises(MQTTStoreRejected, match="SOURCE_ADMISSION_DENIED"):
        ingress.accept_raw(*replay)  # 吊销门先于旧message回执缓存。


def test_move_adapter_can_read_current_business_pond_configuration(strict_configuration_scene):
    from huahai_iot_admin.metadata_repository import MetadataRepositoryError

    scene = strict_configuration_scene
    gateway = scene.gateways[0]
    expected = scene.run(lambda tx: repository.expected(tx, {("GATEWAY", gateway)}))
    move = models.DeploymentMove(client_command_id=uuid4(), reason="跨基地后查看设备接入配置", expected=expected, target_unit_id=scene.s.ids["ub"], occurred_at=datetime.now(UTC))
    scene.run(lambda tx: service.deploy(tx, gateway, move))
    assert scene.adapter.get(gateway)["desired_revision"] == 1
    with scene.s.owner() as connection:
        connection.execute("UPDATE iam.user_station_scopes SET valid_until=clock_timestamp() WHERE user_id=%s AND station_id=%s AND valid_until IS NULL", (scene.admin_id, scene.s.ids['b']))
    with pytest.raises(MetadataRepositoryError) as error:
        scene.adapter.get(gateway)
    assert error.value.status_code in {403, 404}


@pytest.mark.parametrize('strict_configuration_scene', [False], indirect=True, ids=['整盒含探头换塘'])
def test_whole_box_move_preserves_probe_identity_and_allows_current_pond_settings(strict_configuration_scene):
    from huahai_iot.sensor_configuration import GatewayConfiguration

    scene = strict_configuration_scene
    gateway = scene.gateways[0]
    expected = scene.run(lambda tx: repository.expected(tx, {('GATEWAY', gateway)}))
    move = models.DeploymentMove(client_command_id=uuid4(), reason='盒子与仍连接的探头一起换塘', expected=expected, target_unit_id=scene.s.ids['ub'], occurred_at=datetime.now(UTC))
    scene.run(lambda tx: service.deploy(tx, gateway, move))
    value = json.loads(scene.configurations.get(gateway, unit_id=scene.s.ids['ub'])['payload'])
    original = json.loads(scene.before[gateway])
    assert value['node_id'] == original['node_id'] and value['devices'] == original['devices']
    with scene.s.owner() as connection:
        assert str(connection.execute('SELECT station_id FROM iot.gateways WHERE gateway_id=%s', (gateway,)).fetchone()[0]) == scene.s.ids['a']
    value.pop('schema'); value.pop('revision')
    desired = GatewayConfiguration.model_validate(value)
    assert scene.configurations.preview(gateway, desired, 1, unit_id=scene.s.ids['ub']).configuration.revision == 1
    assert scene.configurations.save(gateway, desired, 1, 'whole-box-current-pond-'+uuid4().hex, unit_id=scene.s.ids['ub'])['noop'] is True


def finish_pending_transfer_configuration(scene):
    from huahai_iot_farm import collection_configuration as config

    view = scene.run(lambda tx: config.plan(tx, scene.move['change_id'], scene.adapter))
    for side in ['SOURCE', 'TARGET']:
        selected = view[side.lower()]
        body = config.ConfigurationImport(client_command_id=uuid4(), reason='先完成本轮探头移接配置', side=side,
            expected_change_id=scene.move['change_id'], expected_config_revision=selected['expected_config_revision'], plan_hash=selected['plan_hash'])
        response = scene.run(lambda tx, body=body: config.import_plan(tx, scene.move['change_id'], body, scene.adapter))
        assert response['device_applied'] is False


def test_normal_config_save_replay_and_preview_require_business_base_after_move(strict_configuration_scene):
    from huahai_iot.sensor_configuration import GatewayConfiguration
    from huahai_iot_admin.metadata_repository import MetadataRepositoryError

    scene = strict_configuration_scene
    finish_pending_transfer_configuration(scene)
    gateway = scene.gateways[0]  # 技术A保持原样，业务移到B。
    expected = scene.run(lambda tx: repository.expected(tx, {("GATEWAY", gateway)}))
    move = models.DeploymentMove(
        client_command_id=uuid4(),
        reason="合成移动后普通配置ACL",
        expected=expected,
        target_unit_id=scene.s.ids["ub"],
        occurred_at=datetime.now(UTC),
    )
    scene.run(lambda tx: service.deploy(tx, gateway, move))
    baseline = json.loads(scene.configurations.get(gateway, unit_id=scene.s.ids["ub"])["payload"])
    baseline.pop("schema")
    baseline.pop("revision")
    desired = GatewayConfiguration.model_validate(baseline)
    key = "normal-replay-" + uuid4().hex
    assert scene.configurations.save(gateway, desired, 2, key, unit_id=scene.s.ids["ub"])["noop"] is True
    with scene.s.owner() as connection:
        connection.execute(
            "UPDATE iam.user_station_scopes SET valid_until=clock_timestamp() "
            "WHERE user_id=%s AND station_id=%s AND valid_until IS NULL",
            (scene.admin_id, scene.s.ids["b"]),
        )
    assert scene.session_status()["state"] == "ACTIVE"
    # 失去B塘范围后，旧技术A归属也不能旁路读取当前B塘设备。
    assert scene.metadata.get_gateway(gateway) is None
    with pytest.raises(MetadataRepositoryError) as error:
        scene.configurations.get(gateway, unit_id=scene.s.ids["ub"])
    assert error.value.status_code == 404
    for command in (key, "new-normal-" + uuid4().hex):
        with pytest.raises(MetadataRepositoryError) as error:
            scene.configurations.save(gateway, desired, 2, command, unit_id=scene.s.ids["ub"])
        assert error.value.status_code == 404
    with pytest.raises(MetadataRepositoryError) as error:
        scene.configurations.preview(gateway, desired, 2, unit_id=scene.s.ids["ub"])
    assert error.value.status_code == 404


def test_read_only_config_preview_keeps_read_scope_and_explicit_read_deny_wins(strict_configuration_scene):
    from huahai_iot.sensor_configuration import GatewayConfiguration
    from huahai_iot_admin.metadata_repository import MetadataRepositoryError

    scene = strict_configuration_scene
    finish_pending_transfer_configuration(scene)
    gateway = scene.gateways[0]
    expected = scene.run(lambda tx: repository.expected(tx, {("GATEWAY", gateway)}))
    move = models.DeploymentMove(
        client_command_id=uuid4(),
        reason="合成只读preview边界",
        expected=expected,
        target_unit_id=scene.s.ids["ub"],
        occurred_at=datetime.now(UTC),
    )
    scene.run(lambda tx: service.deploy(tx, gateway, move))
    value = json.loads(scene.configurations.get(gateway, unit_id=scene.s.ids["ub"])["payload"])
    value.pop("schema")
    value.pop("revision")
    desired = GatewayConfiguration.model_validate(value)
    with scene.s.owner() as connection:
        connection.execute(
            "UPDATE iam.user_roles SET valid_until=clock_timestamp() "
            "WHERE user_id=%s AND valid_until IS NULL",
            (scene.admin_id,),
        )
        connection.execute(
            "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles "
            "WHERE role_code='VIEWER'",
            (scene.admin_id,),
        )
    current_session = scene.session_status()
    assert current_session["state"] == "ACTIVE" and current_session["roles"] == ["VIEWER"]
    assert scene.configurations.get(gateway, unit_id=scene.s.ids["ub"])["desired_revision"] == 2
    assert scene.configurations.preview(gateway, desired, 2, unit_id=scene.s.ids["ub"]).configuration.revision == 2
    with pytest.raises(MetadataRepositoryError):
        scene.configurations.save(gateway, desired, 2, "read-only-" + uuid4().hex, unit_id=scene.s.ids["ub"])
    with scene.s.owner() as connection:
        connection.execute(
            "INSERT INTO iam.function_permission_sets(user_id,organization_id,updated_by,grants) "
            "VALUES(%s,%s,%s,%s)",
            (
                scene.admin_id,
                scene.s.ids["org"],
                scene.admin_id,
                Jsonb([{"permission_code": "gateway:read", "allowed": False}]),
            ),
        )
    assert scene.session_status()["state"] == "ACTIVE"
    with pytest.raises(MetadataRepositoryError) as error:
        scene.configurations.preview(gateway, desired, 2, unit_id=scene.s.ids["ub"])
    assert error.value.reason_code == "FUNCTION_FORBIDDEN"
    assert error.value.status_code == 403


def test_target_sql_replay_and_save_cannot_bypass_sensor_function_deny(strict_configuration_scene):
    from huahai_iot_admin.metadata_repository import MetadataRepositoryError
    from huahai_iot_farm import collection_configuration as configuration

    scene = strict_configuration_scene
    view = scene.run(lambda tx: configuration.plan(tx, scene.move["change_id"], scene.adapter))["target"]
    body = configuration.ConfigurationImport(
        client_command_id=uuid4(),
        reason="合成SQL目标双门",
        side="TARGET",
        expected_change_id=scene.move["change_id"],
        expected_config_revision=view["expected_config_revision"],
        plan_hash=view["plan_hash"],
    )
    scene.run(lambda tx: configuration.import_plan(tx, scene.move["change_id"], body, scene.adapter))
    gateway = scene.gateways[1]
    with scene.s.owner() as connection:
        key, request_hash = connection.execute(
            "SELECT key_hash,request_hash FROM iot.sensor_configuration_writes WHERE actor_id=%s "
            "AND gateway_id=%s AND result->>'revision'='2'",
            (scene.admin_id, gateway),
        ).fetchone()
        raw, payload_hash = connection.execute(
            "SELECT canonical_payload,payload_hash FROM iot.sensor_configuration_versions "
            "WHERE gateway_id=%s AND revision=2",
            (gateway,),
        ).fetchone()
        connection.execute(
            "INSERT INTO iam.function_permission_sets(user_id,organization_id,updated_by,grants) "
            "VALUES(%s,%s,%s,%s)",
            (
                scene.admin_id,
                scene.s.ids["org"],
                scene.admin_id,
                Jsonb([{"permission_code": "sensor:update", "allowed": False}]),
            ),
        )
    assert scene.session_status()["state"] == "ACTIVE"
    statements = [
        (
            "SELECT admin_rpc.collection_plan_configuration_replay(%s,%s,%s,%s,%s)",
            (scene.move["change_id"], "TARGET", gateway, key, request_hash),
        ),
        (
            "SELECT admin_rpc.collection_plan_configuration_save(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                scene.move["change_id"],
                "TARGET",
                gateway,
                1,
                raw,
                payload_hash,
                key,
                request_hash,
                str(uuid4()),
            ),
        ),
    ]
    for sql, parameters in statements:
        with pytest.raises(MetadataRepositoryError) as error:
            scene.metadata._protected_rpc(
                "gateway.update",
                sql,
                parameters,
                organization_id=scene.s.ids["org"],
                write=True,
            )
        assert error.value.reason_code == "FUNCTION_FORBIDDEN"
        assert error.value.status_code == 403


def test_saved_monitor_event_reprojects_from_source_a_to_business_b_without_source_state_mutation(
    reads_scene,
):
    scene, observed = reads_scene, datetime.now(UTC)
    gateway = scene.gateways[0]
    device = scene.payloads[gateway]["config"]["devices"][0]
    channel = device["channels"][0]["channel_id"]
    event = {
        "id": uuid4().hex,
        "key": gateway + ":" + channel,
        "kind": "range",
        "label": "溶解氧",
        "detail": "合成已保存事件",
        "status": "OPEN",
        "first_seen_at": observed.isoformat(),
        "gateway_id": gateway,
        "channel_id": channel,
        "asset_id": device["asset_id"],
        "collection_source": {
            "gateway_id": gateway,
            "asset_id": device["asset_id"],
            "channel_id": channel,
            "config_epoch": 1,
            "config_revision": 1,
            "binding_revision": 1,
            "metric_code": 41206,
            "observed_at": observed.isoformat(),
        },
    }
    state = {"channels": {}, "events": [event]}
    cfg = {
        "enabled": True,
        "unit_name": "源A监控",
        "note": "PRIVATE_SOURCE_CONFIGURATION",
        "configured_at": (observed - timedelta(minutes=2)).isoformat(),
        "rules": [
            {
                "metric_code": 41206,
                "binding": {
                    "gateway_id": gateway,
                    "channel_id": channel,
                    "config_revision": 1,
                    "binding_revision": 1,
                },
            }
        ],
    }
    with scene.s.owner() as connection:
        connection.execute(
            "UPDATE iot.stations SET source_type='DEVICE',data_truth='FIELD_UNVERIFIED' "
            "WHERE station_id=ANY(%s::uuid[])",
            ([scene.s.ids["a"], scene.s.ids["b"]],),
        )
        connection.execute(
            "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) "
            "SELECT %s,%s,%s,created_by FROM iot.sensor_configuration_versions "
            "WHERE gateway_id=%s AND revision=1",
            (device["point_id"], scene.s.ids["a"], "saved-" + uuid4().hex, gateway),
        )
        connection.execute(
            "INSERT INTO farm.unit_point_bindings(organization_id,station_id,unit_id,point_id,valid_from) "
            "VALUES(%s,%s,%s,%s,%s)",
            (
                scene.s.ids["org"],
                scene.s.ids["a"],
                scene.s.ids["ua"],
                device["point_id"],
                observed - timedelta(minutes=1),
            ),
        )
        connection.execute(
            "INSERT INTO iot.water_monitor_commissioning(station_id,version,config,state) VALUES(%s,1,%s,%s)",
            (scene.s.ids["a"], Jsonb(cfg), Jsonb(state)),
        )

    def read(unit, user=None):
        return scene.run(
            lambda tx: tx.one(
                "SELECT farm.water_monitor_saved(%s,%s) AS value",
                (scene.s.ids[unit], scene.s.ids[unit[-1]]),
            )["value"],
            user=user,
        )

    assert len(read("ua")["items"]) == 1  # 补登记前，旧本地point证据的原读口保持。
    when = observed - timedelta(seconds=1)
    scene.allow_cross_base()
    scene.deploy(gateway, scene.s.ids["ub"], when)
    sensor = scene.register(when=when)["physical_asset_id"]
    with scene.s.owner() as connection:
        for user, unit in [
            (scene.s.ids["user"], scene.s.ids["ua"]),
            (scene.s.ids["peer"], scene.s.ids["ub"]),
        ]:
            connection.execute(
                "UPDATE farm.company_memberships SET scope_mode='SCOPED' "
                "WHERE organization_id=%s AND user_id=%s",
                (scene.s.ids["org"], user),
            )
            connection.execute(
                "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
                "SELECT %s,membership_id,%s,%s FROM farm.company_memberships "
                "WHERE organization_id=%s AND user_id=%s",
                (scene.s.ids["org"], unit, scene.s.ids["user"], scene.s.ids["org"], user),
            )
    assert read("ua")["items"] == []
    with pytest.raises(psycopg.Error):
        read("ub")  # A-only无权借跨源投影读B。
    target = read("ub", scene.s.ids["peer"])
    assert len(target["items"]) == 1 and target["items"][0]["event_id"] == event["id"]
    assert target["items"][0]["status"] == "OPEN" and "PRIVATE_SOURCE" not in str(target)
    assert target["state"] == "AVAILABLE" and target["has_more"] is False
    assert target["configuration_state"] == "NOT_CONFIGURED"  # 不伪造B已有threshold配置。
    with pytest.raises(psycopg.Error, match="SCOPE_FORBIDDEN"):
        scene.run(
            lambda tx: tx.all(
                "SELECT * FROM farm.collection_pending_readings_page(%s,%s,%s,NULL,NULL,10)",
                (sensor, observed - timedelta(days=1), observed + timedelta(days=1)),
            )
        )  # A-only不能绕Python直接RPC读取已转到B的实物；即使没有待核对行也先拒绝。
    with scene.s.owner() as connection:
        assert (
            connection.execute(
                "SELECT state FROM iot.water_monitor_commissioning WHERE station_id=%s",
                (scene.s.ids["a"],),
            ).fetchone()[0]
            == state
        )


@pytest.mark.parametrize("strict_configuration_scene", [False], indirect=True)
def test_current_pond_permissions_allow_a_to_b_settings_and_b_to_c_transfer(strict_configuration_scene):
    from huahai_iot.sensor_configuration import CapabilityProfile, GatewayConfiguration, compile_configuration
    from huahai_iot_admin.metadata_repository import MetadataRepositoryError
    from huahai_iot_admin.pond_context import PondContextRepository
    from huahai_iot_admin.pond_request_context import PondRequest, current_pond_request
    from huahai_iot_farm import collection_configuration as config
    from huahai_iot_farm.repository import FarmError

    scene = strict_configuration_scene
    ids = scene.s.ids
    source, target = scene.gateways
    station_c, unit_c, group_c = (str(uuid4()) for _ in range(3))

    with scene.s.owner() as connection:
        connection.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
            "VALUES(%s,%s,%s,'合成C基地','AQUACULTURE')",
            (station_c, ids["org"], "AUDIT-C-" + station_c),
        )
        connection.execute(
            "UPDATE iot.stations SET status='ACTIVE',source_type='TEST_GENERATOR',"
            "data_truth='TEST_ONLY' WHERE station_id=%s",
            (station_c,),
        )
        connection.execute(
            "INSERT INTO farm.site_settings(station_id,organization_id,business_timezone) "
            "VALUES(%s,%s,'Asia/Shanghai')",
            (station_c, ids["org"]),
        )
        connection.execute(
            "INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) "
            "VALUES(%s,%s,%s,'合成C组')",
            (group_c, ids["org"], station_c),
        )
        connection.execute(
            "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name) "
            "VALUES(%s,%s,%s,%s,'POND','合成C塘')",
            (unit_c, ids["org"], station_c, group_c),
        )
        connection.execute(
            "INSERT INTO iam.user_station_scopes(user_id,station_id) VALUES(%s,%s)",
            (scene.admin_id, station_c),
        )

    for gateway, unit in [(source, ids["ub"]), (target, unit_c)]:
        body = scene.command(
            models.DeploymentMove, [("GATEWAY", gateway)], target_unit_id=unit, occurred_at=datetime.now(UTC)
        )
        scene.run(lambda tx, gateway=gateway, body=body: service.deploy(tx, gateway, body))

    with scene.s.owner() as connection:
        connection.execute(
            "UPDATE iam.user_station_scopes SET valid_until=clock_timestamp() "
            "WHERE user_id=%s AND station_id IN(%s,%s) AND valid_until IS NULL",
            (scene.admin_id, ids["a"], station_c),
        )
        connection.execute(
            "UPDATE farm.company_memberships SET scope_mode='SCOPED' WHERE organization_id=%s AND user_id=%s",
            (ids["org"], scene.actor),
        )
        connection.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
            "SELECT organization_id,membership_id,%s,%s FROM farm.company_memberships "
            "WHERE organization_id=%s AND user_id=%s",
            (ids["ub"], ids["user"], ids["org"], scene.actor),
        )

    assert scene.session_status()["state"] == "ACTIVE"
    assert scene.metadata.get_station(ids["a"]) is None
    current = scene.adapter.get(source)
    assert current["unit_id"] == ids["ub"] and current["desired_revision"] == 1
    catalog = PondContextRepository(scene.metadata)
    assert {g["gateway_id"] for g in catalog.gateways(ids["ub"])["items"]} == {source}
    # 与采集配置页的请求一样保留已认证 UNIT 事务守卫，再由各RPC核实盒子。
    context = current_pond_request.set(PondRequest(scene.admin_id, ids["ub"], "UNIT", ids["ub"], source))
    try:
        assert scene.workspace.observations(source, unit_id=ids["ub"]) == []
        runtime = scene.workspace.reported(source, unit_id=ids["ub"])
        assert runtime["gateway_id"] == source and runtime["reported_at"] is None
        with pytest.raises(MetadataRepositoryError) as wrong_box:
            scene.workspace.reported(target, unit_id=ids["ub"])
        assert wrong_box.value.status_code == 404
    finally:
        current_pond_request.reset(context)
    with pytest.raises(MetadataRepositoryError) as old_scope:
        scene.configurations.get(source, unit_id=ids["ua"])
    assert old_scope.value.status_code == 404

    raw = json.loads(current["payload"])
    raw["devices"][0]["interval_seconds"] = 60
    desired = GatewayConfiguration.model_validate(
        {k: v for k, v in raw.items() if k not in {"schema", "revision"}}
    )
    assert scene.adapter.validate_templates(source, desired)
    assert scene.configurations.preview(source, desired, 1, unit_id=ids["ub"]).configuration.revision == 2
    key = "current-B-only-" + uuid4().hex
    saved = scene.configurations.save(source, desired, 1, key, unit_id=ids["ub"])
    assert saved["revision"] == 2 and saved["sync_status"] == "WAITING_DEVICE"
    replay = scene.configurations.save(source, desired, 1, key, unit_id=ids["ub"])
    assert replay["replayed"] is True and replay["revision"] == saved["revision"]

    resources = [("SENSOR", scene.sensor), ("GATEWAY", source), ("GATEWAY", target)]
    move = scene.command(
        models.SensorTransfer,
        resources,
        target_gateway_id=target,
        target_bus_id="rs485-1",
        target_modbus_address=7,
        source_config_revision=2,
        target_config_revision=1,
        occurred_at=datetime.now(UTC),
    )
    with pytest.raises(FarmError) as no_c:
        scene.run(lambda tx: service.transfer(tx, scene.sensor, move))
    assert no_c.value.status in {403, 404}
    denied_box_move = scene.command(
        models.DeploymentMove,
        [("GATEWAY", source)],
        target_unit_id=unit_c,
        occurred_at=datetime.now(UTC),
    )
    with pytest.raises(FarmError) as no_c_box:
        scene.run(lambda tx: service.deploy(tx, source, denied_box_move))
    assert no_c_box.value.status in {403, 404}

    with scene.s.owner() as connection:
        connection.execute(
            "INSERT INTO iam.user_station_scopes(user_id,station_id) VALUES(%s,%s)",
            (scene.admin_id, station_c),
        )
        connection.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
            "SELECT organization_id,membership_id,%s,%s FROM farm.company_memberships "
            "WHERE organization_id=%s AND user_id=%s",
            (unit_c, ids["user"], ids["org"], scene.actor),
        )

    posted = scene.run(lambda tx: service.transfer(tx, scene.sensor, move))
    plan = scene.run(lambda tx: config.plan(tx, posted["change_id"], scene.adapter))
    point_id = plan["target"]["desired"]["devices"][0]["point_id"]
    assert plan["target"]["requires_point_creation"]
    assert scene.metadata.get_station(ids["a"]) is None
    prepared = compile_configuration(
        GatewayConfiguration.model_validate(plan["target"]["desired"]), 2, CapabilityProfile(max_buses=1)
    )
    with pytest.raises(MetadataRepositoryError) as no_point:
        scene.metadata._protected_rpc(
            "gateway.update",
            "SELECT admin_rpc.collection_plan_configuration_save(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (posted["change_id"], "TARGET", target, 1, prepared.payload.decode(), prepared.sha256,
             "a" * 64, "b" * 64, str(uuid4())),
            organization_id=ids["org"], write=True,
        )
    assert no_point.value.reason_code == "POND_POINT_CONFLICT"

    for side in ("SOURCE", "TARGET"):
        item = plan[side.lower()]
        command = config.ConfigurationImport(
            client_command_id=uuid4(),
            reason="合成跨塘配置核验",
            side=side,
            expected_change_id=posted["change_id"],
            expected_config_revision=item["expected_config_revision"],
            plan_hash=item["plan_hash"],
        )
        result = scene.run(
            lambda tx, command=command: config.import_plan(tx, posted["change_id"], command, scene.adapter)
        )
        assert result["device_applied"] is False
        replayed = scene.run(
            lambda tx, command=command: config.import_plan(tx, posted["change_id"], command, scene.adapter)
        )
        assert replayed["revision"] == result["revision"]

    with scene.s.owner() as connection:
        assert connection.execute(
            "SELECT station_id::text,node_id FROM iot.gateways WHERE gateway_id=%s", (source,)
        ).fetchone() == (ids["a"], raw["node_id"])
        assert connection.execute(
            "SELECT p.station_id::text,b.unit_id::text FROM iot.measurement_points p "
            "JOIN farm.pond_measurement_points b USING(point_id) WHERE p.point_id=%s",
            (point_id,),
        ).fetchone() == (station_c, unit_c)
        assert (
            connection.execute(
                "SELECT canonical_payload FROM iot.sensor_configuration_versions "
                "WHERE gateway_id=%s AND revision=1",
                (source,),
            ).fetchone()[0]
            == scene.before[source]
        )
        request_key, request_hash = connection.execute(
            "SELECT key_hash,request_hash FROM iot.sensor_configuration_writes "
            "WHERE actor_id=%s AND gateway_id=%s AND result->>'revision'='2'",
            (scene.admin_id, target),
        ).fetchone()
        connection.execute(
            "UPDATE iam.user_station_scopes SET valid_until=clock_timestamp() "
            "WHERE user_id=%s AND station_id=%s "
            "AND valid_until IS NULL",
            (scene.admin_id, ids["b"]),
        )
    with pytest.raises(FarmError) as no_b:
        scene.run(lambda tx: config.plan(tx, posted["change_id"], scene.adapter))
    assert no_b.value.status in {403, 404}
    with pytest.raises(MetadataRepositoryError) as no_b_replay:
        scene.metadata._protected_rpc(
            "gateway.update",
            "SELECT admin_rpc.collection_plan_configuration_replay(%s,%s,%s,%s,%s)",
            (posted["change_id"], "TARGET", target, request_key, request_hash),
            organization_id=ids["org"],
            write=True,
        )
    assert no_b_replay.value.status_code == 404

    with scene.s.owner() as connection:
        connection.execute(
            "INSERT INTO iam.user_station_scopes(user_id,station_id) VALUES(%s,%s)",
            (scene.admin_id, ids["b"]),
        )
    box_move = scene.command(
        models.DeploymentMove,
        [("GATEWAY", source)],
        target_unit_id=unit_c,
        occurred_at=datetime.now(UTC),
    )
    scene.run(lambda tx: service.deploy(tx, source, box_move))
    assert scene.adapter.get(source)["unit_id"] == unit_c
    assert scene.metadata.get_station(ids["a"]) is None
