"""采集归属真实仓储/SQL回归，仅显式一次性审计库；不seed、外呼或访问设备。"""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.rows import dict_row
from test_pond_maps_postgres import guarded_connections, iam_client, isolated_scene, maps_scene  # noqa: F401

from huahai_iot_farm import collection_models as m
from huahai_iot_farm import collection_repository as repo
from huahai_iot_farm import collection_service as service
from huahai_iot_farm.repository import FarmError

AT = datetime(2026, 1, 2, tzinfo=UTC)


def activate_synthetic_gateway(connection, gateway, actor):
    """一次性夹具的合法状态迁移；不关闭trigger，不制造DEVICE准入/现场ACK。"""
    current = connection.execute(
        "SELECT auth_status,serial_no FROM iot.gateways WHERE gateway_id=%s",
        (gateway,),
    ).fetchone()
    serial = "COLLECTION-SYNTHETIC-" + str(gateway)
    assert current is not None and current[0] == "PENDING" and current[1] in {None, serial}
    if current[1] is None:
        connection.execute("UPDATE iot.gateways SET serial_no=%s WHERE gateway_id=%s", (serial, gateway))
    connection.execute(
        "INSERT INTO iot.gateway_credentials(gateway_id,version_no,credential_hash,"
        "hash_key_version,valid_from,valid_until,created_by) "
        "VALUES(%s,1,%s,'collection-synthetic-v1',now()-interval '1 day',"
        "now()+interval '1 day',%s)",
        (gateway, hashlib.sha256(("synthetic-only:" + str(gateway)).encode()).hexdigest(), actor),
    )
    assert connection.execute(
        "UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_id=%s RETURNING auth_status",
        (gateway,),
    ).fetchone() == ("ACTIVE",)


@pytest.fixture
def collection_scene(request):
    guarded_connections()  # 必须先于旧scene任何日常库fallback。
    s = request.getfixturevalue("maps_scene")
    monkeypatch = request.getfixturevalue("monkeypatch")
    admin, gateways, payloads = str(uuid4()), [str(uuid4()), str(uuid4())], {}
    actions = ("read", "register", "deploy", "transfer", "correct", "void", "review")
    for action in (*actions, "control_pause", "control_reconfirm"):
        s.grant(s.ids["user"], "collection." + action, True)  # 默认角色不再自带设备登记权限
    s.ids["ua2"] = str(uuid4())  # a 基地的第二口塘：盒子只能在同一个基地里换
    with s.owner() as c:
        c.execute(
            "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name) "
            "VALUES(%s,%s,%s,%s,'POND','日期测试塘a2')",
            (s.ids["ua2"], s.ids["org"], s.ids["a"], s.ids["ga"]),
        )
        c.execute(
            "INSERT INTO "
            "iam.admin_users(user_id,login_name,display_name,password_hash,status,mfa_status)"
            " VALUES(%s,%s,'隔离设备配置作者','$argon2id$synthetic-only','ACTIVE','NOT_ENROLLED')",
            (admin, "collection-" + admin),
        )
        for index, gateway in enumerate(gateways):
            c.execute(
                "INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,serial_no,auth_status)"
                " VALUES(%s,%s,%s,%s,%s,'PENDING')",
                (gateway, s.ids["a"], "COL-" + gateway, "col-" + gateway, "COLLECTION-SYNTHETIC-" + gateway),
            )
            activate_synthetic_gateway(c, gateway, admin)
            channels = [
                {
                    "channel_id": "source-" + gateway + "-" + str(n),
                    "channel_key": key,
                    "binding_revision": 1,
                    "enabled": True,
                }
                for n, key in enumerate(["do", "temp"])
            ]
            config = {
                "schema": "HH-CONFIG-v1",
                "revision": 1,
                "node_id": "col-" + gateway,
                "buses": [{"bus_id": "rs485-1", "kind": "MODBUS_RTU", "port": "UART1", "baudrate": 9600}],
                "devices": [
                    {
                        "asset_id": "probe-" + gateway,
                        "point_id": str(uuid4()),
                        "bus_id": "rs485-1",
                        "modbus_address": 1,
                        "enabled": True,
                        "channels": channels,
                        "template": {
                            "template_id": "synthetic-collection",
                            "version": 1,
                            "outputs": [
                                {"channel_key": "do", "metric_code": 41206, "unit": "mg/L"},
                                {"channel_key": "temp", "metric_code": 41201, "unit": "℃"},
                            ],
                        },
                    }
                ]
                if index == 0
                else [],
            }
            raw = json.dumps(config, separators=(",", ":"), ensure_ascii=False)
            sha = hashlib.sha256(raw.encode()).hexdigest()
            c.execute(
                "INSERT INTO "
                "iot.sensor_configuration_versions(gateway_id,revision,node_id,station_id,canonical_payload,payload_hash,created_by)"
                " VALUES(%s,1,%s,%s,%s,%s,%s)",
                (gateway, config["node_id"], s.ids["a"], raw, sha, admin),
            )
            c.execute(
                "INSERT INTO "
                "iot.sensor_configuration_state(gateway_id,desired_revision,reported_revision,reported_hash,sync_status)"
                " VALUES(%s,1,1,%s,'APPLIED')",
                (gateway, sha),
            )
            payloads[gateway] = {"raw": raw, "hash": sha, "config": config}

    def run(callback, user=None, **context):
        return s.service.repository.run(UUID(user or s.ids["user"]), UUID(s.ids["org"]), callback, **context)

    def expected(*values):
        return run(lambda tx: repo.expected(tx, {(kind, str(identifier)) for kind, identifier in values}))

    def command(model, resources, **values):
        return model(
            client_command_id=uuid4(), reason="一次性本地采集验收", expected=expected(*resources), **values
        )

    def deploy(gateway, unit=None, when=AT):
        body = command(
            m.DeploymentMove, [("GATEWAY", gateway)], target_unit_id=unit or s.ids["ua"], occurred_at=when
        )
        return run(lambda tx: service.deploy(tx, gateway, body))

    def register(when=AT, name="多参数实物探头"):
        body = command(
            m.SensorRegistration,
            [("GATEWAY", gateways[0])],
            gateway_id=gateways[0],
            config_revision=1,
            technical_asset_id=payloads[gateways[0]]["config"]["devices"][0]["asset_id"],
            occurred_at=when,
            name=name,
        )
        return run(lambda tx: service.register(tx, body))

    def sql(query, params=()):
        with s.owner() as c:
            c.row_factory = dict_row
            cursor = c.execute(query, params)
            return cursor.fetchall() if cursor.description is not None else []

    def allow_cross_base():
        """只给考“以前的跨基地历史怎么读”的用例造数据用。"""
        monkeypatch.setattr(service, "_require_same_base", lambda *_: None)

    return SimpleNamespace(
        s=s,
        run=run,
        allow_cross_base=allow_cross_base,
        expected=expected,
        command=command,
        deploy=deploy,
        register=register,
        gateways=gateways,
        payloads=payloads,
        sql=sql,
    )


def resolve(c, when, *, channel=0, gateway=None):
    gateway = gateway or c.gateways[0]
    config = c.payloads[gateway]
    device = config["config"]["devices"][0]
    return c.run(
        lambda tx: repo.resolve_collection(
            tx,
            gateway,
            1,
            config["hash"],
            device["asset_id"],
            device["channels"][channel]["channel_id"],
            1,
            when,
            config_epoch=1,
            metric_code=device["template"]["outputs"][channel]["metric_code"],
        )
    )


def test_deployment_registration_cross_base_late_boundary_and_raw_identity_unchanged(collection_scene):
    c = collection_scene
    c.allow_cross_base()
    assert resolve(c, AT)["managed"] is False
    c.deploy(c.gateways[0])
    assert resolve(c, AT)["resolution_state"] == "UNPROVEN"
    c.register()
    before = resolve(c, AT)
    assert before["unit_id"] == c.s.ids["ua"] and before["is_current"] is True
    moved = c.deploy(c.gateways[0], c.s.ids["ub"], AT + timedelta(days=2))
    assert moved["review_status"] == "PENDING" and moved["records"] == []
    assert resolve(c, AT + timedelta(days=2, microseconds=-1))["unit_id"] == c.s.ids["ua"]
    late = resolve(c, AT + timedelta(days=2))
    assert late["unit_id"] == c.s.ids["ub"] and late["business_station_id"] == c.s.ids["b"]
    assert late["technical_station_id"] == c.s.ids["a"] and late["is_current"] is True
    assert resolve(c, AT - timedelta(microseconds=1))["resolution_state"] == "UNPROVEN"
    rows = c.sql(
        "SELECT g.station_id,v.canonical_payload FROM iot.gateways g JOIN "
        "iot.sensor_configuration_versions v USING(gateway_id) WHERE g.gateway_id=%s",
        (c.gateways[0],),
    )
    assert (
        str(rows[0]["station_id"]) == c.s.ids["a"]
        and rows[0]["canonical_payload"] == c.payloads[c.gateways[0]]["raw"]
    )
    assert (
        c.sql(
            "SELECT count(*) AS n FROM farm.command_records cr JOIN farm.command_receipts r "
            "USING(receipt_id) WHERE r.organization_id=%s AND route_key LIKE 'collection:%%'",
            (c.s.ids["org"],),
        )[0]["n"]
        == 0
    )


