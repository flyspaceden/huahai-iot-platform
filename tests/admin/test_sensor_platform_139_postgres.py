"""探头型号全平台共用（迁移 139）：复制、冲突、列表、权限、登记、回退。

只在显式指定的本机审计库运行；全部经真实后台 HTTP 入口和线上同一登录角色。
"""
# ruff: noqa: F401,F811

import os
import secrets
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "farm"))
from test_gateway_hardware_130_postgres import roll_back_to  # noqa: E402
from test_pond_maps_postgres import isolated_scene, maps_scene  # noqa: E402
from test_sensor_catalog import evidence, sample, template  # noqa: E402
from test_sensor_initialization_postgres import PREFIX, data, setup_sensor_initial_scene  # noqa: E402

from huahai_iot.sensor_configuration import Template  # noqa: E402
from huahai_iot_admin import hash_admin_password  # noqa: E402
from huahai_iot_admin.sensor_catalog import canonical_template, template_sha256  # noqa: E402

NEXT = Path(__file__).resolve().parents[2] / "sql/baseline/next"
UP = NEXT / "139_sensor_model_platform.sql"
DOWN = NEXT / "rollback/139_sensor_model_platform_down.sql"
META = {"display_name": "溶解氧探头", "use_kind": "WATER", "factory_address": 1, "address_profile": None}
CODES = ["sensor:create", "sensor:read", "sensor:update", "gateway:read", "gateway:update", "station:read"]


def seed(c):
    """测试库只有结构：补角色、权限和一个指标。"""
    c.execute(
        "INSERT INTO iam.roles(role_code,name) VALUES('PLATFORM_SUPER_ADMIN','平台超级管理员'),"
        "('VIEWER','查看者') ON CONFLICT DO NOTHING"
    )
    for code in [*CODES, "surface.backend.access"]:
        c.execute(
            "INSERT INTO iam.permissions(permission_code,resource,action) VALUES(%s,%s,%s) "
            "ON CONFLICT DO NOTHING",
            (code, *(code.split(":") if ":" in code else ("surface.backend", "access"))),
        )
    c.execute(
        "INSERT INTO iam.role_permissions(role_id,permission_id) SELECT r.role_id,p.permission_id "
        "FROM iam.roles r,iam.permissions p WHERE r.role_code='PLATFORM_SUPER_ADMIN' "
        "AND p.permission_code=ANY(%s) ON CONFLICT DO NOTHING",
        ([*CODES, "surface.backend.access"],),
    )
    c.execute("SET LOCAL session_replication_role=replica")
    c.execute(
        "INSERT INTO iot.metric_definitions(code,name,unit,value_type,registry_status,current_version_id) "
        "VALUES(41206,'溶解氧','mg/L','NUMBER','ACTIVE',%s) ON CONFLICT DO NOTHING",
        (str(uuid4()),),
    )
    c.execute("SET LOCAL session_replication_role=origin")


class Person:
    """一个已登录的后台账号。"""

    def __init__(self, scene, login, password):
        self.http = TestClient(scene.app, base_url=scene.origin)
        response = self.http.post(
            PREFIX + "/auth/login",
            json={"login_name": login, "password": password},
            headers={"Origin": scene.origin},
        )
        self.headers = {"Origin": scene.origin, "X-CSRF-Token": data(response)["csrf_token"]}

    def get(self, path, **params):
        return self.http.get(PREFIX + path, params=params)

    def send(self, method, path, body, key=None):
        headers = {**self.headers, "Idempotency-Key": key or uuid4().hex}
        return self.http.request(method, PREFIX + path, json=body, headers=headers)


