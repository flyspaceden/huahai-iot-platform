"""143 盒子设置按差额保存：差额对不对、只许存差额、读数仍归塘、改地址存设置、权限和迁移。

只在显式指定的本机审计库运行；保存都经真实后台 HTTP 入口和线上同一登录角色。"""
# ruff: noqa: F401,F811

import importlib.util
import json
import os
import secrets
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from test_gateway_hardware_130_postgres import NEXT, assert_reason, run_file, scene
from test_pond_maps_postgres import isolated_scene, maps_scene
from test_sensor_initialization_postgres import PREFIX, data, setup_sensor_initial_scene

from huahai_iot_admin import hash_admin_password
from huahai_iot_admin.api import AdminSettings, create_admin_app
from huahai_iot_admin.sensor_catalog import canonical_template
from huahai_iot_farm import box_changes, device_board, device_operations
from huahai_iot_farm import collection_models as m
from huahai_iot_farm import collection_repository as repo
from huahai_iot_farm import collection_service as service
from huahai_iot_farm.repository import FarmError

ROOT = Path(__file__).resolve().parents[2]
UP = NEXT / "143_box_configuration_gap.sql"
DOWN = NEXT / "rollback/143_box_configuration_gap_down.sql"
FARM = "/api/iot/farm/v1/organizations/"
BACKEND = [
    "sensor:create",
    "sensor:read",
    "sensor:update",
    "sensor:move",
    "gateway:read",
    "gateway:update",
    "gateway:create",
    "station:read",
    "organization:read",
]
COLLECTION = ["read", "register", "deploy", "transfer", "correct", "void"]


def seed(c):
    """测试库只有结构：补角色、权限和一个指标。"""
    c.execute(
        "INSERT INTO iam.roles(role_code,name) VALUES('PLATFORM_SUPER_ADMIN','平台超级管理员'),"
        "('VIEWER','查看者') ON CONFLICT DO NOTHING"
    )
    for code in [*BACKEND, "surface.backend.access"]:
        c.execute(
            "INSERT INTO iam.permissions(permission_code,resource,action) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",
            (code, *(code.split(":") if ":" in code else ("surface.backend", "access"))),
        )
    c.execute("SET LOCAL session_replication_role=replica")
    c.execute(
        "INSERT INTO iot.metric_definitions(code,name,unit,value_type,registry_status,current_version_id) "
        "VALUES(41206,'溶解氧','mg/L','NUMBER','ACTIVE',%s) ON CONFLICT DO NOTHING",
        (str(uuid4()),),
    )
    c.execute("SET LOCAL session_replication_role=origin")


class Person:
    """一个登录了电脑后台的人；business 是他的业务身份。"""

    def __init__(self, b, role="FARMER", unit=None, codes=(), shadow=False):
        user, password = str(uuid4()), secrets.token_urlsafe(24)
        login = "p143-" + uuid4().hex
        self.business = str(uuid4())
        with b.owner() as c:
            c.execute(
                "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status,mfa_status) "
                "VALUES(%s,%s,'盒子设置合成账号',%s,'ACTIVE','NOT_ENROLLED')",
                (user, login, hash_admin_password(password)),
            )
            c.execute(
                "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles "
                "WHERE role_code='VIEWER'",
                (user,),
            )
            c.execute(
                "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
                (user, b.org),
            )
            c.execute(
                "INSERT INTO farm.business_users(user_id,display_name,linked_admin_user_id) "
                "VALUES(%s,'盒子设置合成账号',%s)",
                (self.business, user),
            )
            self.membership = str(
                c.execute(
                    "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
                    "VALUES(%s,%s,%s,%s) RETURNING membership_id",
                    (b.org, self.business, role, "SCOPED" if unit else "ALL_COMPANY"),
                ).fetchone()[0]
            )
            if unit:
                c.execute(
                    "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
                    "VALUES(%s,%s,%s,%s)",
                    (b.org, self.membership, unit, b.s.ids["user"]),
                )
            for code in codes:
                c.execute(
                    "INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,"
                    "allowed,updated_by) VALUES(%s,%s,%s,true,%s)",
                    (b.org, self.membership, code, b.s.ids["user"]),
                )
            if not shadow:
                c.execute(
                    "INSERT INTO iam.function_permission_sets(user_id,organization_id,grants,updated_by) "
                    "VALUES(%s,%s,%s,%s)",
                    (user, b.org, Jsonb([{"permission_code": k, "allowed": True} for k in BACKEND]), user),
                )
        self.http = TestClient(b.app, base_url=b.origin)
        response = self.http.post(
            PREFIX + "/auth/login",
            json={"login_name": login, "password": password},
            headers={"Origin": b.origin},
        )
        if shadow:  # 手机号账号的登录名是摘要，个人调整只对这种账号生效；它不能用密码登录，所以登录后再改
            with b.owner() as c:
                c.execute("SET LOCAL session_replication_role=replica")
                c.execute(
                    "UPDATE iam.admin_users SET login_name=%s WHERE user_id=%s",
                    ("sms_" + secrets.token_hex(32), user),
                )
        self.user, self.headers = user, {"Origin": b.origin, "X-CSRF-Token": data(response)["csrf_token"]}

    def send(self, method, path, body=None, key=None):
        return self.http.request(
            method, path, json=body, headers={**self.headers, "Idempotency-Key": key or uuid4().hex}
        )