def test_backdated_correction_void_replay_preserve_current_and_append_history(collection_scene):
    c = collection_scene
    first = c.deploy(c.gateways[0])
    c.register()
    later = c.deploy(c.gateways[0], c.s.ids["ua"], AT + timedelta(days=10))
    mid = c.deploy(c.gateways[0], c.s.ids["ua2"], AT + timedelta(days=5))
    body = c.command(m.ChangeCorrection, [("GATEWAY", c.gateways[0])], occurred_at=AT + timedelta(days=6))
    corrected = c.run(lambda tx: service.correct(tx, mid["change_id"], body))
    replay = c.run(lambda tx: service.correct(tx, mid["change_id"], body))
    assert replay == {**corrected, "replayed": True}
    assert c.run(lambda tx: repo.current(tx, "GATEWAY", c.gateways[0]))["unit_id"] == c.s.ids["ua"]
    periods = c.run(lambda tx: repo.periods(tx, "GATEWAY", c.gateways[0]))
    assert [p["unit_id"] for p in periods] == [c.s.ids["ua"], c.s.ids["ua2"], c.s.ids["ua"]]
    revoked = c.run(
        lambda tx: service.void(
            tx, corrected["change_id"], c.command(m.ChangeVoid, [("GATEWAY", c.gateways[0])])
        )
    )
    assert revoked["business_effect"] == "VOIDED"
    current = c.run(lambda tx: repo.current(tx, "GATEWAY", c.gateways[0]))
    assert current["basis_change_id"] == later["change_id"]
    assert (
        c.sql("SELECT count(*) AS n FROM farm.collection_changes WHERE record_id=%s", (mid["record_id"],))[0][
            "n"
        ]
        == 3
    )
    assert (
        c.sql("SELECT occurred_at FROM farm.collection_changes WHERE change_id=%s", (first["change_id"],))[0][
            "occurred_at"
        ]
        == AT
    )


def test_probe_transfer_moves_all_outputs_to_new_channel_instances_without_config_write(collection_scene):
    c = collection_scene
    for gateway in c.gateways:
        c.deploy(gateway)
    sensor = c.register()["physical_asset_id"]
    body = c.command(
        m.SensorTransfer,
        [("SENSOR", sensor), *(("GATEWAY", g) for g in c.gateways)],
        target_gateway_id=c.gateways[1],
        target_bus_id="rs485-1",
        target_modbus_address=7,
        source_config_revision=1,
        target_config_revision=1,
        occurred_at=AT + timedelta(days=1),
    )
    changed = c.run(lambda tx: service.transfer(tx, sensor, body))
    assert c.run(lambda tx: service.transfer(tx, sensor, body)) == {**changed, "replayed": True}
    rows = c.sql(
        "SELECT * FROM farm.sensor_channel_instances WHERE physical_asset_id=%s ORDER BY "
        "gateway_id,channel_key",
        (sensor,),
    )
    source = [r for r in rows if str(r["gateway_id"]) == c.gateways[0]]
    target = [r for r in rows if str(r["gateway_id"]) == c.gateways[1]]
    assert len(source) == len(target) == 2
    assert {r["channel_id"] for r in source}.isdisjoint(r["channel_id"] for r in target)
    assert {r["predecessor_id"] for r in target} == {r["channel_instance_id"] for r in source}
    detail = c.run(lambda tx: service.change_detail(tx, changed["change_id"]))
    plan = detail["payload"]["configuration_plan"]["target_device"]
    assert {r["channel_id"] for r in plan["channels"]} == {r["channel_id"] for r in target}
    assert resolve(c, AT + timedelta(hours=12))["resolution_state"] == "RESOLVED"
    assert resolve(c, AT + timedelta(days=2))["resolution_state"] == "UNPROVEN"
    assert (
        len(
            c.sql(
                "SELECT revision FROM iot.sensor_configuration_versions WHERE gateway_id=%s", (c.gateways[1],)
            )
        )
        == 1
    )
    assert (
        changed["control"][c.gateways[0]]["state"] == changed["control"][c.gateways[1]]["state"] == "PAUSED"
    )


def test_concurrent_same_snapshot_only_one_move_and_no_partial_receipt(collection_scene):
    c = collection_scene
    c.deploy(c.gateways[0])
    values = c.expected(("GATEWAY", c.gateways[0]))
    bodies = [
        m.DeploymentMove(
            client_command_id=uuid4(),
            reason="并发现场登记",
            expected=values,
            target_unit_id=c.s.ids["ua2"],
            occurred_at=AT + timedelta(days=i + 1),
        )
        for i in range(2)
    ]

    def attempt(body):
        try:
            return c.run(lambda tx: service.deploy(tx, c.gateways[0], body))
        except FarmError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, bodies))
    assert sum(isinstance(r, dict) for r in results) == 1 and "VERSION_CONFLICT" in results
    assert (
        c.sql(
            "SELECT count(*) AS n FROM farm.collection_changes WHERE organization_id=%s", (c.s.ids["org"],)
        )[0]["n"]
        == 2
    )


def test_action_only_options_do_not_grant_read_and_revoked_replay_receipt_is_forbidden(collection_scene):
    c = collection_scene
    s = c.s
    s.grant(s.ids["peer"], "collection.deploy", True)
    with s.owner() as connection:
        connection.execute(
            "INSERT INTO "
            "farm.member_scopes(organization_id,membership_id,station_id,granted_by) SELECT "
            "%s,membership_id,%s,%s FROM farm.company_memberships WHERE organization_id=%s "
            "AND user_id=%s",
            (s.ids["org"], s.ids["a"], s.ids["user"], s.ids["org"], s.ids["peer"]),
        )
    sources = c.run(lambda tx: service.options(tx, "DEPLOY"), user=s.ids["peer"])
    assert c.gateways[0] in {row["source_id"] for row in sources["sources"]}
    for reader in [lambda tx: service.equipment(tx), lambda tx: service.changes(tx)]:
        with pytest.raises(FarmError) as error:
            c.run(reader, user=s.ids["peer"])
        assert error.value.status == 403
    body = c.command(
        m.DeploymentMove, [("GATEWAY", c.gateways[0])], target_unit_id=s.ids["ua"], occurred_at=AT
    )
    first = c.run(lambda tx: service.deploy(tx, c.gateways[0], body), user=s.ids["peer"])
    s.grant(s.ids["peer"], "collection.deploy", False)
    with pytest.raises(FarmError) as error:
        c.run(
            lambda tx: service.authorize_receipt(tx, first, "collection:deploy:" + c.gateways[0]),
            user=s.ids["peer"],
        )
    assert error.value.status == 403


def test_reviewer_submission_exempt_other_submission_review_and_author_only_correction(collection_scene):
    c = collection_scene
    s = c.s
    first = c.deploy(c.gateways[0])
    assert first["review_status"] == "PENDING"
    with s.owner() as connection:
        connection.execute(
            "INSERT INTO farm.company_reviewers(organization_id,user_id,assigned_by) VALUES(%s,%s,%s)",
            (s.ids["org"], s.ids["user"], s.ids["user"]),
        )
    reviewed = c.run(
        lambda tx: service.review(
            tx,
            first["change_id"],
            c.command(m.ChangeReview, [("GATEWAY", c.gateways[0])], decision="VERIFIED"),
        )
    )
    assert reviewed["review_status"] == "VERIFIED"
    exempt = c.deploy(c.gateways[0], s.ids["ua2"], AT + timedelta(days=2))
    assert exempt["review_status"] == "EXEMPT"
    s.grant(s.ids["peer"], "collection.correct", True)
    with s.owner() as connection:
        connection.execute(
            "UPDATE farm.company_memberships SET scope_mode='ALL_COMPANY' WHERE "
            "organization_id=%s AND user_id=%s",
            (s.ids["org"], s.ids["peer"]),
        )
    body = c.command(m.ChangeCorrection, [("GATEWAY", c.gateways[0])], occurred_at=AT + timedelta(days=3))
    with pytest.raises(FarmError) as error:
        c.run(lambda tx: service.correct(tx, exempt["change_id"], body), user=s.ids["peer"])
    assert error.value.status == 403


def test_control_confirmation_is_exact_fresh_relation_not_device_qualification(collection_scene):
    c = collection_scene
    c.deploy(c.gateways[0])
    c.register()
    context = c.run(lambda tx: repo.control_context(tx, c.gateways[0]))
    body = c.command(
        m.ControlReconfirmation,
        [("GATEWAY", c.gateways[0])],
        generation=context["control_generation"],
        deployment_version=context["deployment_version"],
        unit_id=context["unit_id"],
        equipment_set_hash=context["equipment_set_hash"],
    )
    confirmed = c.run(lambda tx: service.reconfirm(tx, c.gateways[0], body))
    assert confirmed["control"][c.gateways[0]]["state"] == "RECONFIRMED"
    c.deploy(c.gateways[0], c.s.ids["ua2"], AT + timedelta(days=2))
    fresh = c.run(lambda tx: repo.control_context(tx, c.gateways[0]))
    assert fresh["control_paused"] is True and fresh["control_generation"] > body.generation
    with pytest.raises(FarmError):
        c.run(
            lambda tx: service.reconfirm(
                tx, c.gateways[0], body.model_copy(update={"client_command_id": uuid4()})
            )
        )
    assert (
        c.sql("SELECT count(*) AS n FROM iot.sensor_control_offers WHERE gateway_id=%s", (c.gateways[0],))[0][
            "n"
        ]
        == 0
    )


def test_immutable_history_and_company_rls_reject_direct_cross_company_proofs(collection_scene):
    c = collection_scene
    created = c.deploy(c.gateways[0])
    with c.s.runtime() as connection:
        connection.execute(
            "SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true)",
            (c.s.ids["user"], c.s.ids["org"]),
        )
        for query in [
            "UPDATE farm.collection_changes SET reason='篡改' WHERE change_id=%s",
            "DELETE FROM farm.collection_changes WHERE change_id=%s",
        ]:
            with pytest.raises(psycopg.Error), connection.transaction():
                connection.execute(query, (created["change_id"],))
        connection.execute("SELECT set_config('farm.organization_id',%s,true)", (str(uuid4()),))
        assert connection.execute("SELECT count(*) FROM farm.collection_changes").fetchone()[0] == 0
        with pytest.raises(psycopg.Error), connection.transaction():
            connection.execute("SELECT farm.collection_control_context(%s)", (c.gateways[0],))