def account(c, org=None, *, platform=False):
    """平台人员，或某公司全公司范围、后台功能全开的负责人。"""
    user, login, password = str(uuid4()), "p139-" + uuid4().hex, secrets.token_urlsafe(24)
    c.execute(
        "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status,mfa_status) "
        "VALUES(%s,%s,'型号合成账号',%s,'ACTIVE','NOT_ENROLLED')",
        (user, login, hash_admin_password(password)),
    )
    c.execute(
        "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles WHERE role_code=%s",
        (user, "PLATFORM_SUPER_ADMIN" if platform else "VIEWER"),
    )
    if org:
        c.execute(
            "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)", (user, org)
        )
        person = c.execute(
            "INSERT INTO farm.business_users(display_name,linked_admin_user_id) VALUES('型号合成账号',%s) "
            "RETURNING user_id",
            (user,),
        ).fetchone()[0]
        c.execute(
            "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
            "VALUES(%s,%s,'COMPANY_ADMIN','ALL_COMPANY')",
            (org, person),
        )
        grants(c, user, org, CODES)
    return login, password


def grants(c, user, org, allowed):
    value = Jsonb([{"permission_code": code, "allowed": code in allowed} for code in CODES])
    c.execute(
        "INSERT INTO iam.function_permission_sets(user_id,organization_id,grants,updated_by) "
        "VALUES(%s,%s,%s,%s) "
        "ON CONFLICT(user_id,organization_id) DO UPDATE SET grants=EXCLUDED.grants",
        (user, org, value, user),
    )


@pytest.fixture
def scene(maps_scene):
    """甲公司一个型号都没有；型号在乙公司名下已发布，平台还没收。"""
    # 测试库各登录角色同一个密码
    owner_dsn = conninfo_to_dict(Path(os.environ["HUAI_FARM_REHEARSAL_OWNER_DSN_FILE"]).read_text())
    admin_dsn = make_conninfo(**{**owner_dsn, "user": "huahai_admin_login"})
    with maps_scene.owner() as c:
        seed(c)
    value = setup_sensor_initial_scene(maps_scene, admin_dsn=admin_dsn)
    value.owner, value.app, value.org = maps_scene.owner, value.client.app, value.ids["org"]
    with value.owner() as c:
        value.source = str(
            c.execute(
                "INSERT INTO iot.organizations(name) VALUES(%s) RETURNING organization_id",
                ("型号来源" + uuid4().hex[:8],),
            ).fetchone()[0]
        )
        c.execute("SET LOCAL session_replication_role=replica")
        for table in ("sensor_model_requests", "sensor_template_platform"):  # 上一条用例留下的
            c.execute("DELETE FROM iot." + table)
        for table in ("sensor_template_versions", "sensor_template_drafts"):
            c.execute(
                f"UPDATE iot.{table} SET organization_id=%s WHERE template_id=%s",
                (value.source, value.template.template_id),
            )
        c.execute("SET LOCAL session_replication_role=origin")
        platform, owner = account(c, platform=True), account(c, value.org)
    value.platform, value.boss = Person(value, *platform), Person(value, *owner)
    value.officer = Person(value, value.ids["login"], value.password)
    yield value
    value.client.close()


def publish(s, **changes):
    body = {
        "organization_id": s.source,
        "template_id": s.template.template_id,
        "version": 1,
        **META,
        **changes,
    }
    return s.platform.send("POST", "/device-platform/sensor-models", body)


def options(s, person=None):
    value = data(
        (person or s.officer).get(
            "/sensor-initialization-options", unit_id=s.ids["unit"], gateway_id=s.ids["gateway"]
        )
    )
    return value["models"]


def first_task(s, person=None, key=None):
    body = {
        "unit_id": s.ids["unit"],
        "gateway_id": s.ids["gateway"],
        "point_id": s.ids["point"],
        "name": "新探头",
        "template_id": s.template.template_id,
        "template_version": 1,
    }
    return (person or s.officer).send("POST", "/sensor-initializations", body, key)


def configuration(s, template=None):
    """普通保存的整份设置：一路、一只用平台型号的探头。"""
    device = {
        "asset_id": "probe-139",
        "point_id": s.ids["point"],
        "bus_id": "rs485-1",
        "modbus_address": 1,
        "interval_seconds": 30,
        "template": canonical_template(template or s.template),
        "channels": [{"channel_id": "ch-" + uuid4().hex, "channel_key": "oxygen", "binding_revision": 1}],
    }
    return {
        "unit_id": s.ids["unit"],
        "expected_revision": 0,
        "desired": {"node_id": s.ids["node"], "buses": [{"bus_id": "rs485-1"}], "devices": [device]},
    }