class Boxes:
    """几台装在塘里的真实盒子，设置都经后台普通保存。"""

    def __init__(self, s, initial):
        self.s, self.owner, self.org, self.template = s, s.owner, s.ids["org"], initial.template
        self.ua, self.origin = s.ids["ua"], initial.origin
        self.app = create_admin_app(
            repository=initial.repo,
            farm_service=s.service,
            function_permission_service=initial.functions,
            settings=AdminSettings(
                allowed_origins=frozenset({initial.origin}),
                sensor_config_enabled=True,
                sensor_diagnostic_enabled=True,
                sensor_address_enabled=True,
                require_login_mfa=False,
            ),
        )
        self.ua2 = str(uuid4())
        with self.owner() as c:
            c.execute(
                "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name) "
                "VALUES(%s,%s,%s,%s,'POND','差额测试塘2')",
                (self.ua2, self.org, s.ids["a"], s.ids["ga"]),
            )
        self.boss = Person(self, "COMPANY_ADMIN", codes=["collection." + a for a in COLLECTION])

        # 换盒、换新盒子的接口以后就这样调用；路径借“换盒”的权限
        @self.app.post(FARM + "{organization_id}/collection/test/{gateway_id}/transfers")
        def sync(request: Request, organization_id: UUID, gateway_id: UUID, body: dict):
            actor = s.service.context(request, organization_id, True)
            base = body.get("base")
            return s.service.box_changes.sync(
                actor,
                organization_id,
                gateway_id,
                [UUID(v) for v in body["ids"]],
                None if base is None else box_changes.BaseSettings(buses=tuple(base)),
            )

    def sql(self, query, params=()):
        with self.owner() as c:
            c.row_factory = dict_row
            cursor = c.execute(query, params)
            return cursor.fetchall() if cursor.description else []

    def add(self, unit=None, hardware=None):
        gateway = str(uuid4())
        with self.owner() as c:
            c.execute(
                "INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,auth_status) "
                "VALUES(%s,%s,%s,%s,'PENDING')",
                (gateway, self.s.ids["a"], "G143-" + gateway, "g143-" + gateway),
            )
            c.execute(
                "INSERT INTO farm.gateway_pond_targets(organization_id,station_id,unit_id,gateway_id,recorded_by,"
                "recorded_at) VALUES(%s,%s,%s,%s,%s,now()-interval '1 day')",
                (self.org, self.s.ids["a"], unit or self.ua, gateway, self.boss.user),
            )
            if hardware:
                c.execute(
                    "INSERT INTO iot.sensor_app_gateway_capabilities(gateway_id,hardware,vendor_firmware,"
                    "config_schema,launcher_version) VALUES(%s,%s,'1.0.0','HH-CONFIG-v1','1.0.0')",
                    (gateway, hardware),
                )
        return gateway

    def config(self, gateway, revision=None):
        row = self.sql(
            "SELECT v.canonical_payload FROM iot.sensor_configuration_versions v JOIN iot.sensor_configuration_state "
            "s USING(gateway_id) WHERE v.gateway_id=%s AND v.revision=coalesce(%s,s.desired_revision)",
            (gateway, revision),
        )
        return json.loads(row[0]["canonical_payload"]) if row else None

    def assets(self, gateway):
        return {d["asset_id"] for d in self.config(gateway)["devices"]}

    def probe(self, unit, address, **changes):
        point = str(uuid4())
        with self.owner() as c:
            c.execute(
                "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) VALUES(%s,%s,%s,%s)",
                (point, self.s.ids["a"], "差额测点" + point, self.boss.user),
            )
            c.execute(
                "INSERT INTO farm.pond_measurement_points(point_id,organization_id,unit_id) VALUES(%s,%s,%s)",
                (point, self.org, unit),
            )
        return {
            "asset_id": "probe-" + uuid4().hex,
            "point_id": point,
            "bus_id": "rs485-1",
            "modbus_address": address,
            "interval_seconds": 30,
            "template": canonical_template(self.template),
            "channels": [{"channel_id": "ch-" + uuid4().hex, "channel_key": "oxygen", "binding_revision": 1}],
            **changes,
        }

    def save(self, gateway, devices, unit=None, buses=None, person=None):
        """后台“盒子设置”页的普通保存。"""
        now = self.config(gateway)
        return (person or self.boss).send(
            "POST",
            f"{PREFIX}/gateways/{gateway}/configuration",
            {
                "unit_id": unit or self.ua,
                "expected_revision": now["revision"] if now else 0,
                "desired": {
                    "node_id": "g143-" + gateway,
                    "buses": buses or (now["buses"] if now else [{"bus_id": "rs485-1"}]),
                    "devices": devices,
                },
            },
        )

    def filled(self, *addresses, unit=None):
        """一台盒子，按给的地址接好探头。返回 (盒子, [实物编号…])，次序同地址。"""
        gateway = self.add(unit)
        devices = [self.probe(unit or self.ua, address) for address in addresses]
        data(self.save(gateway, devices, unit))
        return gateway, [self.physical(gateway, d["asset_id"]) for d in devices]

    def physical(self, gateway, asset):
        return str(
            self.sql(
                "SELECT physical_asset_id FROM farm.physical_sensor_assets WHERE origin_gateway_id=%s AND "
                "origin_technical_asset_id=%s",
                (gateway, asset),
            )[0]["physical_asset_id"]
        )

    def run(self, callback, person=None):
        return self.s.service.repository.run(UUID((person or self.boss).business), UUID(self.org), callback)

    def command(self, model, resources, **values):
        return model(
            client_command_id=uuid4(),
            reason="差额测试",
            expected=self.run(lambda tx: repo.expected(tx, set(resources))),
            **values,
        )

    def move(self, sensor, target, address=1, person=None, late=0, **values):
        source = str(self.run(lambda tx: repo.current(tx, "SENSOR", sensor))["gateway_id"])
        body = self.command(
            m.SensorTransfer,
            [("SENSOR", sensor), ("GATEWAY", source), ("GATEWAY", target)],
            target_gateway_id=target,
            target_bus_id="rs485-1",
            target_modbus_address=address,
            source_config_revision=self.config(source)["revision"],
            target_config_revision=self.config(target)["revision"],
            occurred_at=datetime.now(UTC) + timedelta(minutes=late),
            **values,
        )
        return self.run(lambda tx: service.transfer(tx, sensor, body), person)["change_id"]

    def change(self, operation, change_id, *resources, **values):
        model = {"void": m.ChangeVoid, "correct": m.ChangeCorrection}[operation]
        body = self.command(model, resources, **values)
        return self.run(lambda tx: getattr(service, operation)(tx, change_id, body))["change_id"]

    def remove(self, sensor, gateway):
        body = self.command(m.SensorRemoval, [("SENSOR", sensor), ("GATEWAY", gateway)], reason_code="BROKEN")
        return self.run(lambda tx: service.remove(tx, sensor, body))["change_id"]

    def gap(self, gateway):
        return self.run(
            lambda tx: tx.one("SELECT farm.collection_box_configuration_gap(%s) AS v", (gateway,))
        )["v"]

    def sides(self, gateway):
        gap = self.gap(gateway)
        return ([i["physical_asset_id"] for i in gap["remove"]], [i["physical_asset_id"] for i in gap["add"]])

    def sync(self, gateway, ids=(), base=None, person=None):
        response = (person or self.boss).send(
            "POST",
            f"{FARM}{self.org}/collection/test/{gateway}/transfers",
            {"ids": [str(i) for i in ids], "base": base},
        )
        assert response.status_code == 200, response.text
        return response.json()

    def resend(self, gateway, person=None):
        return (person or self.boss).send(
            "POST",
            f"{FARM}{self.org}/collection/gateways/{gateway}/configuration-syncs",
            {"client_command_id": str(uuid4())},
        )

    def unregistered(self, address):
        """一台老盒子：设置里有一只探头，平台上没有登记过实物。返回 (盒子, 设备号)。"""
        gateway, [sensor] = self.filled(address)
        [asset] = self.assets(gateway)
        with self.owner() as c:
            c.execute("SET LOCAL session_replication_role=replica")
            for table in ("sensor_config_pond_targets", "sensor_channel_instances", "collection_resources"):
                column = "id" if table == "collection_resources" else "physical_asset_id"
                c.execute(f"DELETE FROM farm.{table} WHERE {column}=%s", (sensor,))
            c.execute("DELETE FROM farm.physical_sensor_assets WHERE physical_asset_id=%s", (sensor,))
        return gateway, asset

    def answered(self, gateway, status, reported=None):
        """盒子回话：收下了（APPLIED）或没有接受（FAILED）最新一版。"""
        with self.owner() as c:
            c.execute("SET LOCAL session_replication_role=replica")
            c.execute(
                "UPDATE iot.sensor_configuration_state s SET sync_status=%s,reported_revision=v.revision,"
                "reported_hash=v.payload_hash FROM iot.sensor_configuration_versions v WHERE s.gateway_id=%s "
                "AND v.gateway_id=s.gateway_id AND v.revision=%s",
                (status, gateway, reported or self.config(gateway)["revision"]),
            )

    def board(self, device, person=None):
        items = self.run(lambda tx: device_board.devices(tx), person)["items"]
        return next(i for i in items if str(i["device_id"]) == device)

    def owners(self, gateway):
        """盒子最新设置里每只探头现在的读数归哪口塘：{设备号: 塘 | None}。"""
        config = self.config(gateway)
        rows = self.sql(
            "SELECT d->>'asset_id' AS asset,farm.resolve_collection_source(v.gateway_id,1,v.revision,"
            "v.payload_hash::text,d->>'asset_id',c->>'channel_id',(c->>'binding_revision')::bigint,"
            "clock_timestamp(),41206) AS a FROM iot.sensor_configuration_versions v,"
            "jsonb_array_elements(v.canonical_payload::jsonb->'devices') d,jsonb_array_elements(d->'channels') c "
            "WHERE v.gateway_id=%s AND v.revision=%s",
            (gateway, config["revision"]),
        )
        return {
            r["asset"]: r["a"].get("unit_id") if r["a"]["resolution_state"] == "RESOLVED" else None
            for r in rows
        }