def test_auditor_name_does_not_grant_company_write_but_explicit_scope_allows_action(collection_scene):
    c = collection_scene
    s = c.s
    _, admin_id, actor = iam_client(s, role="AUDITOR", company=False)
    body = c.command(
        m.DeploymentMove, [("GATEWAY", c.gateways[0])], target_unit_id=s.ids["ua"], occurred_at=AT
    )
    with pytest.raises(FarmError) as error:
        c.run(lambda tx: service.deploy(tx, c.gateways[0], body), user=actor, admin_id=admin_id)
    assert error.value.status == 403
    with s.owner() as connection:
        connection.execute(
            "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
            (admin_id, s.ids["org"]),
        )
    assert (
        c.run(lambda tx: service.deploy(tx, c.gateways[0], body), user=actor, admin_id=admin_id)[
            "business_effect"
        ]
        == "POSTED"
    )


def test_transfer_correction_retargets_with_original_source_and_keeps_prior_channels(collection_scene):
    c = collection_scene
    for gateway in c.gateways:
        c.deploy(gateway)
    sensor = c.register()["physical_asset_id"]
    first_body = c.command(
        m.SensorTransfer,
        [("SENSOR", sensor), *(("GATEWAY", g) for g in c.gateways)],
        target_gateway_id=c.gateways[1],
        target_bus_id="rs485-1",
        target_modbus_address=7,
        source_config_revision=1,
        target_config_revision=1,
        occurred_at=AT + timedelta(days=1),
    )
    first = c.run(lambda tx: service.transfer(tx, sensor, first_body))
    new_gateway = str(uuid4())
    target_config = {**c.payloads[c.gateways[1]]["config"], "node_id": "col-" + new_gateway}
    raw = json.dumps(target_config, separators=(",", ":"), ensure_ascii=False)
    with c.s.owner() as connection:
        connection.execute(
            "INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id) VALUES(%s,%s,%s,%s)",
            (new_gateway, c.s.ids["a"], "COL-" + new_gateway, target_config["node_id"]),
        )
        connection.execute(
            "INSERT INTO "
            "iot.sensor_configuration_versions(gateway_id,revision,node_id,station_id,canonical_payload,payload_hash,created_by)"
            " SELECT %s,1,%s,station_id,%s,%s,created_by FROM "
            "iot.sensor_configuration_versions WHERE gateway_id=%s AND revision=1",
            (
                new_gateway,
                target_config["node_id"],
                raw,
                hashlib.sha256(raw.encode()).hexdigest(),
                c.gateways[1],
            ),
        )
        connection.execute(
            "INSERT INTO iot.sensor_configuration_state(gateway_id,desired_revision) VALUES(%s,1)",
            (new_gateway,),
        )
    c.deploy(new_gateway, c.s.ids["ua2"])
    original = c.sql(
        "SELECT * FROM farm.sensor_channel_instances WHERE physical_asset_id=%s ORDER BY channel_instance_id",
        (sensor,),
    )
    resources = [("SENSOR", sensor), *(("GATEWAY", g) for g in [*c.gateways, new_gateway])]
    body = c.command(
        m.ChangeCorrection,
        resources,
        occurred_at=AT + timedelta(days=2),
        target_gateway_id=new_gateway,
        target_bus_id="rs485-1",
        target_modbus_address=9,
        source_config_revision=1,
        target_config_revision=1,
    )
    changed = c.run(lambda tx: service.correct(tx, first["change_id"], body))
    assert changed["revision"] == 2
    assert c.run(lambda tx: service.correct(tx, first["change_id"], body)) == {**changed, "replayed": True}
    current = c.run(lambda tx: repo.current(tx, "SENSOR", sensor))
    assert current["gateway_id"] == new_gateway and current["modbus_address"] == 9
    after = c.sql(
        "SELECT * FROM farm.sensor_channel_instances WHERE physical_asset_id=%s ORDER BY channel_instance_id",
        (sensor,),
    )
    assert (
        len(after) == 6
        and [
            row
            for row in after
            if row["channel_instance_id"] in {old["channel_instance_id"] for old in original}
        ]
        == original
    )
    detail = c.run(lambda tx: service.change_detail(tx, changed["change_id"]))
    assert detail["payload"]["source_gateway_id"] == c.gateways[0]
    assert detail["payload"]["target_gateway_id"] == new_gateway
    assert (
        c.sql(
            "SELECT count(*) AS n FROM iot.sensor_configuration_versions WHERE gateway_id=%s", (new_gateway,)
        )[0]["n"]
        == 1
    )


def test_existing_foreign_company_target_cannot_be_selected_or_written(collection_scene):
    from test_unit_profiles_postgres import foreign_profile

    c = collection_scene
    foreign_org, foreign_unit = foreign_profile(c.s)
    assert foreign_org != c.s.ids["org"]
    before = c.sql(
        "SELECT count(*) AS n FROM farm.collection_changes WHERE organization_id=%s", (c.s.ids["org"],)
    )[0]["n"]
    command = c.command(
        m.DeploymentMove, [("GATEWAY", c.gateways[0])], target_unit_id=foreign_unit, occurred_at=AT
    )
    with pytest.raises(FarmError) as error:
        c.run(lambda tx: service.deploy(tx, c.gateways[0], command))
    assert error.value.status == 404
    assert (
        c.sql(
            "SELECT count(*) AS n FROM farm.collection_changes WHERE organization_id=%s", (c.s.ids["org"],)
        )[0]["n"]
        == before
    )


def test_control_only_pause_fences_commands_without_taking_over_legacy_collection(collection_scene):
    c = collection_scene
    body = c.command(m.ControlPause, [("GATEWAY", c.gateways[0])])
    paused = c.run(lambda tx: service.pause(tx, c.gateways[0], body))
    assert paused["control"][c.gateways[0]]["state"] == "PAUSED"
    context = c.run(lambda tx: repo.control_context(tx, c.gateways[0]))
    assert context["managed"] is True and context["control_paused"] is True
    untouched = resolve(c, AT)
    assert untouched["managed"] is False and untouched["reason_code"] == "COLLECTION_LEGACY"
    c.deploy(c.gateways[0])
    registered = resolve(c, AT)
    assert registered["managed"] is True and registered["resolution_state"] == "UNPROVEN"


def archive(c, gateway, configuration, revision):
    """只给本例新盒子增加合成归档；不伪造MQTT、offer或设备ACK。"""
    raw = json.dumps({**configuration, "revision": revision}, separators=(",", ":"), ensure_ascii=False)
    sha = hashlib.sha256(raw.encode()).hexdigest()
    with c.s.owner() as connection:
        connection.execute(
            "INSERT INTO iot.sensor_configuration_versions(gateway_id,revision,node_id,station_id,"
            "canonical_payload,payload_hash,created_by) SELECT gateway_id,%s,node_id,station_id,%s,%s,"
            "created_by FROM iot.sensor_configuration_versions WHERE gateway_id=%s AND revision=1",
            (revision, raw, sha, gateway),
        )
    return sha


def test_unrelated_configuration_revision_preserves_instance_but_semantic_drift_is_unproven(collection_scene):
    from copy import deepcopy

    c = collection_scene
    gateway = c.gateways[0]
    c.deploy(gateway)
    c.register()
    original = resolve(c, AT)
    config = deepcopy(c.payloads[gateway]["config"])
    config["devices"][0]["interval_seconds"] = 60
    sha = archive(c, gateway, config, 2)
    device, channel = config["devices"][0], config["devices"][0]["channels"][0]
    new = c.run(
        lambda tx: repo.resolve_collection(
            tx,
            gateway,
            2,
            sha,
            device["asset_id"],
            channel["channel_id"],
            1,
            AT,
            config_epoch=1,
            metric_code=41206,
        )
    )
    assert (
        new["resolution_state"] == "RESOLVED"
        and new["channel_instance_id"] == original["channel_instance_id"]
    )
    config["buses"][0]["baudrate"] = 19200
    bad_sha = archive(c, gateway, config, 3)
    invalid = c.run(
        lambda tx: repo.resolve_collection(
            tx,
            gateway,
            3,
            bad_sha,
            device["asset_id"],
            channel["channel_id"],
            1,
            AT,
            config_epoch=1,
            metric_code=41206,
        )
    )
    assert invalid["managed"] is True and invalid["resolution_state"] == "UNPROVEN"