def company_rows(s, columns="*"):
    with s.owner() as c:
        return c.execute(
            f"SELECT {columns} FROM iot.sensor_template_versions WHERE organization_id=%s AND template_id=%s",
            (s.org, s.template.template_id),
        ).fetchall()


def assert_copied(s):
    same = (
        "template_id,version,manufacturer,model_name,hardware_revision,protocol_type,canonical_template,"
        "template_hash,evidence_snapshot,sample_frames_snapshot,source_draft_id,published_by,published_at"
    )
    with s.owner() as c:
        platform = c.execute(
            f"SELECT {same} FROM iot.sensor_template_platform WHERE template_id=%s", (s.template.template_id,)
        ).fetchall()
    assert company_rows(s, same) == platform and len(platform) == 1


def company_template(s, changed=None, *, template_id=None):
    """甲公司自己名下直接放一版（同厂家同型号）。"""
    value = Template.model_validate(
        {
            **s.template.model_dump(mode="json"),
            **(changed or {}),
            "template_id": template_id or s.template.template_id,
        }
    )
    with s.owner() as c:
        c.execute(
            "INSERT INTO iot.sensor_template_versions(organization_id,template_id,version,manufacturer,"
            "model_name,protocol_type,canonical_template,template_hash,evidence_snapshot,"
            "sample_frames_snapshot,source_draft_id,published_by) SELECT %s,%s,1,manufacturer,model_name,"
            "protocol_type,%s,%s,'[]','[]',source_draft_id,published_by FROM iot.sensor_template_versions "
            "WHERE organization_id=%s AND template_id=%s",
            (
                s.org,
                value.template_id,
                Jsonb(canonical_template(value)),
                template_sha256(value),
                s.source,
                s.template.template_id,
            ),
        )
    return value


def reason(response, status):
    assert response.status_code == status, response.text
    return response.json()["error"]["reason_code"]


def unknown_maker(s, org):
    """这版发布时没填厂家。"""
    with s.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute(
            "UPDATE iot.sensor_template_versions SET manufacturer='待人工确认' "
            "WHERE organization_id=%s AND template_id=%s",
            (org, s.template.template_id),
        )
        c.execute("SET LOCAL session_replication_role=origin")
    with s.owner() as c:
        return c.execute(
            "SELECT count(*) FROM iot.sensor_template_versions WHERE manufacturer='待人工确认' "
            "AND organization_id=%s AND template_id=%s",
            (org, s.template.template_id),
        ).fetchone()[0]


def test_unknown_manufacturer_is_filled_in_when_listing(scene):
    s = scene
    assert unknown_maker(s, s.source) == 1
    for given in ({}, {"manufacturer": " "}, {"manufacturer": "待人工确认"}):
        response = publish(s, **given)
        assert reason(response, 422) == "MANUFACTURER_REQUIRED"
        assert response.json()["error"]["message"] == "请填厂家，没有标注就写未标注厂家"
    assert data(s.platform.get("/device-platform/sensor-models"))["items"] == []

    item = data(publish(s, manufacturer=" 填好的厂家 "), 201)
    assert (item["manufacturer"], item["version"]) == ("填好的厂家", 1)
    assert [m["manufacturer"] for m in options(s)] == ["填好的厂家"]
    # 公司第一次用：复制过去的厂家是填好的，编号、版本、内容和名单一样
    data(first_task(s), 201)
    assert_copied(s)
    assert company_rows(s, "manufacturer") == [("填好的厂家",)]
    with s.owner() as c:  # 来源公司已发布的那版不动
        assert c.execute(
            "SELECT manufacturer FROM iot.sensor_template_versions WHERE organization_id=%s AND template_id=%s",
            (s.source, s.template.template_id),
        ).fetchall() == [("待人工确认",)]


def test_known_manufacturer_is_not_replaced(scene):
    item = data(publish(scene, manufacturer="别的厂家"), 201)
    assert item["manufacturer"] != "别的厂家"