@pytest.fixture
def b(maps_scene, monkeypatch):
    owner_dsn = conninfo_to_dict(Path(os.environ["HUAI_FARM_REHEARSAL_OWNER_DSN_FILE"]).read_text())
    admin_dsn = make_conninfo(**{**owner_dsn, "user": "huahai_admin_login"})  # 测试库各登录角色同一个密码
    with maps_scene.owner() as c:
        seed(c)
    initial = setup_sensor_initial_scene(maps_scene, admin_dsn=admin_dsn)
    from huahai_iot_admin.function_permissions import (
        FunctionPermissionService,
        PostgresFunctionPermissionStore,
    )
    from huahai_iot_admin.postgres_repository import PostgresAdminRepository

    initial.repo = PostgresAdminRepository(connect_factory=lambda: psycopg.connect(admin_dsn))
    initial.functions = FunctionPermissionService(initial.repo, PostgresFunctionPermissionStore(initial.repo))
    boxes = Boxes(maps_scene, initial)
    yield boxes
    with boxes.owner() as c:  # 留着会挡别的用例：上架的型号挡同名型号，两路的设置和型号挡 131、130 回退
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute("DELETE FROM iot.sensor_template_platform WHERE source_organization_id=%s", (boxes.org,))
        c.execute(
            "DELETE FROM iot.sensor_app_gateway_capabilities WHERE gateway_id IN "
            "(SELECT gateway_id FROM iot.gateways WHERE node_id LIKE 'g143-%%')"
        )
        for table in ("state", "versions"):
            c.execute(
                f"DELETE FROM iot.sensor_configuration_{table} WHERE gateway_id IN (SELECT gateway_id FROM "
                "iot.sensor_configuration_versions WHERE node_id LIKE 'g143-%%' "
                "AND jsonb_array_length(canonical_payload::jsonb->'buses')>1)"
            )
    initial.client.close()


def ok(result):
    assert result["saved"] is True and result["pending_reason"] is None, result
    return result["revision"]


# ── 差额和保存 ───────────────────────────────────────────────────────────────


def test_move_is_gone_from_one_box_and_waiting_on_the_other(b):
    source, [first, second] = b.filled(1, 2)
    target, [other] = b.filled(5)
    assert b.sides(source) == b.sides(target) == ([], [])
    change = b.move(first, target)
    assert b.sides(source) == ([first], []) and b.sides(target) == ([], [first])
    assert ok(b.sync(source)) == 2 and ok(b.sync(target, [change])) == 2
    assert b.sides(source) == b.sides(target) == ([], [])
    assert len(b.assets(source)) == 1 and len(b.assets(target)) == 2
    # 换盒以后同盒别的探头（只登记了计划的）、换过来的，新一版设置下的读数都归塘
    assert set(b.owners(source).values()) == set(b.owners(target).values()) == {b.ua}
    assert b.sql(
        "SELECT count(*) AS n FROM farm.physical_sensor_assets WHERE origin_gateway_id=%s", (target,)
    ) == [{"n": 1}]
    # 再发不多存；指定的已经存过也算好
    assert ok(b.sync(source)) == 2 and ok(b.sync(target, [change])) == 2


def test_normal_save_after_a_probe_came_from_another_box(b):
    source, [first] = b.filled(1)
    target, _ = b.filled(5)
    ok(b.sync(target, [b.move(first, target)]))
    devices = b.config(target)["devices"]
    devices[0]["interval_seconds"] = devices[1]["interval_seconds"] = 60
    data(b.save(target, devices))
    assert len(b.owners(target)) == 2 and set(b.owners(target).values()) == {b.ua}


def test_only_the_difference_can_be_saved(b, monkeypatch):
    source, [first, second] = b.filled(1, 2)
    target, _ = b.filled(5)
    ids = [b.move(first, target), b.move(second, target, 2)]
    assert len(b.sides(target)[1]) == 2
    ok(b.sync(target, ids[:1]))  # 只加指定的
    assert b.sides(target) == ([], [second])
    changes = b.s.service.box_changes.configurations
    real, seen = changes._configuration, []

    def tampered(change):
        def build(node, buses, devices):
            devices = json.loads(json.dumps(devices))
            change(devices)
            seen.append(1)
            return real(node, buses, devices)

        monkeypatch.setattr(changes, "_configuration", build)

    for change in (
        lambda d: d.append(b.probe(b.ua, 9)),  # 多一只
        lambda d: d.pop(),  # 少一只
        lambda d: d[0].update(interval_seconds=600),
        lambda d: d[0].update(enabled=False),
    ):
        tampered(change)
        result = b.sync(target, ids[1:])
        assert result["saved"] is False and result["pending_reason"] == box_changes.BUSY, result
    assert len(seen) == 12 and b.config(target)["revision"] == 2