def test_transfer_plan_revision_occupied_actual_later_archive_is_proven_by_semantics(collection_scene):
    c = collection_scene
    for gateway in c.gateways:
        c.deploy(gateway)
    sensor = c.register()["physical_asset_id"]
    body = c.command(
        m.SensorTransfer,
        [("SENSOR", sensor), *(("GATEWAY", g) for g in c.gateways)],
        target_gateway_id=c.gateways[1],
        target_bus_id="rs485-1",
        target_modbus_address=7,
        source_config_revision=1,
        target_config_revision=1,
        occurred_at=AT + timedelta(days=1),
    )
    moved = c.run(lambda tx: service.transfer(tx, sensor, body))
    detail = c.run(lambda tx: service.change_detail(tx, moved["change_id"]))
    target = c.gateways[1]
    empty = c.payloads[target]["config"]
    archive(c, target, empty, 2)  # 已被其它无关配置占用，不能靠数字猜是此计划。
    planned = detail["payload"]["configuration_plan"]["target_device"]
    actual = {**empty, "devices": [planned]}
    sha = archive(c, target, actual, 3)
    # 新UUID的canonical排序与metric顺序无关，按channel_key配对验证全部输出。
    outputs = {output["channel_key"]: output for output in planned["template"]["outputs"]}
    resolved_ids = []
    assert len(planned["channels"]) == 2
    for channel in planned["channels"]:
        metric = outputs[channel["channel_key"]]["metric_code"]
        result = c.run(
            lambda tx, channel=channel, metric=metric: repo.resolve_collection(
                tx,
                target,
                3,
                sha,
                planned["asset_id"],
                channel["channel_id"],
                channel["binding_revision"],
                AT + timedelta(days=2),
                config_epoch=1,
                metric_code=metric,
            )
        )
        assert result["resolution_state"] == "RESOLVED" and result["physical_asset_id"] == sensor
        assert result["reason_code"] == "COLLECTION_PERIOD_PROVEN"
        assert result["unit_id"] == c.s.ids["ua"] and result["is_current"] is True
        instance = c.sql(
            "SELECT config_revision,channel_key,channel_id,metric_code,binding_revision "
            "FROM farm.sensor_channel_instances WHERE channel_instance_id=%s",
            (result["channel_instance_id"],),
        )[0]
        assert instance == {
            "config_revision": 2,
            "channel_key": channel["channel_key"],
            "channel_id": channel["channel_id"],
            "metric_code": metric,
            "binding_revision": 1,
        }
        resolved_ids.append(result["channel_instance_id"])
    assert len(set(resolved_ids)) == 2


@pytest.fixture
def strict_configuration_scene(request):
    """真实受限IAM/发布模板/测点/strict配置保存；不复用不完整归属fixture。"""
    from test_collection_configuration import configuration_values

    from huahai_iot.sensor_configuration import CapabilityProfile, GatewayConfiguration
    from huahai_iot_admin.collection_config_adapter import CollectionConfigurationAdapter
    from huahai_iot_admin.function_permissions import FunctionPermissionService
    from huahai_iot_admin.models import AdminSession
    from huahai_iot_admin.postgres_repository import PostgresPhase2Repository
    from huahai_iot_admin.sensor_catalog import (
        SampleFrame,
        TemplateDraftInput,
        TemplateEvidence,
        modbus_crc16,
    )
    from huahai_iot_admin.sensor_catalog_repository import SensorTemplateCatalogRepository
    from huahai_iot_admin.sensor_config_repository import SensorConfigurationRepository
    from huahai_iot_admin.sensor_workspace_api import SensorWorkspaceRepository

    guarded_connections()
    s = request.getfixturevalue("maps_scene")
    _, admin_id, user = iam_client(s, role="STATION_OPERATOR", stations=("a", "b"))

    def restricted_admin_connection():
        connection = s.owner()
        try:
            connection.execute("SET SESSION AUTHORIZATION huahai_admin_login")
            assert connection.execute(
                "SELECT current_user,rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user"
            ).fetchone() == ("huahai_admin_login", False, False)
            # 结束预检事务；SESSION AUTH仍受限，原repository自行开始SERIALIZABLE事务。
            connection.commit()
            return connection
        except Exception:
            connection.close()
            raise

    metadata = PostgresPhase2Repository(connect_factory=restricted_admin_connection)

    def issue_session():
        # 只为本fixture的新IAM用户读取当前状态/版本/实际角色，不读密码或改旧token。
        with s.owner() as connection:
            actual_user = connection.execute(
                "SELECT version,status FROM iam.admin_users WHERE user_id=%s",
                (admin_id,),
            ).fetchone()
            actual_roles = {
                row[0]
                for row in connection.execute(
                    "SELECT r.role_code FROM iam.user_roles ur JOIN iam.roles r USING(role_id) "
                    "WHERE ur.user_id=%s AND r.status='ACTIVE' AND ur.valid_from<=clock_timestamp() "
                    "AND (ur.valid_until IS NULL OR ur.valid_until>clock_timestamp())",
                    (admin_id,),
                ).fetchall()
            }
        assert actual_user is not None and actual_user[1] == "ACTIVE"
        actual_version = actual_user[0]
        assert type(actual_version) is int and actual_version > 0
        now = datetime.now(UTC)
        created = AdminSession(
            session_id=str(uuid4()),
            family_id=str(uuid4()),
            user_id=admin_id,
            user_version=actual_version,
            token_hash=uuid4().hex * 2,
            csrf_hash=uuid4().hex * 2,
            issued_at=now,
            last_seen_at=now,
            idle_expires_at=now + timedelta(minutes=15),
            absolute_expires_at=now + timedelta(hours=1),
            auth_time=now,
            mfa_assurance=False,
        )
        metadata.create_session(created)
        resolved = metadata.resolve_session(created.token_hash, now)
        assert resolved.state.value == "ACTIVE"
        assert resolved.user.user_id == admin_id and resolved.user.version == actual_version
        assert resolved.session.user_version == actual_version
        assert {role.value for role in resolved.user.roles} == actual_roles
        return created

    session = issue_session()

    def reauthenticate():
        nonlocal session
        # 测试必须先明确改变授权。旧token真正失效后才显式新建独立测试会话。
        old = session
        old_state = metadata.resolve_session(old.token_hash, datetime.now(UTC)).state.value
        assert old_state == "REVOKED"
        session = issue_session()  # current_principal闭包和metadata绑定均引用新token。
        assert session.token_hash != old.token_hash and session.family_id != old.family_id
        current = metadata.resolve_session(session.token_hash, datetime.now(UTC))
        return {
            "old_state": old_state,
            "user_version": session.user_version,
            "roles": sorted(role.value for role in current.user.roles),
        }

    def session_status():
        resolved = metadata.resolve_session(session.token_hash, datetime.now(UTC))
        return {
            "state": resolved.state.value,
            "user_version": resolved.user.version if resolved.user else None,
            "roles": sorted(role.value for role in resolved.user.roles) if resolved.user else [],
        }

    catalog, workspace = SensorTemplateCatalogRepository(metadata), SensorWorkspaceRepository(metadata)
    values = configuration_values()
    candidate = values[0]["devices"][0]["template"]
    raw_frame = bytes.fromhex("01 03 04 00 14 00 19")
    draft = TemplateDraftInput(
        organization_id=UUID(s.ids["org"]),
        template_id=candidate["template_id"],
        manufacturer="本地合成",
        model_name="两参数合成探头",
        source_ref=candidate["source_ref"],
        candidate=candidate,
        evidence=(
            TemplateEvidence(
                evidence_id=uuid4(),
                kind="DATASHEET",
                source_ref="synthetic:collection-manual",
                sha256="a" * 64,
                locator="synthetic:page1",
                excerpt="本地合成寄存器说明",
            ),
        ),
        sample_frames=(
            SampleFrame(
                sample_id="synthetic-publish",
                block_id="read",
                raw_hex=(raw_frame + modbus_crc16(raw_frame)).hex(),
            ),
        ),
    )
    published_draft = catalog.create_draft(draft, idempotency_key="collection-draft-" + str(uuid4()))
    published = catalog.publish_draft(
        published_draft["draft_id"],
        expected_revision=1,
        confirmed=True,
        idempotency_key="collection-publish-" + str(uuid4()),
    )
    assert published["template_id"] == candidate["template_id"]
    configurations = SensorConfigurationRepository(
        metadata, CapabilityProfile(max_buses=1), require_device_profile=True, require_metric_admission=True
    )
    gateways, configurations_before = [], {}
    for index, key in enumerate(["a", "b"]):
        gateway = str(uuid4())
        gateways.append(gateway)
        with s.owner() as connection:
            connection.execute(
                "INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,auth_status)"
                " VALUES(%s,%s,%s,%s,'PENDING')",
                (gateway, s.ids[key], "STRICT-" + gateway, "strict-" + gateway),
            )
            connection.execute(
                "INSERT INTO farm.gateway_pond_targets(organization_id,station_id,unit_id,gateway_id,recorded_by) VALUES(%s,%s,%s,%s,%s)",
                (s.ids["org"], s.ids[key], s.ids["u" + key], gateway, admin_id),
            )
        point = workspace.create_point(s.ids[key], "配置源测点" + gateway[:8])
        base = deepcopy(values[index])
        base["node_id"] = "strict-" + gateway
        if index == 0:
            base["devices"][0]["point_id"] = point["point_id"]
            for channel in base["devices"][0]["channels"]:
                channel["channel_id"] += "-" + gateway
        desired = GatewayConfiguration.model_validate(base)
        assert catalog.validate_published_templates(desired, organization_id=UUID(s.ids["org"])) is True
        configurations.save(gateway, desired, 0, "strict-initial-" + gateway)
        configurations_before[gateway] = configurations.get(gateway)["payload"]

    def validate_templates(desired, gateway, unit_id):
        context = configurations.validation_context(gateway, unit_id)
        return (
            context["node_id"] == desired.node_id
            and all(d.point_id in context["point_ids"] for d in desired.devices)
            and catalog.validate_published_templates(desired, organization_id=context["organization_id"])
        )

    function_permissions = FunctionPermissionService(metadata)
    adapter = CollectionConfigurationAdapter(
        metadata,
        configurations,
        validate_templates,
        function_permission_service=function_permissions,
        current_principal=lambda: metadata.resolve_session(session.token_hash, datetime.now(UTC)).user,
    )

    def run(callback):
        return s.service.repository.run(UUID(user), UUID(s.ids["org"]), callback, admin_id=admin_id)

    def activate(gateway):
        assert str(gateway) in gateways
        with s.owner() as connection:
            activate_synthetic_gateway(connection, gateway, admin_id)

    def command(model, resources, **values):
        expected = run(
            lambda tx: repo.expected(tx, {(kind, str(identifier)) for kind, identifier in resources})
        )
        return model(client_command_id=uuid4(), reason="一次性strict配置验收", expected=expected, **values)

    # 两台盒子分在两个基地：考的是以前的跨基地换盒 / 换塘怎么读、怎么同步配置
    request.getfixturevalue("monkeypatch").setattr(service, "_require_same_base", lambda *_: None)
    for gateway, key in zip(gateways, ["a", "b"], strict=True):
        body = command(
            m.DeploymentMove, [("GATEWAY", gateway)], target_unit_id=s.ids["u" + key], occurred_at=AT
        )
        run(lambda tx, gateway=gateway, body=body: service.deploy(tx, gateway, body))
    register_body = command(
        m.SensorRegistration,
        [("GATEWAY", gateways[0])],
        gateway_id=gateways[0],
        config_revision=1,
        technical_asset_id=values[0]["devices"][0]["asset_id"],
        occurred_at=AT,
    )
    sensor = run(lambda tx: service.register(tx, register_body))["physical_asset_id"]
    transfer_body = command(
        m.SensorTransfer,
        [("SENSOR", sensor), *(("GATEWAY", g) for g in gateways)],
        target_gateway_id=gateways[1],
        target_bus_id="rs485-1",
        target_modbus_address=7,
        source_config_revision=1,
        target_config_revision=1,
        occurred_at=AT + timedelta(days=1),
    )
    move = run(lambda tx: service.transfer(tx, sensor, transfer_body)) if getattr(request, "param", True) else None
    return SimpleNamespace(
        s=s,
        run=run,
        metadata=metadata,
        configurations=configurations,
        adapter=adapter,
        gateways=gateways,
        move=move,
        sensor=sensor,
        before=configurations_before,
        actor=user,
        admin_id=admin_id,
        command=command,
        catalog=catalog,
        workspace=workspace,
        draft=draft,
        activate=activate,
        reauthenticate=reauthenticate,
        session_status=session_status,
    )