def test_company_with_the_unknown_version_sees_the_filled_manufacturer(scene):
    """本公司自己就有这一版，厂家没填：名单填好后，加探头和型号列表都用填好的，只列一条。"""
    s = scene
    company_template(s)
    for org in (s.source, s.org):
        assert unknown_maker(s, org) == 1
    data(publish(s, manufacturer="填好的厂家"), 201)
    path = f"/device-platform/sensor-models/{s.template.template_id}/1"

    def makers():
        listed = data(s.boss.get("/sensor-model-templates", organization_id=s.org, summary="true"))["published"]
        return [m["manufacturer"] for m in options(s)], [m["manufacturer"] for m in listed]

    assert makers() == (["填好的厂家"], ["填好的厂家"])
    # 出了新版、旧版收起来：公司自己那条还在，厂家也用填好的
    with s.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute(
            "UPDATE iot.sensor_template_versions SET source_draft_id=gen_random_uuid() WHERE organization_id=%s",
            (s.org,),
        )
    data(s.platform.send("PATCH", path, {"status": "HIDDEN", "version_lock": 1}))
    assert makers() == (["填好的厂家"], ["填好的厂家"])


def test_device_officer_adds_probe_by_first_setup_task(scene):
    s = scene
    assert options(s) == []
    data(publish(s), 201)
    [model] = options(s)
    assert {key: model[key] for key in [*META, "platform"]} == {**META, "platform": True}
    task = data(first_task(s), 201)["initialization_id"]
    assert_copied(s)
    body = {
        "unit_id": s.ids["unit"],
        "expected_task_version": 1,
        "expected_revision": 0,
        "bus_id": "rs485-1",
        "modbus_address": 1,
        "interval_seconds": 30,
        "enabled_channel_keys": ["oxygen"],
    }
    saved = data(s.officer.send("POST", f"/sensor-initializations/{task}/save", body))
    assert saved["job"]["phase"] == "CONFIGURED"
    [item] = data(s.platform.get("/device-platform/sensor-models"))["items"]
    assert (item["in_use"], item["source_organization"]["id"]) == (1, s.source)


def test_device_officer_adds_probe_by_normal_save(scene):
    s = scene
    with s.owner() as c:
        grants(c, s.ids["actor"], s.org, ["sensor:create", "sensor:read", "gateway:read", "gateway:update"])
    path, body = f"/gateways/{s.ids['gateway']}/configuration", configuration(s)
    assert reason(s.officer.send("POST", path, body), 422) == "PUBLISHED_TEMPLATE_UNTRUSTED"
    data(publish(s), 201)
    [row] = data(s.officer.get("/sensor-model-templates", organization_id=s.org, summary=True))["published"]
    assert row["organization_id"] == s.org and row["template"] == canonical_template(s.template)
    assert {key: row[key] for key in [*META, "platform"]} == {**META, "platform": True}
    assert data(s.officer.send("POST", path, body))["revision"] == 1
    assert_copied(s)


def test_two_people_first_use_leaves_one_row(scene):
    s = scene
    data(publish(s), 201)
    people = [(s.officer, "a" * 32), (s.boss, "b" * 32)]
    with ThreadPoolExecutor(2) as pool:
        first = list(pool.map(lambda item: first_task(s, item[0], key=item[1]), people))
    for response, (person, key) in zip(first, people, strict=True):
        if response.status_code != 201:  # 可串行化事务撞上时用原编号重试
            assert reason(response, 409) == "SERIALIZATION_CONFLICT"
            data(first_task(s, person, key=key), 201)
    assert_copied(s)