def test_probe_deleted_in_settings_stays_deleted(b):
    source, [first] = b.filled(1)
    target, _ = b.filled(5)
    change = b.move(first, target)
    ok(b.sync(target, [change]))
    data(b.save(target, [d for d in b.config(target)["devices"] if d["modbus_address"] == 5]))
    assert b.sides(target) == ([], [])
    data(b.resend(target), 201)
    assert len(b.assets(target)) == 1
    assert b.sync(target, [change])["pending_reason"] == box_changes.CHANGED


@pytest.mark.parametrize(("hardware", "buses"), [("ED1-V2", ["rs485-1"]), ("ED2-V1", ["rs485-1", "rs485-2"])])
def test_new_box_gets_settings_without_probes(b, hardware, buses):
    gateway = b.add(hardware=hardware)
    assert ok(b.sync(gateway)) == 0 and b.config(gateway) is None
    assert ok(b.sync(gateway, base=[{"baudrate": 4800, "parity": "E"}, {"baudrate": 19200}])) == 1
    config = b.config(gateway)
    assert [x["bus_id"] for x in config["buses"]] == buses and config["devices"] == []
    assert [x["baudrate"] for x in config["buses"]] == [4800, 19200][: len(buses)]
    raw = b.sql(
        "SELECT canonical_payload AS p FROM iot.sensor_configuration_versions WHERE gateway_id=%s", (gateway,)
    )
    sys.path.insert(0, str(ROOT / "firmware/ed1_v2"))
    spec = importlib.util.spec_from_file_location(
        "control_runtime_143", ROOT / "firmware/ed1_v2/control_runtime.py"
    )
    runtime = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runtime)
    snapshot = runtime.strict_snapshot_validate(raw[0]["p"].encode(), expected_node="g143-" + gateway)
    assert snapshot["devices"] == []
    # 一只探头都没有时还能换通信参数
    assert ok(b.sync(gateway, base=[{}, {}])) == 2
    assert b.config(gateway)["buses"][0]["baudrate"] == 9600


def test_five_probes_make_one_version(b):
    source, probes = b.filled(1, 2, 3, 4, 5)
    target = b.add()
    ok(b.sync(target, base=[]))
    ids = [b.move(probe, target, n) for n, probe in enumerate(probes, 1)]
    assert ok(b.sync(target, ids)) == 2 and ok(b.sync(source)) == 2
    assert b.assets(source) == set() and len(b.assets(target)) == 5
    assert set(b.owners(target).values()) == {b.ua}


def test_two_probes_leave_to_different_boxes_at_once(b):
    source, probes = b.filled(1, 2, 3)
    for probe in probes[:2]:
        target, _ = b.filled(7)
        ok(b.sync(target, [b.move(probe, target)]))
    assert sorted(b.sides(source)[0]) == sorted(probes[:2])
    assert ok(b.sync(source)) == 2 and len(b.assets(source)) == 1
    assert set(b.owners(source).values()) == {b.ua}


def test_removed_probe_leaves_the_settings(b):
    source, [first, second] = b.filled(1, 2)
    b.remove(first, source)
    [item] = b.gap(source)["remove"]
    assert (item["physical_asset_id"], item["change_kind"], item["plan_change_id"]) == (first, "REMOVE", None)
    ok(b.sync(source))
    assert len(b.assets(source)) == 1 and set(b.owners(source).values()) == {b.ua}


def test_voided_move_comes_back_with_its_readings(b):
    """换出去又撤销：两边都发过设置了，撤销以后原来那台要加回来，读数照样归塘。"""
    source, [first, second] = b.filled(1, 2)
    target, _ = b.filled(5)
    change = b.move(first, target)
    ok(b.sync(source))
    ok(b.sync(target, [change]))
    voided = b.change("void", change, ("SENSOR", first), ("GATEWAY", source), ("GATEWAY", target))
    assert b.sides(source) == ([], [first]) and b.sides(target) == ([first], [])
    ok(b.sync(target))
    data(b.resend(source), 201)
    assert b.sides(source) == b.sides(target) == ([], [])
    assert len(b.owners(source)) == 2 and set(b.owners(source).values()) == {b.ua}
    assert len(b.owners(target)) == 1
    assert voided


def test_voided_before_anything_was_sent_changes_nothing(b):
    source, [first] = b.filled(1)
    target, _ = b.filled(5)
    change = b.move(first, target)
    b.change("void", change, ("SENSOR", first), ("GATEWAY", source), ("GATEWAY", target))
    assert b.sides(source) == b.sides(target) == ([], [])
    devices = b.config(source)["devices"]
    devices[0]["interval_seconds"] = 60
    data(b.save(source, devices))
    assert set(b.owners(source).values()) == {b.ua}


def test_corrected_move_follows_the_last_version(b):
    source, [first] = b.filled(1)
    wrong, _ = b.filled(5)
    right, _ = b.filled(6)
    change = b.move(first, wrong)
    ok(b.sync(wrong, [change]))
    fixed = b.change(
        "correct",
        change,
        *(("GATEWAY", g) for g in (source, wrong, right)),
        ("SENSOR", first),
        target_gateway_id=right,
        target_bus_id="rs485-1",
        target_modbus_address=1,
        source_config_revision=1,
        target_config_revision=1,
        occurred_at=datetime.now(UTC),
    )
    assert b.sides(wrong) == ([first], []) and b.sides(right) == ([], [first])
    ok(b.sync(right, [fixed]))
    ok(b.sync(wrong))
    ok(b.sync(source))
    assert [b.sides(g) for g in (source, wrong, right)] == [([], [])] * 3
    assert len(b.owners(right)) == 2 and set(b.owners(right).values()) == {b.ua}


@pytest.mark.parametrize("undo", ["void", "correct"])
def test_unregistered_probe_stays_after_a_mistaken_claim(b, undo):
    """老盒子上没登记的探头被认成换过来的那只，后来撤销或更正走：它还在那台上用着，不能去掉。"""
    source, [first] = b.filled(1)
    old, asset = b.unregistered(5)
    right, _ = b.filled(6)
    change = b.move(first, old, 5, target_technical_asset_id=asset)
    assert b.sides(old) == ([], [])
    where = [("SENSOR", first), ("GATEWAY", source), ("GATEWAY", old)]
    if undo == "void":
        b.change("void", change, *where)
    else:
        b.change(
            "correct",
            change,
            *where,
            ("GATEWAY", right),
            target_gateway_id=right,
            target_bus_id="rs485-1",
            target_modbus_address=1,
            source_config_revision=1,
            target_config_revision=1,
            occurred_at=datetime.now(UTC),
        )
    assert b.sides(old) == ([], [])
    data(b.resend(old), 201)
    assert b.assets(old) == {asset} and b.config(old)["revision"] == 1