def test_actual_plan_import_uses_published_template_points_normal_journal_and_stays_not_applied(
    strict_configuration_scene,
):
    from huahai_iot_farm import collection_configuration as config

    c = strict_configuration_scene
    view = c.run(lambda tx: config.plan(tx, c.move["change_id"], c.adapter))
    assert (
        view["target"]["requires_point_creation"] is True
        and view["source"]["requires_point_creation"] is False
    )
    responses = []
    for side in ["SOURCE", "TARGET"]:
        selected = view[side.lower()]
        body = config.ConfigurationImport(
            client_command_id=uuid4(),
            reason="人工确认单侧导入",
            side=side,
            expected_change_id=c.move["change_id"],
            expected_config_revision=selected["expected_config_revision"],
            plan_hash=selected["plan_hash"],
        )
        result = c.run(lambda tx, body=body: config.import_plan(tx, c.move["change_id"], body, c.adapter))
        assert (
            result["device_applied"] is False
            and result["application_status"] == "PENDING_NOT_APPLIED"
            and result["revision"] == 2
        )
        assert (
            c.run(lambda tx, body=body: config.import_plan(tx, c.move["change_id"], body, c.adapter))[
                "receipt_id"
            ]
            == result["receipt_id"]
        )
        responses.append(result)
    with c.s.owner() as connection:
        for gateway in c.gateways:
            assert (
                connection.execute(
                    "SELECT canonical_payload FROM iot.sensor_configuration_versions WHERE "
                    "gateway_id=%s AND revision=1",
                    (gateway,),
                ).fetchone()[0]
                == c.before[gateway]
            )
        assert (
            connection.execute(
                "SELECT count(*) FROM iot.sensor_control_offers WHERE gateway_id=ANY(%s::uuid[])",
                (c.gateways,),
            ).fetchone()[0]
            == 0
        )
    assert json.loads(c.configurations.get(c.gateways[0])["payload"])["devices"] == []
    actual = json.loads(c.configurations.get(c.gateways[1])["payload"])
    installed = actual["devices"][0]
    evidence = c.run(
        lambda tx: repo.resolve_collection(
            tx,
            c.gateways[1],
            2,
            responses[1]["payload_hash"],
            installed["asset_id"],
            installed["channels"][0]["channel_id"],
            1,
            AT + timedelta(days=2),
            config_epoch=1,
            metric_code=next(
                output["metric_code"]
                for output in installed["template"]["outputs"]
                if output["channel_key"] == installed["channels"][0]["channel_key"]
            ),
        )
    )
    assert evidence["resolution_state"] == "RESOLVED" and evidence["physical_asset_id"] == c.sensor
    assert evidence["business_station_id"] == c.s.ids["b"]


def test_real_config_saved_response_loss_recovers_original_command_and_revocation_blocks_farm_receipt(
    strict_configuration_scene,
):
    from huahai_iot_farm import collection_configuration as config

    c = strict_configuration_scene
    view = c.run(lambda tx: config.plan(tx, c.move["change_id"], c.adapter))["target"]
    command = config.ConfigurationImport(
        client_command_id=uuid4(),
        reason="合成保存后响应丢失回归",
        side="TARGET",
        expected_change_id=c.move["change_id"],
        expected_config_revision=view["expected_config_revision"],
        plan_hash=view["plan_hash"],
    )

    class OneLostResponse:
        def __init__(self, adapter):
            self.adapter = adapter
            self.lost = False

        def __getattr__(self, name):
            return getattr(self.adapter, name)

        def save(self, *args, **kwargs):
            result = self.adapter.save(*args, **kwargs)
            if not self.lost:
                self.lost = True
                raise FarmError("RETRYABLE_UNAVAILABLE", "本例注入保存后响应丢失", 503)
            return result

    loss = OneLostResponse(c.adapter)
    with pytest.raises(FarmError) as error:
        c.run(lambda tx: config.import_plan(tx, c.move["change_id"], command, loss))
    assert error.value.code == "RETRYABLE_UNAVAILABLE"
    assert c.configurations.get(c.gateways[1])["desired_revision"] == 2
    with c.s.owner() as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM farm.command_receipts WHERE actor_id=%s AND client_command_id=%s",
                (
                    c.actor,
                    command.client_command_id,
                ),
            ).fetchone()[0]
            == 0
        )
    replay = c.run(lambda tx: config.import_plan(tx, c.move["change_id"], command, loss))
    assert (
        replay["revision"] == 2
        and replay["receipt_id"]
        and c.configurations.get(c.gateways[1])["desired_revision"] == 2
    )
    with c.s.owner() as connection:
        # 仅本例IAM操作者降为VIEWER，旧farm回执不得绕过独立配置门。
        actor = connection.execute(
            "SELECT submitted_by FROM farm.collection_changes WHERE change_id=%s", (c.move["change_id"],)
        ).fetchone()[0]
        admin = connection.execute(
            "SELECT linked_admin_user_id FROM farm.business_users WHERE user_id=%s", (actor,)
        ).fetchone()[0]
        connection.execute(
            "UPDATE iam.user_roles SET valid_until=clock_timestamp()+interval '250 milliseconds' "
            "WHERE user_id=%s",
            (admin,),
        )
        connection.execute(
            "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles "
            "WHERE role_code='VIEWER'",
            (admin,),
        )
    import time

    time.sleep(0.3)
    with c.s.owner() as connection:
        assert (
            connection.execute(
                "SELECT bool_and(valid_until<=clock_timestamp()) FROM iam.user_roles "
                "WHERE user_id=%s AND role_id<>(SELECT role_id FROM iam.roles WHERE role_code='VIEWER')",
                (admin,),
            ).fetchone()[0]
            is True
        )
    with pytest.raises(FarmError) as rejected:
        c.run(lambda tx: config.import_plan(tx, c.move["change_id"], command, loss))
    assert rejected.value.status == 403


def test_late_transfer_uses_original_archive_after_source_configuration_unloaded_probe(collection_scene):
    c = collection_scene
    for gateway in c.gateways:
        c.deploy(gateway)
    sensor = c.register()["physical_asset_id"]
    source = c.gateways[0]
    unloaded = {**c.payloads[source]["config"], "devices": []}
    sha = archive(c, source, unloaded, 2)
    with c.s.owner() as connection:
        connection.execute(
            "UPDATE iot.sensor_configuration_state SET desired_revision=2,reported_revision=2,"
            "reported_hash=%s WHERE gateway_id=%s",
            (sha, source),
        )
    options = c.run(lambda tx: service.options(tx, "TRANSFER", sensor, AT + timedelta(days=1)))
    assert options["source"]["gateway_id"] == source and options["source"]["config_revision"] == 1
    body = c.command(
        m.SensorTransfer,
        [("SENSOR", sensor), *(("GATEWAY", g) for g in c.gateways)],
        target_gateway_id=c.gateways[1],
        target_bus_id="rs485-1",
        target_modbus_address=7,
        source_config_revision=1,
        target_config_revision=1,
        occurred_at=AT + timedelta(days=1),
    )
    assert c.run(lambda tx: service.transfer(tx, sensor, body))["business_effect"] == "POSTED"
    assert (
        c.sql("SELECT desired_revision FROM iot.sensor_configuration_state WHERE gateway_id=%s", (source,))[
            0
        ]["desired_revision"]
        == 2
    )