def test_copied_model_hides_source_evidence_from_company(scene):
    s = scene
    secret = "来源盒子-" + uuid4().hex
    with s.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute(
            "UPDATE iot.sensor_template_versions SET evidence_snapshot=%s,sample_frames_snapshot=%s "
            "WHERE organization_id=%s AND template_id=%s",
            (Jsonb([{"locator": secret}]), Jsonb([{"raw_hex": secret}]), s.source, s.template.template_id),
        )
        c.execute("SET LOCAL session_replication_role=origin")
        grants(c, s.ids["actor"], s.org, ["sensor:create", "sensor:read"])
        login = account(c, s.source)
    source_owner = Person(s, *login)
    data(publish(s), 201)
    data(first_task(s), 201)
    assert_copied(s)
    one, private = (
        f"/sensor-model-templates/{s.template.template_id}/versions/1",
        {"evidence", "sample_frames", "source_draft_id", "published_by"},
    )

    def rows(person, org):
        listed = data(person.get("/sensor-model-templates", organization_id=org))["published"]
        return [
            data(person.get(one, organization_id=org)),
            *(row for row in listed if row["template_id"] == s.template.template_id),
        ]

    for person in (s.officer, s.boss):
        found = rows(person, s.org)
        assert len(found) == 2 and all(not private & set(row) for row in found)
        assert secret not in str(found) and found[0]["template"] == canonical_template(s.template)
    for person, org in ((s.platform, s.org), (source_owner, s.source)):
        found = rows(person, org)
        assert len(found) == 2 and all(row["evidence"] == [{"locator": secret}] for row in found)


def test_hidden_model_is_not_offered_but_probes_in_use_keep_working(scene):
    s = scene
    with s.owner() as c:
        grants(c, s.ids["actor"], s.org, ["sensor:create", "sensor:read", "gateway:read", "gateway:update"])
    data(publish(s), 201)
    save, body = f"/gateways/{s.ids['gateway']}/configuration", configuration(s)
    data(s.officer.send("POST", save, body))
    listing = "/device-platform/sensor-models"
    assert data(s.platform.get(listing))["items"][0]["in_use"] == 1
    path = f"{listing}/{s.template.template_id}/1"
    data(s.platform.send("PATCH", path, {"status": "HIDDEN", "version_lock": 1}))
    assert options(s) == []
    summary = data(s.officer.get("/sensor-model-templates", organization_id=s.org, summary=True))
    assert summary["published"] == []
    assert first_task(s).status_code in {404, 409}
    body["expected_revision"], device = 1, body["desired"]["devices"][0]
    device["interval_seconds"] = 60
    assert data(s.officer.send("POST", save, body))["revision"] == 2
    # 通道全关也算停用
    body["expected_revision"], device["channels"][0]["enabled"] = 2, False
    assert data(s.officer.send("POST", save, body))["revision"] == 3
    assert data(s.platform.get(listing))["items"][0]["in_use"] == 0


def test_model_the_company_published_itself_stays_when_the_platform_hides_the_same(scene):
    """平台收起来以后：复制来的不列，公司自己早发布的同内容型号照列。"""
    s = scene
    company_template(s)
    with s.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute(
            "UPDATE iot.sensor_template_versions SET source_draft_id=gen_random_uuid() WHERE organization_id=%s",
            (s.org,),
        )
    data(publish(s), 201)
    path = f"/device-platform/sensor-models/{s.template.template_id}/1"
    data(s.platform.send("PATCH", path, {"status": "HIDDEN", "version_lock": 1}))
    assert [(m["platform"], m["template_id"]) for m in options(s)] == [(False, s.template.template_id)]


def test_same_version_with_other_content_is_refused_and_company_copy_is_listed(scene):
    s = scene
    own = company_template(s, {"source_ref": "本公司自己的资料"})
    data(publish(s), 201)
    [model] = options(s)
    assert (model["platform"], model["display_name"], model["use_kind"]) == (False, "合成溶氧", None)
    with s.owner() as c:
        grants(c, s.ids["actor"], s.org, ["sensor:create", "sensor:read", "gateway:read", "gateway:update"])
    path = f"/gateways/{s.ids['gateway']}/configuration"
    assert reason(s.officer.send("POST", path, configuration(s)), 409) == "TEMPLATE_PLATFORM_CONFLICT"
    assert company_rows(s, "template_hash") == [(template_sha256(own),)]
    data(first_task(s), 201)  # 列出来的是自己的那份，选了就能用


def test_same_maker_and_model_lists_only_platform(scene):
    s = scene
    company_template(s, template_id="own-" + uuid4().hex)
    assert [m["platform"] for m in options(s)] == [False]
    data(publish(s), 201)
    assert [(m["platform"], m["template_id"]) for m in options(s)] == [(True, s.template.template_id)]