def test_claimed_probe_that_really_left_is_taken_out(b):
    """认对了，后来又从那台换走：有登记证明已经不在，照常去掉。"""
    source, [first] = b.filled(1)
    old, asset = b.unregistered(5)
    target, _ = b.filled(6)
    b.move(first, old, 5, target_technical_asset_id=asset)
    b.move(first, target)
    assert b.sides(old) == ([first], [])
    ok(b.sync(old))
    assert b.assets(old) == set()


@pytest.mark.parametrize("late", [0, 3])
def test_second_move_can_be_sent_to_both_boxes_at_once(b, late):
    """手机时间快几分钟：第二次换盒的那一刻还没到，也按刚换过处理。"""
    source, [first] = b.filled(1)
    middle, _ = b.filled(5)
    target, _ = b.filled(6)
    ok(b.sync(middle, [b.move(first, middle)]))
    change = b.move(first, target, late=late)
    assert b.sides(middle) == ([first], []) and b.sides(target) == ([], [first])
    assert ok(b.sync(middle)) == 3 and ok(b.sync(target, [change])) == 2
    assert len(b.assets(middle)) == 1 and len(b.assets(target)) == 2


def test_unproven_probe_is_reported_instead_of_success(b):
    source, [first, second] = b.filled(1, 2)
    target, _ = b.filled(5)
    change = b.move(first, target)
    with b.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute(
            "UPDATE farm.sensor_installation_periods SET resolution_state='UNPROVEN',"
            "discrepancy_codes='[\"COLLECTION_SOURCE_TIMELINE_CONFLICT\"]',related_change_ids=jsonb_build_array(%s::text) "
            "WHERE physical_asset_id=%s",
            (change, first),
        )
    for box in (source, target):
        assert b.sides(box) == ([], [])
        assert b.sync(box) == {"saved": False, "revision": 1, "pending_reason": box_changes.UNPROVEN}
        assert data(b.resend(box), 201)["boxes"][0]["pending_reason"] == box_changes.UNPROVEN


def test_rejected_settings_are_sent_again_as_a_new_version(b):
    gateway, _ = b.filled(1, 2)

    def resend():
        [box] = data(b.resend(gateway), 201)["boxes"]
        assert (box["saved"], box["pending_reason"]) == (True, None)
        return b.config(gateway)["revision"]

    b.answered(gateway, "APPLIED")
    assert resend() == 1  # 盒子收下了，没有什么要再发的
    before = b.config(gateway)
    with b.owner() as c:
        c.execute(
            "UPDATE iot.sensor_configuration_state SET sync_status='FAILED',reported_revision=NULL,"
            "reported_hash=NULL WHERE gateway_id=%s",
            (gateway,),
        )
    assert resend() == 2
    assert {**b.config(gateway), "revision": 1} == before
    state = "SELECT sync_status FROM iot.sensor_configuration_state WHERE gateway_id=%s"
    assert b.sql(state, (gateway,)) == [{"sync_status": "WAITING_DEVICE"}]
    assert set(b.owners(gateway).values()) == {b.ua}
    assert resend() == 2  # 还在等盒子取，不多存
    with b.owner() as c:
        c.execute(
            "UPDATE iot.sensor_configuration_state SET sync_status='FAILED' WHERE gateway_id=%s", (gateway,)
        )
    assert resend() == 3


def test_database_refuses_the_same_content_unless_rejected(b, monkeypatch):
    gateway, _ = b.filled(1)
    changes = b.s.service.box_changes.configurations
    real = changes._call

    def pretend(action, name, *args, **kwargs):
        value = real(action, name, *args, **kwargs)
        if name == "box_change_context":
            value["gap"]["sync_status"] = "FAILED"
        return value

    monkeypatch.setattr(changes, "_call", pretend)
    from huahai_iot_admin.metadata_repository import MetadataRepositoryError

    with b.owner() as c:
        c.execute(
            "UPDATE iot.sensor_configuration_state SET sync_status='FAILED' WHERE gateway_id=%s", (gateway,)
        )
    real_save = changes.save

    def settled(*args, **kwargs):  # 读完以后盒子又收下了
        with b.owner() as c:
            c.execute(
                "UPDATE iot.sensor_configuration_state SET sync_status='APPLIED' WHERE gateway_id=%s",
                (gateway,),
            )
        with pytest.raises(MetadataRepositoryError) as error:
            real_save(*args, **kwargs)
        assert error.value.reason_code == "BOX_CHANGE_MISMATCH"
        raise error.value

    monkeypatch.setattr(changes, "save", settled)
    assert data(b.resend(gateway), 201)["boxes"][0]["saved"] is True
    assert b.config(gateway)["revision"] == 1


def test_move_voided_while_sending_is_not_called_saved(b, monkeypatch):
    source, [first] = b.filled(1)
    target, _ = b.filled(5)
    change = b.move(first, target)
    changes = b.s.service.box_changes.configurations
    real = changes.save
    calls = []

    def voided_first(*args, **kwargs):
        if not calls:
            b.change("void", change, ("SENSOR", first), ("GATEWAY", source), ("GATEWAY", target))
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(changes, "save", voided_first)
    assert b.sync(target, [change]) == {
        "saved": False,
        "revision": 1,
        "pending_reason": box_changes.CHANGED,
    }
    assert b.config(target)["revision"] == 1


def test_saving_before_a_removal_was_sent_says_what_to_do(b):
    """取下没发、盒子又换了塘：普通保存存不了，要说清楚先再发一次。"""
    gateway, [first, second] = b.filled(1, 2)
    b.remove(first, gateway)
    body = b.command(
        m.DeploymentMove, [("GATEWAY", gateway)], target_unit_id=b.ua2, occurred_at=datetime.now(UTC)
    )
    b.run(lambda tx: service.deploy(tx, gateway, body))
    devices = b.config(gateway)["devices"]
    for device in devices:
        device["interval_seconds"] = 60
    refused = b.save(gateway, devices, unit=b.ua2)
    assert refused.status_code == 422 and "再发一次设置" in refused.json()["error"]["message"]
    data(b.resend(gateway), 201)
    devices = b.config(gateway)["devices"]
    devices[0]["interval_seconds"] = 60
    data(b.save(gateway, devices, unit=b.ua2))


def test_box_out_of_the_pond_has_nothing_to_send(b):
    source, [first] = b.filled(1)
    target, _ = b.filled(5)
    b.move(first, target)
    body = b.command(m.GatewayRetirement, [("GATEWAY", source)], occurred_at=datetime.now(UTC))
    b.run(lambda tx: service.detach(tx, source, body))
    assert b.sides(source) == ([], [])