def test_transfer_options_for_earlier_time_do_not_take_sensors_present_target_as_source(collection_scene):
    c = collection_scene
    c.deploy(c.gateways[0], c.s.ids["ua"])
    c.deploy(c.gateways[1], c.s.ids["ua2"])
    sensor = c.register()["physical_asset_id"]
    later = c.command(
        m.SensorTransfer,
        [("SENSOR", sensor), *(("GATEWAY", g) for g in c.gateways)],
        target_gateway_id=c.gateways[1],
        target_bus_id="rs485-1",
        target_modbus_address=7,
        source_config_revision=1,
        target_config_revision=1,
        occurred_at=AT + timedelta(days=4),
    )
    c.run(lambda tx: service.transfer(tx, sensor, later))
    assert c.run(lambda tx: repo.current(tx, "SENSOR", sensor))["gateway_id"] == c.gateways[1]
    past = c.run(lambda tx: service.options(tx, "TRANSFER", sensor, AT + timedelta(days=2)))
    assert past["source"]["gateway_id"] == c.gateways[0]
    assert past["source"]["business_timezone"] == "Asia/Shanghai"
    assert {(row["kind"], row["id"]) for row in past["expected"]} == {
        ("SENSOR", sensor),
        ("GATEWAY", c.gateways[0]),
    }


def test_voided_registration_can_explicitly_restore_same_identity_but_active_other_box_cannot_be_stolen(
    collection_scene,
):
    c = collection_scene
    for gateway in c.gateways:
        c.deploy(gateway)
    first = c.register()
    sensor = first["physical_asset_id"]
    resources = [("GATEWAY", c.gateways[0]), ("SENSOR", sensor)]
    cancelled = c.command(m.ChangeVoid, resources)
    c.run(lambda tx: service.void(tx, first["change_id"], cancelled))
    assert c.run(lambda tx: repo.current(tx, "SENSOR", sensor)) is None
    before = c.sql(
        "SELECT count(*) AS n FROM farm.physical_sensor_assets WHERE organization_id=%s", (c.s.ids["org"],)
    )[0]["n"]
    selected = c.run(lambda tx: service.options(tx, "REGISTER", c.gateways[0], AT))
    candidate = selected["source"]["registration_candidates"][0]
    assert candidate["registration_state"] == "RESTORABLE" and candidate["physical_asset_id"] == sensor
    body = m.SensorRegistration(
        client_command_id=uuid4(),
        reason="明确恢复同一支实物",
        expected=candidate["expected"],
        gateway_id=c.gateways[0],
        technical_asset_id=candidate["technical_asset_id"],
        physical_asset_id=sensor,
        config_revision=1,
        occurred_at=AT,
    )
    restored = c.run(lambda tx: service.register(tx, body))
    assert restored["physical_asset_id"] == sensor
    assert (
        c.sql(
            "SELECT count(*) AS n FROM farm.physical_sensor_assets WHERE organization_id=%s",
            (c.s.ids["org"],),
        )[0]["n"]
        == before
    )
    move = c.command(
        m.SensorTransfer,
        [("SENSOR", sensor), *(("GATEWAY", g) for g in c.gateways)],
        target_gateway_id=c.gateways[1],
        target_bus_id="rs485-1",
        target_modbus_address=7,
        source_config_revision=1,
        target_config_revision=1,
        occurred_at=AT + timedelta(days=1),
    )
    c.run(lambda tx: service.transfer(tx, sensor, move))
    attempted = m.SensorRegistration.model_validate(
        {
            **body.model_dump(mode="json"),
            "client_command_id": str(uuid4()),
            "expected": c.expected(*resources),
        }
    )
    with pytest.raises(FarmError) as error:
        c.run(lambda tx: service.register(tx, attempted))
    assert error.value.code == "COLLECTION_ASSET_ALREADY_INSTALLED"
    assert c.run(lambda tx: repo.current(tx, "SENSOR", sensor))["gateway_id"] == c.gateways[1]
    assert (
        c.sql("SELECT count(*) AS n FROM farm.collection_changes WHERE record_id=%s", (first["record_id"],))[
            0
        ]["n"]
        == 2
    )


def _void_strict_move(c):
    body = c.command(m.ChangeVoid, [("SENSOR", c.sensor), *(("GATEWAY", g) for g in c.gateways)])
    c.run(lambda tx: service.void(tx, c.move["change_id"], body))


def _save_existing_target(c):
    from huahai_iot.sensor_configuration import GatewayConfiguration

    source = json.loads(c.before[c.gateways[0]])
    target = json.loads(c.before[c.gateways[1]])
    device = deepcopy(source["devices"][0])
    device.update(
        asset_id="existing-" + c.gateways[1],
        modbus_address=7,
        point_id=c.workspace.create_point(c.s.ids["b"], "已经接好的目标探头", c.s.ids["ub"])["point_id"],
    )
    for channel in device["channels"]:
        channel["channel_id"] = "existing-" + channel["channel_key"] + "-" + c.gateways[1]
    target["devices"] = [device]
    desired = GatewayConfiguration.model_validate(
        {k: v for k, v in target.items() if k not in {"schema", "revision"}}
    )
    assert c.adapter.validate_templates(c.gateways[1], desired) is True
    c.configurations.save(c.gateways[1], desired, 1, "existing-target-" + str(uuid4()))
    return device


def test_existing_target_requires_explicit_identity_and_preserves_config_with_output_lineage(
    strict_configuration_scene,
):
    c = strict_configuration_scene
    _void_strict_move(c)
    device = _save_existing_target(c)
    resources = [("SENSOR", c.sensor), *(("GATEWAY", g) for g in c.gateways)]
    values = dict(
        target_gateway_id=c.gateways[1],
        target_bus_id="rs485-1",
        target_modbus_address=7,
        source_config_revision=1,
        target_config_revision=2,
        occurred_at=AT + timedelta(days=2),
    )
    implicit = c.command(m.SensorTransfer, resources, **values)
    with pytest.raises(FarmError) as error:
        c.run(lambda tx: service.transfer(tx, c.sensor, implicit))
    assert error.value.code == "COLLECTION_ADDRESS_CONFLICT"
    before = c.configurations.get(c.gateways[1])["payload"]
    body = c.command(m.SensorTransfer, resources, target_technical_asset_id=device["asset_id"], **values)
    posted = c.run(lambda tx: service.transfer(tx, c.sensor, body))
    assert posted["configuration_plan"] == {
        "already_configured": True,
        "target_gateway_id": c.gateways[1],
        "target_technical_asset_id": device["asset_id"],
    }
    assert c.configurations.get(c.gateways[1])["payload"] == before
    detail = c.run(lambda tx: service.change_detail(tx, posted["change_id"]))
    assert len(detail["payload"]["channel_links"]) == 2
    with c.s.owner() as connection:
        for link in detail["payload"]["channel_links"]:
            rows = connection.execute(
                "SELECT physical_asset_id,channel_key,metric_code FROM farm.sensor_channel_instances "
                "WHERE channel_instance_id=ANY(%s::uuid[])",
                ([link["source_instance_id"], link["target_instance_id"]],),
            ).fetchall()
            assert len(rows) == 2 and rows[0] == rows[1]
    options = c.run(
        lambda tx: service.options(tx, "CORRECT", c.sensor, AT + timedelta(days=2), posted["change_id"])
    )
    assert options["change"]["target_technical_asset_id"] == device["asset_id"]
    corrected_body = c.command(
        m.ChangeCorrection,
        resources,
        target_gateway_id=c.gateways[1],
        target_bus_id="rs485-1",
        target_modbus_address=7,
        target_technical_asset_id=device["asset_id"],
        occurred_at=AT + timedelta(days=3),
    )
    corrected = c.run(lambda tx: service.correct(tx, posted["change_id"], corrected_body))
    assert corrected["configuration_plan"]["already_configured"] is True
    assert c.configurations.get(c.gateways[1])["desired_revision"] == 2
    from huahai_iot_farm import collection_configuration as configuration

    plan = c.run(lambda tx: configuration.plan(tx, corrected["change_id"], c.adapter))
    assert plan["target"]["already_configured"] is True and plan["source"]["already_configured"] is False


def test_existing_target_already_registered_as_other_physical_asset_cannot_be_merged(
    strict_configuration_scene,
):
    c = strict_configuration_scene
    _void_strict_move(c)
    device = _save_existing_target(c)
    registration = c.command(
        m.SensorRegistration,
        [("GATEWAY", c.gateways[1])],
        gateway_id=c.gateways[1],
        config_revision=2,
        technical_asset_id=device["asset_id"],
        occurred_at=AT,
    )
    other = c.run(lambda tx: service.register(tx, registration))["physical_asset_id"]
    command = c.command(
        m.SensorTransfer,
        [("SENSOR", c.sensor), *(("GATEWAY", g) for g in c.gateways)],
        target_gateway_id=c.gateways[1],
        target_bus_id="rs485-1",
        target_modbus_address=7,
        target_technical_asset_id=device["asset_id"],
        source_config_revision=1,
        target_config_revision=2,
        occurred_at=AT + timedelta(days=2),
    )
    with pytest.raises(FarmError) as error:
        c.run(lambda tx: service.transfer(tx, c.sensor, command))
    assert error.value.code == "COLLECTION_TARGET_ASSET_ASSIGNED"
    assert c.run(lambda tx: repo.current(tx, "SENSOR", c.sensor))["gateway_id"] == c.gateways[0]
    assert other != c.sensor