def test_only_platform_people_publish(scene):
    s = scene
    number = "p139-" + uuid4().hex
    candidate = template().model_copy(update={"template_id": number}).model_dump(mode="json")
    draft = {
        "template_id": number,
        "manufacturer": "合成厂家",
        "model_name": number,
        "protocol": "MODBUS_RTU",
        "source_ref": candidate["source_ref"],
        "candidate": candidate,
        "evidence": [evidence().model_dump(mode="json")],
        "sample_frames": [sample().model_dump(mode="json")],
        "unresolved_issues": [],
    }
    with s.owner() as c:
        grants(c, s.ids["actor"], s.org, CODES)
    for person in (s.officer, s.boss):
        refused = person.send("POST", "/sensor-model-templates/drafts", {**draft, "organization_id": s.org})
        assert reason(refused, 403) == "ROLE_FORBIDDEN"
        assert reason(person.send("POST", "/device-platform/sensor-models", {}), 403) == "ROLE_FORBIDDEN"
        assert reason(person.get("/device-platform/sensor-models"), 403) == "ROLE_FORBIDDEN"
        assert reason(person.get("/device-platform/sensor-model-requests"), 403) == "ROLE_FORBIDDEN"

    made = data(
        s.platform.send("POST", "/sensor-model-templates/drafts", {**draft, "organization_id": s.source}), 201
    )
    publication = {"expected_revision": made["revision"], "confirmed": True}
    data(s.platform.send("POST", f"/sensor-model-templates/drafts/{made['draft_id']}/publish", publication))
    item = data(publish(s, template_id=number, use_kind="SOIL", address_profile="SOIL5_ID_07D0_V1"), 201)
    assert (item["status"], item["version_lock"], item["in_use"]) == ("LISTED", 1, 0)
    path = f"/device-platform/sensor-models/{number}/1"
    assert s.platform.send("PATCH", path, {"address_profile": "别的", "version_lock": 1}).status_code == 422
    edited = data(
        s.platform.send("PATCH", path, {"status": "HIDDEN", "factory_address": None, "version_lock": 1})
    )
    assert (edited["status"], edited["factory_address"], edited["version_lock"]) == ("HIDDEN", None, 2)
    assert (
        reason(s.platform.send("PATCH", path, {"status": "LISTED", "version_lock": 1}), 409)
        == "VERSION_CONFLICT"
    )
    assert number not in {m["template_id"] for m in options(s)}


def test_publish_check_is_also_in_database(scene):
    """绕过后台接口直接调数据库函数也不行。"""
    s = scene
    with s.owner() as c:
        c.execute(
            "INSERT INTO iam.request_capabilities(backend_pid,transaction_id,action,actor_id,session_id) "
            "SELECT pg_backend_pid(),txid_current(),'sensor.update',user_id,session_id "
            "FROM iam.admin_sessions WHERE user_id=%s LIMIT 1",
            (s.ids["actor"],),
        )
        c.execute("SET LOCAL ROLE huahai_admin_login")
        for sql in (
            "SELECT admin_rpc.sensor_template_draft_create('{}',null,null,null)",
            "SELECT admin_rpc.sensor_template_draft_publish(null,null,null,null,null,null,null,null)",
            "SELECT admin_rpc.sensor_document_upload('{}',null,null,null,null)",
        ):
            with pytest.raises(psycopg.Error, match="HUAI_REASON:ROLE_FORBIDDEN"), c.transaction():
                c.execute(sql)
        for sql in (
            "SELECT 1 FROM iot.sensor_template_platform",
            "SELECT 1 FROM iot.sensor_model_requests",
            "SELECT admin_rpc.sensor_template_adopt(null,null)",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege), c.transaction():
                c.execute(sql)
        c.rollback()