def test_box_moved_to_another_pond_keeps_readings_after_a_normal_save(b):
    gateway, [first, second] = b.filled(1, 2)
    body = b.command(
        m.DeploymentMove, [("GATEWAY", gateway)], target_unit_id=b.ua2, occurred_at=datetime.now(UTC)
    )
    b.run(lambda tx: service.deploy(tx, gateway, body))
    assert set(b.owners(gateway).values()) == {b.ua2}
    devices = b.config(gateway)["devices"]
    devices[0]["interval_seconds"] = 60
    data(b.save(gateway, devices, unit=b.ua2))
    assert set(b.owners(gateway).values()) == {b.ua2}
    target, _ = b.filled(5)
    ok(b.sync(target, [b.move(first, target)]))
    ok(b.sync(gateway))
    assert set(b.owners(gateway).values()) == {b.ua2}


def test_address_taken_and_reading_too_often_are_explained(b):
    source, [first] = b.filled(1)
    target, _ = b.filled(5)
    change = b.move(first, target, 6)
    data(b.save(target, [*b.config(target)["devices"], b.probe(b.ua, 6)]))
    result = b.sync(target, [change])
    assert (result["saved"], result["revision"]) == (False, 2)
    assert result["pending_reason"] == box_changes.address_taken(6)
    sent = data(b.resend(target), 201)
    assert sent == {
        "change_id": None,
        "boxes": [
            {"gateway_id": target, "saved": False, "pending_reason": result["pending_reason"]},
            {"gateway_id": source, "saved": False, "pending_reason": device_operations.HELD},
        ],
    }
    assert all("总线" not in text for text in [*box_changes.REASONS.values(), box_changes.FAILED])
    for code in ("BUS_CAPACITY_EXCEEDED", "MESSAGE_CAPACITY_EXCEEDED", "SERIALIZATION_CONFLICT"):
        assert box_changes.REASONS[code].endswith("。")


def test_board_shows_the_difference(b):
    source, [first, second] = b.filled(1, 2)
    target, _ = b.filled(5)
    change = str(b.move(first, target))
    b.remove(second, source)

    def board(person=None):
        items = b.run(lambda tx: device_board.devices(tx), person)["items"]
        return {str(i["device_id"]): i for i in items}

    items = board()
    plans = [(p["plan"], p["gateway_id"]) for p in items[first]["pending_changes"]]
    assert sorted(plans) == [("SOURCE", source), ("TARGET", target)]
    # 取下的没有能给旧网页用的换盒编号，但照样标待同步
    assert items[source]["pending_changes"] == [{"change_id": change, "plan": "SOURCE", "gateway_id": source}]
    ok(b.sync(source))
    ok(b.sync(target, [change]))
    items = board()
    assert all(items[d]["config_pending"] is False for d in (source, target, first))


# ── 旧的“换盒并同步设置” ────────────────────────────────────────────────────────


def test_old_import_keeps_other_probes_readings_and_copies_platform_model(b):
    """旧网页的导入路径：平台共用的型号要能真存下来，同盒只登记了计划的探头也要接着归塘。"""
    with b.owner() as c:  # 型号在平台上架，本公司还没有这一份
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute("DELETE FROM iot.sensor_template_platform")
        names = [
            r[0]
            for r in c.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_schema='iot' AND table_name="
                "'sensor_template_platform' AND column_name IN (SELECT column_name FROM information_schema.columns "
                "WHERE table_schema='iot' AND table_name='sensor_template_versions')"
            ).fetchall()
        ]
        c.execute(
            f"INSERT INTO iot.sensor_template_platform({','.join(names)},source_organization_id,display_name,use_kind,"
            f"factory_address,updated_by) SELECT {','.join(names)},organization_id,'溶解氧探头','WATER',1,%s "
            "FROM iot.sensor_template_versions WHERE organization_id=%s",
            (b.boss.user, b.org),
        )
        c.execute("SET LOCAL session_replication_role=origin")
    source, [first, second] = b.filled(1, 2)
    target, _ = b.filled(5)
    with b.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute("DELETE FROM iot.sensor_template_versions WHERE organization_id=%s", (b.org,))
        c.execute("SET LOCAL session_replication_role=origin")
    change = b.move(first, target)
    path = f"{FARM}{b.org}/collection/changes/{change}/configuration-plan"
    for side in ("TARGET", "SOURCE"):
        response = b.boss.http.get(path, headers=b.boss.headers)
        plan = data(response)[side.lower()]
        saved = b.boss.send(
            "POST",
            path + "/imports",
            {
                "client_command_id": str(uuid4()),
                "reason": "同步",
                "side": side,
                "expected_change_id": str(change),
                "expected_config_revision": plan["expected_config_revision"],
                "plan_hash": plan["plan_hash"],
            },
        )
        data(saved, 201)
    assert len(b.owners(source)) == 1 and len(b.owners(target)) == 2
    assert set(b.owners(source).values()) == set(b.owners(target).values()) == {b.ua}
    assert b.sql(
        "SELECT count(*) AS n FROM iot.sensor_template_versions WHERE organization_id=%s", (b.org,)
    ) == [{"n": 1}]


# ── 权限 ─────────────────────────────────────────────────────────────────────


def test_person_who_may_only_move_probes_can_send_settings(b):
    source, [first] = b.filled(1)
    target, _ = b.filled(5)
    mover = Person(b, unit=b.ua, codes=["collection.read", "collection.transfer", "sensor:move"], shadow=True)
    change = b.move(first, target, person=mover)
    ok(b.sync(target, [change], person=mover))
    data(b.resend(source, mover), 201)
    assert b.sides(source) == b.sides(target) == ([], [])
    # 别的什么都不能改
    devices = b.config(target)["devices"]
    devices[0]["interval_seconds"] = 600
    assert b.save(target, devices, person=mover).status_code == 403
    assert b.config(target)["revision"] == 2


def test_person_without_the_move_permission_or_the_pond_is_refused(b):
    source, [first] = b.filled(1)
    target, _ = b.filled(5)
    change = b.move(first, target)
    elsewhere = Person(
        b, unit=b.ua2, codes=["collection.read", "collection.transfer", "sensor:move"], shadow=True
    )
    assert b.resend(target, elsewhere).status_code == 404
    reader = Person(b, unit=b.ua, codes=["collection.read"], shadow=True)
    assert b.resend(target, reader).status_code == 403
    # 后台那一半单独关着：登记照旧，设置存不上并说明原因
    half = Person(b, unit=b.ua, codes=["collection.read", "collection.transfer"], shadow=True)
    with b.owner() as c:
        c.execute(
            "INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,allowed,"
            "updated_by) VALUES(%s,%s,'sensor:move',false,%s)",
            (b.org, half.membership, b.s.ids["user"]),
        )
    assert b.sync(target, [change], person=half)["pending_reason"] == box_changes.NO_RIGHT
    assert b.config(target)["revision"] == 1