def test_normal_published_binding_upgrade_keeps_physical_lineage_pauses_control_and_survives_date_correction(
    strict_configuration_scene,
):
    from huahai_iot.sensor_configuration import GatewayConfiguration
    from huahai_iot_farm import collection_configuration as configuration

    c = strict_configuration_scene
    target = c.gateways[1]
    view = c.run(lambda tx: configuration.plan(tx, c.move["change_id"], c.adapter))["target"]
    command = configuration.ConfigurationImport(
        client_command_id=uuid4(),
        reason="导入目标原计划",
        side="TARGET",
        expected_change_id=c.move["change_id"],
        expected_config_revision=view["expected_config_revision"],
        plan_hash=view["plan_hash"],
    )
    saved = c.run(lambda tx: configuration.import_plan(tx, c.move["change_id"], command, c.adapter))
    original_raw = c.configurations.get(target)["payload"]
    original = json.loads(original_raw)
    old_channels = c.run(lambda tx: service.sensor_detail(tx, c.sensor))["channels"]
    before_control = c.run(lambda tx: repo.control_context(tx, target))
    before_periods = c.run(lambda tx: repo.periods(tx, "SENSOR", c.sensor))
    before_revision = c.run(repo.attribution_revision)

    # 正常发布新模板并通过原配置save改变解码绑定，不用owner直接造后继CI。
    candidate = deepcopy(original["devices"][0]["template"])
    candidate["version"] = 2
    candidate["outputs"][0]["scale"] = 2.0
    draft_body = c.draft.model_copy(update={"candidate": candidate})
    draft = c.catalog.create_draft(draft_body, idempotency_key="binding-draft-" + str(uuid4()))
    c.catalog.publish_draft(
        draft["draft_id"],
        expected_revision=1,
        confirmed=True,
        idempotency_key="binding-publish-" + str(uuid4()),
    )
    changed = deepcopy(original)
    changed["devices"][0]["template"] = candidate
    # normal save保留绑定保护；模板版本改变技术语义，调用方须显式提升两输出绑定。
    for channel in changed["devices"][0]["channels"]:
        channel["binding_revision"] += 1
    desired = GatewayConfiguration.model_validate(
        {k: v for k, v in changed.items() if k not in {"schema", "revision"}}
    )
    assert c.adapter.validate_templates(target, desired) is True
    normal_saved = c.configurations.save(target, desired, 2, "binding-save-" + str(uuid4()))
    assert normal_saved["revision"] == 3
    actual = json.loads(c.configurations.get(target)["payload"])
    device = actual["devices"][0]
    assert all(channel["binding_revision"] == 2 for channel in device["channels"])
    new_channels = c.run(lambda tx: service.sensor_detail(tx, c.sensor))["channels"]
    derived = [row for row in new_channels if row["creation_basis"] == "CONFIG_SAVE"]
    assert len(derived) == 2
    assert c.run(repo.attribution_revision) > before_revision
    assert all(
        str(row["technical_created_by"]) == c.admin_id and row["created_by"] is None for row in derived
    )
    old_ids = {str(row["channel_instance_id"]) for row in old_channels}
    assert all(str(row["predecessor_id"]) in old_ids for row in derived)
    control = c.run(lambda tx: repo.control_context(tx, target))
    assert control["control_paused"] is True
    assert control["control_generation"] == before_control["control_generation"] + 1
    assert c.run(lambda tx: repo.periods(tx, "SENSOR", c.sensor)) == before_periods
    with c.s.owner() as connection:
        assert (
            connection.execute(
                "SELECT canonical_payload FROM iot.sensor_configuration_versions "
                "WHERE gateway_id=%s AND revision=2",
                (target,),
            ).fetchone()[0]
            == original_raw
        )

    def resolved():
        channel = device["channels"][0]
        metric = next(
            o["metric_code"]
            for o in device["template"]["outputs"]
            if o["channel_key"] == channel["channel_key"]
        )
        return c.run(
            lambda tx: repo.resolve_collection(
                tx,
                target,
                3,
                normal_saved["payload_hash"],
                device["asset_id"],
                channel["channel_id"],
                channel["binding_revision"],
                AT + timedelta(days=3),
                config_epoch=1,
                metric_code=metric,
            )
        )

    assert resolved()["resolution_state"] == "RESOLVED"
    correction = c.command(
        m.ChangeCorrection,
        [("SENSOR", c.sensor), *(("GATEWAY", g) for g in c.gateways)],
        occurred_at=AT + timedelta(days=1, hours=1),
    )
    c.run(lambda tx: service.correct(tx, c.move["change_id"], correction))
    assert resolved()["resolution_state"] == "RESOLVED"  # 同record更正不切断可信CI后继链。
    historical = deepcopy(saved)
    c.run(
        lambda tx: configuration.authorize_import_receipt(
            tx,
            historical,
            "collection:configuration_import:" + str(c.move["change_id"]) + ":TARGET",
            c.adapter,
        )
    )
    assert historical["historical"] is True and historical["current_plan_active"] is False
    with pytest.raises(FarmError):
        c.run(lambda tx: configuration.import_plan(tx, c.move["change_id"], command, c.adapter))
    assert c.configurations.get(target)["desired_revision"] == 3
    assert c.run(lambda tx: repo.control_context(tx, target))["control_paused"] is True
    before_unrelated = c.run(repo.attribution_revision)
    stable_control = c.run(lambda tx: repo.control_context(tx, target))
    unrelated = deepcopy(actual)
    unrelated["devices"][0]["interval_seconds"] = 60
    spec = GatewayConfiguration.model_validate(
        {k: v for k, v in unrelated.items() if k not in {"schema", "revision"}}
    )
    c.configurations.save(target, spec, 3, "unchanged-binding-" + str(uuid4()))
    assert c.run(repo.attribution_revision) == before_unrelated
    assert (
        c.run(lambda tx: repo.control_context(tx, target))["control_generation"]
        == stable_control["control_generation"]
    )


def test_installation_basis_boolean_cannot_reveal_foreign_company_logical_record(collection_scene):
    from test_unit_profiles_postgres import foreign_profile

    c = collection_scene
    foreign_org, _ = foreign_profile(c.s)
    first, second, record = [uuid4() for _ in range(3)]
    with c.s.owner() as connection:
        for version, identifier, previous in [(1, first, None), (2, second, first)]:
            connection.execute(
                "INSERT INTO farm.collection_changes(change_id,organization_id,record_id,revision,"
                "supersedes_change_id,operation,change_kind,occurred_at,submitted_by,original_author_id,"
                "reason,payload,resources,before_value,after_value,review_requirement) "
                "VALUES(%s,%s,%s,%s,%s,%s,'DEPLOY',%s,%s,%s,'隔离租户关联保护','{}','[]','{}','{}','EXEMPT')",
                (
                    identifier,
                    foreign_org,
                    record,
                    version,
                    previous,
                    "CREATE" if version == 1 else "CORRECT",
                    AT,
                    c.s.ids["user"],
                    c.s.ids["user"],
                ),
            )
    assert (
        c.run(
            lambda tx: tx.one(
                "SELECT farm.collection_same_installation_basis(%s,%s) AS same", (first, second)
            )
        )["same"]
        is False
    )
    with c.s.runtime() as connection:
        connection.execute("SELECT set_config('farm.actor_id',%s,true)", (c.s.ids["user"],))
        assert (
            connection.execute(
                "SELECT farm.collection_same_installation_basis(%s,%s)", (first, second)
            ).fetchone()[0]
            is False
        )
        connection.execute("SELECT set_config('farm.organization_id',%s,true)", (foreign_org,))
        assert (
            connection.execute(
                "SELECT farm.collection_same_installation_basis(%s,%s)", (first, second)
            ).fetchone()[0]
            is True
        )


def test_void_only_deployment_publishes_empty_head_and_control_pause_does_not_revive_it(collection_scene):
    c = collection_scene
    gateway = c.gateways[0]
    created = c.deploy(gateway)
    cancelled = c.command(m.ChangeVoid, [("GATEWAY", gateway)])
    c.run(lambda tx: service.void(tx, created["change_id"], cancelled))
    assert c.run(lambda tx: repo.current(tx, "GATEWAY", gateway)) is None
    assert c.run(lambda tx: repo.periods(tx, "GATEWAY", gateway)) == []
    head = c.run(lambda tx: repo.state(tx, "GATEWAY", gateway))
    assert head["timeline_version"] == head["version"] == 2
    assert (
        c.sql("SELECT count(*) AS n FROM farm.gateway_deployment_periods WHERE gateway_id=%s", (gateway,))[0][
            "n"
        ]
        == 1
    )
    pause = c.command(m.ControlPause, [("GATEWAY", gateway)])
    c.run(lambda tx: service.pause(tx, gateway, pause))
    after = c.run(lambda tx: repo.state(tx, "GATEWAY", gateway))
    assert after["version"] == 3 and after["timeline_version"] == 2
    context = c.run(lambda tx: repo.control_context(tx, gateway))
    assert context["deployment_period_id"] is None and context["control_paused"] is True
    assert resolve(c, AT + timedelta(days=1))["resolution_state"] == "UNPROVEN"