def test_company_sees_only_its_requests_and_no_source_or_usage(scene):
    s = scene
    data(publish(s), 201)
    body = {
        "organization_id": s.org,
        "manufacturer": "合成厂家",
        "model_name": "新款溶氧",
        "note": "塘里要用",
    }
    mine = data(s.officer.send("POST", "/sensor-model-requests", body), 201)
    again = data(s.boss.send("POST", "/sensor-model-requests", {**body, "model_name": " 新款溶氧 "}), 201)
    assert (mine["status"], again["request_id"]) == ("OPEN", mine["request_id"])
    with s.owner() as c:
        grants(c, s.ids["actor"], s.org, ["sensor:create", "sensor:read"])
        other = account(c, s.source)
    other = Person(s, *other)
    theirs = data(other.send("POST", "/sensor-model-requests", {**body, "organization_id": s.source}), 201)
    for person, org, expected in ((s.officer, s.org, mine), (other, s.source, theirs)):
        rows = data(person.get("/sensor-model-requests", organization_id=org))["items"]
        assert [row["request_id"] for row in rows] == [expected["request_id"]]
        # 只管几口塘的人也能看这份清单：不给是谁提的，重复提给回的那条也一样
        assert all("requested_by_name" not in row for row in (*rows, mine, again, theirs))
    assert other.get("/sensor-model-requests", organization_id=s.org).status_code in {403, 404}
    seen = (
        options(s)
        + data(s.officer.get("/sensor-model-templates", organization_id=s.org, summary=True))["published"]
    )
    assert all(not {"source_organization", "source_organization_id", "in_use"} & set(row) for row in seen)
    assert s.source not in str(seen)

    waiting = data(s.platform.get("/device-platform/sensor-model-requests", status="OPEN"))["items"]
    assert {mine["request_id"], theirs["request_id"]} <= {row["request_id"] for row in waiting}
    assert all(row["requested_by_name"] for row in waiting if row["request_id"] == mine["request_id"])
    path = "/device-platform/sensor-model-requests/" + mine["request_id"]
    done = {"status": "DONE", "template_id": s.template.template_id, "template_version": 1}
    assert data(s.platform.send("PATCH", path, done))["status"] == "DONE"
    assert reason(s.platform.send("PATCH", path, {"status": "REJECTED"}), 409) == "STATE_TRANSITION_INVALID"


def test_farm_reads_platform_models(scene):
    s = scene
    data(publish(s, use_kind="WEATHER", address_profile="HK_TH_ID_000A_V1"), 201)
    with s.s.runtime() as c:
        rows = c.execute(
            "SELECT * FROM farm.sensor_platform_models() WHERE template_id=%s", (s.template.template_id,)
        ).fetchall()
    # 带上内容：公司可能有同编号同版本、内容不同的型号，农事侧要比得出来
    assert rows == [(
        s.template.template_id, 1, "溶解氧探头", "WEATHER", "HK_TH_ID_000A_V1", canonical_template(s.template))]


def run_file(c, path):
    c.execute("\n".join(line for line in path.read_text().splitlines() if line not in ("BEGIN;", "COMMIT;")))


def test_up_down_up(scene):
    bodies = (
        "SELECT p.oid::regprocedure::text,md5(p.prosrc),p.proowner,p.proacl::text FROM pg_proc p "
        "WHERE p.pronamespace IN ('admin_rpc'::regnamespace,'farm'::regnamespace) AND "
        "p.proname ~ '^sensor_' ORDER BY 1"
    )
    with scene.owner() as c:
        roll_back_to(SimpleNamespace(conn=c), 139)
        after = c.execute(bodies).fetchall()
        run_file(c, UP)
        assert c.execute(bodies).fetchall() == after
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute("DELETE FROM iot.sensor_model_requests")
        c.execute("DELETE FROM iot.sensor_template_platform")
        c.execute("SET LOCAL session_replication_role=origin")
        run_file(c, DOWN)
        before = c.execute(bodies).fetchall()
        run_file(c, DOWN)
        assert c.execute(bodies).fetchall() == before and before != after
        assert c.execute("SELECT to_regclass('iot.sensor_template_platform')").fetchone()[0] is None
        run_file(c, UP)
        assert c.execute(bodies).fetchall() == after
        c.rollback()