def test_migration_follows_personal_switches_and_rolls_back(scene):
    s = scene

    def migrate(path):
        s.conn.execute("DROP TABLE IF EXISTS _m143_contract")  # 正式执行时随提交消失
        run_file(s, path)

    def contract():
        return s.conn.execute("SELECT farm._history_contract_ok(),farm._history_contract_hash()").fetchone()

    def probe_label():
        query = "SELECT label FROM farm.permission_items WHERE item_key='add_probe'"
        return s.conn.execute(query).fetchone()[0]

    before = contract()
    migrate(DOWN)
    migrate(DOWN)
    assert (probe_label(), contract()) == ("加探头与接入新传感器", before)
    members = [
        r[0]
        for r in s.conn.execute(
            "SELECT membership_id FROM farm.company_memberships WHERE organization_id=%s ORDER BY 1",
            (s.ids["org"],),
        ).fetchall()
    ][:2]
    s.conn.execute("SELECT set_config('farm.organization_id',%s,true)", (s.ids["org"],))
    s.conn.execute(
        "DELETE FROM farm.member_permission_overrides WHERE organization_id=%s AND permission_code IN "
        "('collection.transfer','sensor:move')",
        (s.ids["org"],),
    )
    for member, allowed in zip(members, (True, False), strict=False):
        s.conn.execute(
            "INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,allowed,"
            "updated_by) VALUES(%s,%s,'collection.transfer',%s,%s)",
            (s.ids["org"], member, allowed, s.ids["user"]),
        )

    def switches(code):
        return s.conn.execute(
            "SELECT membership_id,allowed FROM farm.member_permission_overrides WHERE organization_id=%s "
            "AND permission_code=%s ORDER BY 1",
            (s.ids["org"], code),
        ).fetchall()

    migrate(UP)
    migrate(UP)
    assert (probe_label(), contract()) == ("加探头", before)
    # 后台账号的单独授权里也会存这个码：留着的话，回退后再保存这个账号会被拒
    keep = {"permission_code": "gateway:read", "allowed": True}
    admin = s.conn.execute("SELECT user_id FROM iam.admin_users LIMIT 1").fetchone()[0]
    s.conn.execute(
        "INSERT INTO iam.function_permission_sets(user_id,organization_id,grants,updated_by) VALUES(%s,%s,%s,%s) "
        "ON CONFLICT(user_id,organization_id) DO UPDATE SET grants=excluded.grants",
        (admin, s.ids["org"], Jsonb([keep, {"permission_code": "sensor:move", "allowed": True}]), admin),
    )
    assert members and switches("sensor:move") == switches("collection.transfer") != []
    assert (
        s.conn.execute("SELECT iam.permission_for_admin_action('probe.move')").fetchone()[0] == "sensor:move"
    )
    migrate(DOWN)
    assert switches("sensor:move") == []
    assert s.conn.execute(
        "SELECT grants FROM iam.function_permission_sets WHERE user_id=%s AND organization_id=%s",
        (admin, s.ids["org"]),
    ).fetchone()[0] == [keep]
    assert probe_label() == "加探头与接入新传感器"
    migrate(UP)
    assert switches("sensor:move") == switches("collection.transfer")
    assert (probe_label(), contract()) == ("加探头", before)


# ── 改地址存进设置 ───────────────────────────────────────────────────────────────


class Address:
    def __init__(self, b, addresses=(1, 2)):
        self.b = b
        self.box, self.probes = b.filled(*addresses)

    def job(self, old=1, new=9, *, ago=60, status="APPLIED", reconciled=None, revision=None):
        """一条写探头地址的记录，ago 秒前写完。"""
        request, b = str(uuid4()), self.b
        with b.owner() as c:
            c.execute("SET LOCAL session_replication_role=replica")
            c.execute(
                "INSERT INTO iot.sensor_address_changes(request_id,gateway_id,node_id,requested_by,bus_id,profile_id,"
                "old_address,new_address,isolation_confirmed,config_revision,status,created_at,expires_at,completed_at,"
                "reconciled_address,reconciled_at,reconciled_by,old_probe_id,new_probe_id) "
                "SELECT %s,%s,%s,%s,'rs485-1','LD758C_ID_0064_V1',%s,%s,true,%s,%s,t,t+interval '1 minute',t,"
                "%s,CASE WHEN %s THEN t END,CASE WHEN %s THEN %s::uuid END,CASE WHEN %s THEN gen_random_uuid() END,"
                "CASE WHEN %s THEN gen_random_uuid() END FROM (SELECT clock_timestamp()-make_interval(secs=>%s) AS t) x",
                (
                    request,
                    self.box,
                    "g143-" + self.box,
                    b.boss.user,
                    old,
                    new,
                    revision or b.config(self.box)["revision"],
                    status,
                    reconciled,
                    *[reconciled is not None] * 2,
                    b.boss.user,
                    *[reconciled is not None] * 2,
                    ago,
                ),
            )
            c.execute("SET LOCAL session_replication_role=origin")
            c.execute(
                "INSERT INTO farm.pond_operation_targets(operation_kind,operation_id,organization_id,unit_id,"
                "gateway_id,recorded_by) VALUES('ADDRESS',%s,%s,%s,%s,%s)",
                (request, b.org, b.ua, self.box, b.boss.user),
            )
        return request

    def trial(self, address=9, status="OK", ago=0):
        with self.b.owner() as c:
            c.execute("SET LOCAL session_replication_role=replica")
            c.execute(
                "INSERT INTO iot.sensor_diagnostic_reads(request_id,gateway_id,node_id,requested_by,bus_id,address,"
                "function_code,start_register,register_count,status,created_at,expires_at) SELECT gen_random_uuid(),"
                "%s,%s,%s,'rs485-1',%s,4,10,2,%s,t,t+interval '1 minute' "
                "FROM (SELECT clock_timestamp()-make_interval(secs=>%s) AS t) x",
                (self.box, "g143-" + self.box, self.b.boss.user, address, status, ago),
            )

    def send(self, request, *, probe=None, confirmed=False, person=None, unit=None):
        return (person or self.b.boss).send(
            "POST",
            f"{PREFIX}/gateways/{self.box}/address-changes/{request}/apply?unit_id={unit or self.b.ua}",
            {"physical_asset_id": probe or self.probes[0], "confirmed": confirmed},
        )

    def refused(self, code, request, status=409, **values):
        response = self.send(request, **values)
        assert response.status_code == status, response.text
        error = response.json()["error"]
        assert error["reason_code"] == code and "总线" not in error["message"]

    def touch(self):
        """写完地址以后别人又存过一版。"""
        devices = self.b.config(self.box)["devices"]
        devices[1]["interval_seconds"] += 30
        data(self.b.save(self.box, devices))