def test_late_a_to_c_conflicts_with_recorded_a_to_b_then_reviewer_correction_restores_attribution(
    collection_scene,
):
    c = collection_scene
    source, target = c.gateways
    c.deploy(source)
    c.deploy(target, c.s.ids["ua2"])
    sensor = c.register()["physical_asset_id"]
    later_body = c.command(
        m.SensorTransfer,
        [("SENSOR", sensor), ("GATEWAY", source), ("GATEWAY", target)],
        target_gateway_id=target,
        target_bus_id="rs485-1",
        target_modbus_address=7,
        source_config_revision=1,
        target_config_revision=1,
        occurred_at=AT + timedelta(days=4),
    )
    later = c.run(lambda tx: service.transfer(tx, sensor, later_body))
    detail = c.run(lambda tx: service.change_detail(tx, later["change_id"]))
    actual = {
        **c.payloads[target]["config"],
        "devices": [detail["payload"]["configuration_plan"]["target_device"]],
    }
    actual_hash = archive(c, target, actual, 2)
    channel = actual["devices"][0]["channels"][0]
    metric = next(
        o["metric_code"]
        for o in actual["devices"][0]["template"]["outputs"]
        if o["channel_key"] == channel["channel_key"]
    )

    def sample():
        return c.run(
            lambda tx: repo.resolve_collection(
                tx,
                target,
                2,
                actual_hash,
                actual["devices"][0]["asset_id"],
                channel["channel_id"],
                channel["binding_revision"],
                AT + timedelta(days=5),
                config_epoch=1,
                metric_code=metric,
            )
        )

    assert sample()["resolution_state"] == "RESOLVED"
    before_control = c.run(lambda tx: repo.control_context(tx, target))
    confirmed = c.command(
        m.ControlReconfirmation,
        [("GATEWAY", target)],
        generation=before_control["control_generation"],
        deployment_version=before_control["deployment_version"],
        unit_id=before_control["unit_id"],
        equipment_set_hash=before_control["equipment_set_hash"],
    )
    c.run(lambda tx: service.reconfirm(tx, target, confirmed))
    assert c.run(lambda tx: repo.control_context(tx, target))["control_paused"] is False
    # 两条真实STORED归档行仅在本次新库，后续pending入口须显示安全原始值。
    from psycopg.types.json import Jsonb

    from huahai_iot_farm import collection_pending as pending

    unit = next(
        o["unit"]
        for o in actual["devices"][0]["template"]["outputs"]
        if o["channel_key"] == channel["channel_key"]
    )
    raw_events = []
    for seconds in [0, 1]:
        event = str(uuid4())
        observed = int((AT + timedelta(days=5, seconds=seconds)).timestamp() * 1000)
        frozen = {
            "gateway_id": target,
            "station_id": c.s.ids["a"],
            "node_id": actual["node_id"],
            "config_epoch": 1,
            "config_revision": 2,
            "binding_revision": channel["binding_revision"],
            "asset_id": actual["devices"][0]["asset_id"],
            "point_id": actual["devices"][0]["point_id"],
            "channel_id": channel["channel_id"],
            "metric_code": metric,
            "unit": unit,
            "value": 5.2,
            "quality": "SUSPECT",
            "calibration_state": "UNVERIFIED",
            "control_eligible": False,
            "source_type": "TEST_GENERATOR",
            "data_truth": "TEST_ONLY",
            "interval_seconds": 30,
        }
        c.sql(
            "INSERT INTO iot.channel_ingest(event_id,gateway_id,station_id,message_id,payload_hash,"
            "canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state,stored_at) "
            "VALUES(%s,%s,%s,%s,%s,'{}',%s,%s,%s,%s,'STORED',now())",
            (
                event,
                target,
                c.s.ids["a"],
                event,
                "a" * 64,
                Jsonb(frozen),
                hashlib.sha256((target + channel["channel_id"]).encode()).hexdigest(),
                observed,
                observed,
            ),
        )
        raw_events.append(event)

    def pending_values(cursor=None, user=None):
        def get(tx):
            tx.pagination = (b"isolated-pending-cursor-key", cursor, 1, {"kind": "source-conflict"})
            return pending.read(tx, sensor, AT + timedelta(days=4), AT + timedelta(days=6))

        return c.run(get, user=user)

    assert pending_values()["items"] == []
    stored_rows = c.sql(
        "SELECT event_id,frozen,state FROM iot.channel_ingest "
        "WHERE event_id=ANY(%s::uuid[]) ORDER BY event_id",
        (raw_events,),
    )
    third = str(uuid4())
    config = {**c.payloads[target]["config"], "node_id": "col-" + third}
    raw = json.dumps(config, separators=(",", ":"), ensure_ascii=False)
    with c.s.owner() as connection:
        connection.execute(
            "INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id) VALUES(%s,%s,%s,%s)",
            (third, c.s.ids["a"], "COL-" + third, config["node_id"]),
        )
        connection.execute(
            "INSERT INTO iot.sensor_configuration_versions(gateway_id,revision,node_id,station_id,"
            "canonical_payload,payload_hash,created_by) SELECT %s,1,%s,station_id,%s,%s,created_by "
            "FROM iot.sensor_configuration_versions WHERE gateway_id=%s AND revision=1",
            (third, config["node_id"], raw, hashlib.sha256(raw.encode()).hexdigest(), target),
        )
        connection.execute(
            "INSERT INTO iot.sensor_configuration_state(gateway_id,desired_revision) VALUES(%s,1)", (third,)
        )
        connection.execute(
            "INSERT INTO farm.company_reviewers(organization_id,user_id,assigned_by) VALUES(%s,%s,%s)",
            (c.s.ids["org"], c.s.ids["user"], c.s.ids["user"]),
        )
    c.deploy(third, c.s.ids["ua2"])
    late_body = c.command(
        m.SensorTransfer,
        [("SENSOR", sensor), ("GATEWAY", source), ("GATEWAY", third)],
        target_gateway_id=third,
        target_bus_id="rs485-1",
        target_modbus_address=8,
        source_config_revision=1,
        target_config_revision=1,
        occurred_at=AT + timedelta(days=2),
    )
    late = c.run(lambda tx: service.transfer(tx, sensor, late_body))
    result = sample()
    assert result["managed"] is True and result["resolution_state"] == "UNPROVEN"
    assert result["reason_code"] == "COLLECTION_SOURCE_TIMELINE_CONFLICT"
    assert result["unit_id"] is None and result["business_station_id"] is None
    state = c.run(lambda tx: service.sensor_detail(tx, sensor))
    assert state["current_deployment"] is None and state["discrepancy"]["state"] == "NEEDS_REVIEW"
    assert set(state["discrepancy"]["change_ids"]) == {str(later["change_id"]), str(late["change_id"])}
    assert c.run(lambda tx: repo.control_context(tx, target))["control_paused"] is True
    context = c.run(lambda tx: repo.control_context(tx, target))
    reconfirm = c.command(
        m.ControlReconfirmation,
        [("GATEWAY", target)],
        generation=context["control_generation"],
        deployment_version=context["deployment_version"],
        unit_id=context["unit_id"],
        equipment_set_hash=context["equipment_set_hash"],
    )
    with pytest.raises(FarmError) as error:
        c.run(lambda tx: service.reconfirm(tx, target, reconfirm))
    assert error.value.code == "COLLECTION_SOURCE_TIMELINE_CONFLICT"
    pending_page = pending_values()
    assert len(pending_page["items"]) == 1 and pending_page["has_more"] is True
    reading = pending_page["items"][0]
    assert reading["value_text"] == "5.2" and reading["quality_flags"]["control_eligible"] is False
    assert not (
        {"wire_frame", "canonical_payload", "frozen", "unit_id", "business_station_id"} & reading.keys()
    )
    assert len(pending_values(pending_page["next_cursor"])["items"]) == 1
    c.s.grant(c.s.ids["user"], "iot.telemetry.read", False)
    with pytest.raises(FarmError) as denied:
        pending_values()
    assert denied.value.status == 403
    c.s.grant(c.s.ids["user"], "iot.telemetry.read", True)
    for permission in ["collection.read", "iot.telemetry.read"]:
        c.s.grant(c.s.ids["peer"], permission, True)
    with c.s.owner() as connection:
        connection.execute(
            "UPDATE farm.company_memberships SET scope_mode='SCOPED' WHERE organization_id=%s AND user_id=%s",
            (c.s.ids["org"], c.s.ids["peer"]),
        )
        connection.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
            "SELECT %s,membership_id,%s,%s FROM farm.company_memberships "
            "WHERE organization_id=%s AND user_id=%s",
            (c.s.ids["org"], c.s.ids["ua2"], c.s.ids["user"], c.s.ids["org"], c.s.ids["peer"]),
        )
    with pytest.raises(FarmError) as denied:
        pending_values(user=c.s.ids["peer"])
    assert denied.value.status in {403, 404}
    resources = [("SENSOR", sensor), ("GATEWAY", source), ("GATEWAY", third)]
    fixed = c.command(m.ChangeVoid, resources)
    c.run(lambda tx: service.void(tx, late["change_id"], fixed))
    assert sample()["resolution_state"] == "RESOLVED" and sample()["unit_id"] == c.s.ids["ua2"]
    assert pending_values()["items"] == []
    with pytest.raises(FarmError) as stale:
        pending_values(pending_page["next_cursor"])
    assert stale.value.code == "CURSOR_INVALID"
    assert (
        c.sql(
            "SELECT event_id,frozen,state FROM iot.channel_ingest "
            "WHERE event_id=ANY(%s::uuid[]) ORDER BY event_id",
            (raw_events,),
        )
        == stored_rows
    )
    assert c.run(lambda tx: repo.control_context(tx, target))["control_paused"] is True
    with c.s.owner() as connection:
        assert connection.execute(
            "SELECT canonical_payload FROM iot.sensor_configuration_versions "
            "WHERE gateway_id=%s AND revision=2",
            (target,),
        ).fetchone()[0] == json.dumps({**actual, "revision": 2}, separators=(",", ":"), ensure_ascii=False)
        assert (
            connection.execute(
                "SELECT count(*) FROM farm.collection_changes WHERE record_id=%s", (later["record_id"],)
            ).fetchone()[0]
            == 1
        )
        assert (
            connection.execute(
                "SELECT count(*) FROM farm.collection_changes WHERE record_id=%s", (late["record_id"],)
            ).fetchone()[0]
            == 2
        )