@pytest.mark.parametrize("confirmed", [False, True])
def test_new_address_is_saved_for_that_probe_only(b, confirmed):
    a = Address(b)
    before = b.config(a.box)
    request = a.job()
    read = data(
        b.boss.http.get(f"{PREFIX}/gateways/{a.box}/address-changes/{request}", params={"unit_id": b.ua})
    )
    assert read["config_revision"] == 1
    assert data(a.send(request, confirmed=confirmed)) == {"revision": 2}
    after = b.config(a.box)
    asset = b.sql(
        "SELECT origin_technical_asset_id AS a FROM farm.physical_sensor_assets WHERE physical_asset_id=%s",
        (a.probes[0],),
    )[0]["a"]
    for device in before["devices"]:
        if device["asset_id"] == asset:
            device["modbus_address"] = 9
            device["channels"][0]["binding_revision"] += 1
    assert {**after, "revision": 1} == before
    assert set(b.owners(a.box).values()) == {b.ua}
    assert data(a.send(request, confirmed=confirmed)) == {"revision": 2}  # 重复存还是那一版
    a.touch()
    assert data(a.send(request, confirmed=confirmed)) == {"revision": 2}
    assert b.config(a.box)["revision"] == 3


def test_settings_changed_meanwhile_needs_a_trial_read(b):
    a = Address(b)
    request = a.job()
    a.touch()
    a.refused("ADDRESS_CONFIRM_REQUIRED", request)
    a.refused("ADDRESS_CONFIRM_REQUIRED", request, confirmed=True)
    a.trial(ago=300)  # 改址之前的
    a.trial(address=8)
    a.trial(status="FAILED")
    a.refused("ADDRESS_CONFIRM_REQUIRED", request, confirmed=True)
    a.trial()
    a.refused("ADDRESS_CONFIRM_REQUIRED", request)
    assert data(a.send(request, confirmed=True)) == {"revision": 3}


def test_unproven_or_outdated_address_changes_are_refused(b):
    a = Address(b, (1, 2, 5))
    a.refused("ADDRESS_CHANGE_NOT_VERIFIED", a.job(status="UNCERTAIN"))
    a.refused("ADDRESS_CHANGE_NOT_VERIFIED", a.job(status="FAILED"))
    a.refused("ADDRESS_CHANGE_NOT_VERIFIED", a.job(status="UNCERTAIN", reconciled=1))
    a.refused("MODBUS_ADDRESS_CONFLICT", a.job(new=2, ago=50))
    a.refused("ADDRESS_DEVICE_CHANGED", a.job(old=3, new=9, ago=40), confirmed=True)
    first = a.job(ago=30)
    a.job(old=9, new=10, ago=20)  # 后来又动过新地址
    a.refused("ADDRESS_CHANGE_SUPERSEDED", first)
    a.refused("ADDRESS_DEVICE_CHANGED", first, probe=a.probes[1], confirmed=True)
    assert b.config(a.box)["revision"] == 1


def test_reconciled_change_counts_and_stopped_probe_still_occupies(b):
    a = Address(b)
    devices = b.config(a.box)["devices"]
    next(d for d in devices if d["modbus_address"] == 2)["enabled"] = False
    data(b.save(a.box, devices))
    a.refused("MODBUS_ADDRESS_CONFLICT", a.job(new=2, ago=90))
    assert data(a.send(a.job(status="UNCERTAIN", reconciled=9))) == {"revision": 3}


def test_address_apply_checks_probe_box_pond_and_permission(b):
    a = Address(b)
    request = a.job()
    other, [stranger] = b.filled(1)
    a.refused("RESOURCE_NOT_FOUND", request, 404, probe=stranger)
    a.refused("RESOURCE_NOT_FOUND", request, 404, unit=b.ua2)
    mover = Person(b, unit=b.ua, codes=["collection.read", "collection.transfer", "sensor:move"], shadow=True)
    assert a.send(request, person=mover).status_code == 403
    adder = Person(b, unit=b.ua, codes=["collection.read", "sensor:create"], shadow=True)
    assert data(a.send(request, person=adder)) == {"revision": 2}


def test_moved_probe_shows_its_new_address_afterwards(b):
    """换过盒的探头有安装记录，记录里是旧地址：改完以后设备列表给新的，读数照样归塘。"""
    source, [first] = b.filled(3)
    a = Address(b, (5,))
    ok(b.sync(a.box, [b.move(first, a.box)]))
    assert data(a.send(a.job(), probe=first)) == {"revision": 3}
    [shown] = [i for i in b.run(device_board.devices)["items"] if str(i["device_id"]) == first]
    assert (shown["address"], shown["config_pending"]) == (9, True)  # 原来那台还没发
    assert set(b.owners(a.box).values()) == {b.ua} and b.sides(a.box) == ([], [])


def test_new_address_shows_before_the_box_takes_the_settings(b):
    """盒子离线时一直停在旧的那一版：列表给的是平台最新保存的地址，名字里的地址也一样。"""
    source, [moved] = b.filled(3)
    a = Address(b, (1, 5))
    ok(b.sync(a.box, [b.move(moved, a.box, 2)]))
    b.answered(a.box, "APPLIED")
    reported = b.config(a.box)["revision"]
    data(a.send(a.job()))
    with b.owner() as c:  # 没起过名的，名字里带地址
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute(
            "UPDATE farm.physical_sensor_assets SET name=%s WHERE physical_asset_id=%s",
            ("asset-" + str(uuid4()), moved),
        )
    data(a.send(a.job(old=2, new=8), probe=moved))
    b.answered(a.box, "WAITING_DEVICE", reported)
    for probe, address in ((a.probes[0], 9), (moved, 8), (a.probes[1], 5)):
        shown = b.board(probe)
        assert shown["address"] == address and f"地址{address}" in shown["name"].replace(" ", ""), shown


def test_database_refuses_any_other_change_with_the_address(b, monkeypatch):
    from huahai_iot_admin import box_change_repository as module

    a = Address(b)
    request = a.job()
    real = module.BoxChangeRepository._configuration

    def build(node, buses, devices):
        devices[1]["interval_seconds"] = 600
        return real(node, buses, devices)

    monkeypatch.setattr(module.BoxChangeRepository, "_configuration", staticmethod(build))
    a.refused("BOX_CHANGE_MISMATCH", request)
    assert b.config(a.box)["revision"] == 1
