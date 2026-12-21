"""130 盒子型号名单：两份装机状态机、安装包登记与列表、上线证明记录的型号、回退。

只在显式指定的本机审计库运行；每条用例都在一个不提交的事务里做完再整体回滚。
"""
# ruff: noqa: F401,F811

import hashlib
import hmac
import secrets
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_initial_gateway_onboarding_postgres import bundle_fixture
from test_pond_maps_postgres import isolated_scene, maps_scene

from huahai_iot.gateway_onboarding_service import OnboardingProofReceiver, PrivateDelivery

NEXT = Path(__file__).resolve().parents[2] / "sql/baseline/next"
UP = NEXT / "130_gateway_hardware_models.sql"
DOWN = NEXT / "rollback/130_gateway_hardware_models_down.sql"
UP_131 = NEXT / "131_gateway_multi_bus.sql"
DOWN_131 = NEXT / "rollback/131_gateway_multi_bus_down.sql"  # 131 还在时 130 不许回退
ED1 = {"hardware": "ED1-V2", "vendor_firmware": "2.1.6", "free_bytes": 524288}
ED2 = {"hardware": "ED2-V1", "vendor_firmware": "0.1.1", "free_bytes": 1572864}
ED1_UNAME = "HaaS506-ED1 module V2.1.6 with ESP32S3"
ED2_UNAME = "HaaS506-ED2 module V0.1.1 NONE with ESP32S31"
FLOWS = {"normal": "gateway_onboarding_mutate", "initial": "gateway_initial_onboarding_mutate"}
NORMAL_BODY = "admin_rpc.gateway_onboarding_mutate_pre_pond_084(uuid,bigint,text,jsonb,text,uuid)"
INITIAL_BODY = "admin_rpc.gateway_initial_onboarding_mutate_core(uuid,bigint,text,jsonb,text,uuid)"
DATA_OWNER, DISPATCH_OWNER = "huahai_admin_data_rpc_owner", "huahai_config_dispatch_owner"
# 函数 → 130 之前的 md5(prosrc)、属主、search_path、除属主外能执行的角色（线上核对值）
FUNCTIONS = {
    NORMAL_BODY: ("03cb8fd8a679e857e49e6cb588f1c286", DATA_OWNER, "pg_catalog, iot, iam, admin_rpc", []),
    INITIAL_BODY: ("6db194233f0cc08f252e98855f7bb3a9", DATA_OWNER, "pg_catalog, iot, iam, admin_rpc", []),
    "operator_rpc.gateway_install_bundle_register(jsonb,jsonb,boolean)": (
        "3efbe80193ceb2ba05a1c8a94cc29ae3",
        DISPATCH_OWNER,
        "pg_catalog, iot",
        ["huahai_release_operator"],
    ),
    "admin_rpc.gateway_install_bundles()": (
        "6a6c3d151b8558df1bc7289c6ad9b093",
        DATA_OWNER,
        "pg_catalog, iot, iam",
        ["huahai_admin_login"],
    ),
    "admin_rpc.gateway_initial_install_bundles(uuid)": (
        "405ac6bd04fe8640d08f5b2c971b71b2",
        DATA_OWNER,
        "pg_catalog, admin_rpc, iot",
        ["huahai_admin_login"],
    ),
}


class SameTransaction:
    """把服务代码要的“新连接”接到本用例的事务上：不提交，离开时还原角色。"""

    def __init__(self, conn, role=None):
        self.conn, self.role = conn, role

    def __enter__(self):
        if self.role:
            self.conn.execute("SET LOCAL ROLE " + self.role)
        return self

    def __exit__(self, kind, *_):
        if kind is None:
            self.conn.execute("RESET ROLE")

    def __getattr__(self, name):
        return getattr(self.conn, name)

    def commit(self):
        pass


@pytest.fixture
def scene(maps_scene, tmp_path):
    ids, conn = maps_scene.ids, maps_scene.owner()
    actor, login_session = str(uuid4()), str(uuid4())
    conn.execute(
        "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status,mfa_status) "
        "VALUES(%s,%s,'型号名单合成账号','$argon2id$synthetic-only','ACTIVE','NOT_ENROLLED')",
        (actor, "hw130-" + actor),
    )
    # 测试库只有结构，没有角色和权限数据；在本事务里补上用到的几条
    conn.execute(
        "INSERT INTO iam.roles(role_code,name) VALUES('PLATFORM_SUPER_ADMIN','平台超级管理员') "
        "ON CONFLICT DO NOTHING"
    )
    for code in ["gateway:read", "gateway:create", "gateway:update"]:
        conn.execute(
            "INSERT INTO iam.permissions(permission_code,resource,action) VALUES(%s,%s,%s) "
            "ON CONFLICT DO NOTHING",
            (code, *code.split(":")),
        )
    conn.execute(
        "INSERT INTO iam.role_permissions(role_id,permission_id) SELECT role_id,permission_id "
        "FROM iam.roles,iam.permissions WHERE role_code='PLATFORM_SUPER_ADMIN' "
        "AND permission_code LIKE 'gateway:%' ON CONFLICT DO NOTHING"
    )
    conn.execute(
        "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles "
        "WHERE role_code='PLATFORM_SUPER_ADMIN'",
        (actor,),
    )
    conn.execute(
        "INSERT INTO iam.admin_sessions(session_id,session_family_id,user_id,token_hash,csrf_hash,"
        "idle_expires_at,absolute_expires_at,auth_time) "
        "VALUES(%s,%s,%s,%s,%s,now()+interval '1 hour',now()+interval '1 hour',now())",
        (login_session, str(uuid4()), actor, secrets.token_hex(32), secrets.token_hex(32)),
    )
    for action in ["gateway.read", "gateway.create", "gateway.update"]:
        conn.execute(
            "INSERT INTO iam.request_capabilities(backend_pid,transaction_id,action,actor_id,session_id) "
            "VALUES(pg_backend_pid(),txid_current(),%s,%s,%s)",
            (action, actor, login_session),
        )
    conn.execute("SELECT set_config('farm.request_unit_id',%s,true)", (ids["ua"],))
    built = []

    def bundle(hardware, vendor_firmware):
        built.append(hardware)
        target = SimpleNamespace(owner=lambda: SameTransaction(conn))
        folder = tmp_path / str(len(built))
        folder.mkdir()
        return bundle_fixture(target, folder, hardware, vendor_firmware)

    yield SimpleNamespace(conn=conn, ids=ids, actor=actor, bundle=bundle)
    conn.rollback()
    conn.close()


def as_admin(s, sql, params=()):
    with s.conn.transaction():
        s.conn.execute("SET LOCAL ROLE huahai_admin_login")
        value = s.conn.execute(sql, params).fetchone()[0]
        s.conn.execute("RESET ROLE")
    return value


def begin(s):
    gateway, session = str(uuid4()), str(uuid4())
    s.conn.execute(
        "INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,auth_status) "
        "VALUES(%s,%s,%s,%s,'PENDING')",
        (gateway, s.ids["a"], "HW130-" + gateway, "hw130-" + gateway),
    )
    s.conn.execute(
        "INSERT INTO iot.gateway_onboardings(id,gateway_id,station_id,actor_id,key_hash) "
        "VALUES(%s,%s,%s,%s,%s)",
        (session, gateway, s.ids["a"], s.actor, secrets.token_hex(32)),
    )
    s.conn.execute(
        "INSERT INTO farm.gateway_pond_targets(organization_id,station_id,unit_id,gateway_id,recorded_by,"
        "onboarding_id) VALUES(%s,%s,%s,%s,%s,%s)",
        (s.ids["org"], s.ids["a"], s.ids["ua"], gateway, s.actor, session),
    )
    return {"id": session, "gateway_id": gateway, "version": 1}


def mutate(s, state, operation, body, flow):
    return as_admin(
        s,
        f"SELECT admin_rpc.{FLOWS[flow]}(%s,%s,%s,%s,%s,%s)",
        (state["id"], state["version"], operation, Jsonb(body), secrets.token_hex(32), str(uuid4())),
    )


def probe(s, body, flow="normal"):
    return mutate(s, begin(s), "probe", {"uid": uuid4().hex, "existing_identity": False, **body}, flow)


def assert_reason(s, action, reason):
    with pytest.raises(psycopg.errors.RaiseException, match="HUAI_REASON:" + reason), s.conn.transaction():
        action()


def run_file(s, path):
    """在本用例事务里执行迁移文件（去掉它自己的 BEGIN / COMMIT）。"""
    lines = [line for line in path.read_text().splitlines() if line not in ("BEGIN;", "COMMIT;")]
    with s.conn.transaction():
        s.conn.execute("\n".join(lines))


def roll_back_to(s, number):
    """在本用例事务里把 number 之后的迁移（到 134 为止）从新到旧退掉。先清掉会挡住回退的数据。"""
    s.conn.execute("SET LOCAL session_replication_role=replica")
    for statement in (
        "DELETE FROM farm.production_units WHERE unit_type='STATION'",
        "DELETE FROM farm.collection_changes WHERE change_kind='REMOVE'",
        "DELETE FROM farm.device_replacements WHERE state='OPEN'",
        "DELETE FROM iot.sensor_model_requests",
        "DELETE FROM iot.sensor_template_platform",
        # 150 回退遇到超过 12 轮的拍照计划会拒绝（拍照计划接口用例会提交 24 轮的）
        "DELETE FROM farm.camera_schedules WHERE cardinality(capture_hours) > 12",
        "UPDATE iot.mqtt_credential_renewals SET broker_enabled_at=now() WHERE broker_enabled_at IS NULL",
    ):
        s.conn.execute(statement)
    s.conn.execute("SET LOCAL session_replication_role=origin")
    for path in sorted((NEXT / "rollback").glob("1[3-5][0-9]_*_down.sql"), reverse=True):
        if int(path.name[:3]) > max(number, 133):
            s.conn.execute(f"DROP TABLE IF EXISTS _m{path.name[:3]}_contract")  # 正式执行时随提交消失
            run_file(s, path)


def functions(s):
    rows = s.conn.execute(
        "SELECT f.name,md5(p.prosrc),p.proowner::regrole::text,array_to_string(p.proconfig,';'),p.prosecdef,"
        " ARRAY(SELECT CASE a.grantee WHEN 0 THEN 'PUBLIC' ELSE a.grantee::regrole::text END"
        "  FROM aclexplode(p.proacl) a WHERE a.grantee<>p.proowner ORDER BY 1)"
        " FROM unnest(%s::text[]) f(name) JOIN pg_proc p ON p.oid=to_regprocedure(f.name)",
        (list(FUNCTIONS),),
    ).fetchall()
    return {row[0]: row[1:] for row in rows}


def assert_unchanged_attributes(found):
    assert set(found) == set(FUNCTIONS)
    for name, (_, owner, path, grantees) in FUNCTIONS.items():
        assert found[name][1:] == (owner, "search_path=" + path, True, grantees), name


@pytest.mark.parametrize("flow", FLOWS)
def test_130_probe_rules(scene, flow):
    s = scene
    # 旧网页不带 uname：只放行 ED1 2.1.6
    for good in (ED1, {**ED1, "uname_machine": ED1_UNAME}, {**ED2, "uname_machine": ED2_UNAME}):
        assert probe(s, good, flow)["phase"] == "DETECTED"
    for bad in (
        ED2,  # ED2 必须带自报字符串
        {**ED2, "uname_machine": ED1_UNAME},  # 字符串和型号对不上
        {**ED1, "uname_machine": ED2_UNAME},
        {**ED2, "uname_machine": ED2_UNAME + " "},  # 整串相等才算
        {**ED2, "vendor_firmware": "0.1.2", "uname_machine": ED2_UNAME},
        {**ED2, "uname_machine": ED2_UNAME, "free_bytes": 1572863},
        {**ED1, "free_bytes": 524287},
        {**ED1, "uid": "short"},  # 编号格式仍由原函数检查
    ):
        assert_reason(s, lambda bad=bad: probe(s, bad, flow), "ONBOARDING_DEVICE_NOT_COMPATIBLE")


def test_130_retired_profile_is_refused_and_lists_carry_model_fields(scene):
    s = scene
    ed1, ed2 = s.bundle("ED1-V2", "2.1.6"), s.bundle("ED2-V1", "0.1.1")
    session = begin(s)["id"]

    def lists():
        for sql, params in [
            ("SELECT admin_rpc.gateway_install_bundles()", ()),
            ("SELECT admin_rpc.gateway_initial_install_bundles(%s)", (session,)),
        ]:
            yield {row["bundle_id"]: row for row in as_admin(s, sql, params)}

    for rows in lists():
        assert rows[ed1]["network_mode"] == "LTE" and rows[ed1]["min_free_bytes"] == 524288
        row = {k: v for k, v in rows[ed2].items() if k not in ("bundle_id", "version", "package_sha256")}
        assert row == {
            "hardware": "ED2-V1",
            "vendor_firmware": "0.1.1",
            "display_name": "ED2 V1",
            "network_mode": "WIFI",
            "uid_source": "WIFI_MAC",
            "bus_ids": ["rs485-1", "rs485-2"],
            "uname_machine": ED2_UNAME,
            "min_free_bytes": 1572864,
            "latest": True,
        }
    s.conn.execute("UPDATE iot.gateway_hardware_profiles SET status='RETIRED' WHERE hardware='ED2-V1'")
    for rows in lists():
        assert ed1 in rows and ed2 not in rows
    assert_reason(
        s, lambda: probe(s, {**ED2, "uname_machine": ED2_UNAME}), "ONBOARDING_DEVICE_NOT_COMPATIBLE"
    )


def test_130_ed2_cannot_take_ed1_bundle(scene):
    s = scene
    ed1 = s.bundle("ED1-V2", "2.1.6")
    for flow in FLOWS:
        state = probe(s, {**ED2, "uname_machine": ED2_UNAME}, flow)
        assert_reason(
            s,
            lambda state=state, flow=flow: mutate(s, state, "prepare", {"bundle_id": ed1}, flow),
            "APP_RELEASE_NOT_COMPATIBLE",
        )


def test_130_register_unknown_profile_is_refused(scene):
    assert_reason(scene, lambda: scene.bundle("ED3-V1", "0.1.1"), "INSTALL_BUNDLE_INVALID")
    assert_reason(scene, lambda: scene.bundle("ED2-V1", "0.1.2"), "INSTALL_BUNDLE_INVALID")


@pytest.mark.parametrize("flow", FLOWS)
def test_130_both_state_machines_admit_ed2_to_field_station(scene, flow):
    s = scene
    for name in (NORMAL_BODY, INITIAL_BODY):
        body = s.conn.execute("SELECT prosrc FROM pg_proc WHERE oid=to_regprocedure(%s)", (name,)).fetchone()[
            0
        ]
        assert body.count("iot.gateway_probe_accepted(") == 2
        assert not any(old in body for old in ("ED1-V2", "2.1.6", "524288"))
    ed2 = s.bundle("ED2-V1", "0.1.1")
    s.conn.execute("SET LOCAL session_replication_role=replica")
    s.conn.execute(
        "UPDATE iot.organizations SET data_truth='FIELD_UNVERIFIED' WHERE organization_id=%s", (s.ids["org"],)
    )
    s.conn.execute(
        "UPDATE iot.stations SET source_type='ADMIN_MANAGED',data_truth='FIELD_UNVERIFIED',"
        "field_telemetry_verified=false WHERE station_id=%s",
        (s.ids["a"],),
    )
    s.conn.execute("SET LOCAL session_replication_role=origin")
    state = probe(s, {**ED2, "uname_machine": ED2_UNAME}, flow)

    def prepare():
        return mutate(s, state, "prepare", {"bundle_id": ed2}, flow)

    # 检测之后这一版被停用：准入时再核一次
    s.conn.execute("UPDATE iot.gateway_hardware_profiles SET status='RETIRED' WHERE hardware='ED2-V1'")
    assert_reason(s, prepare, "ONBOARDING_FIELD_SOURCE_NOT_ELIGIBLE")
    s.conn.execute("UPDATE iot.gateway_hardware_profiles SET status='ACTIVE' WHERE hardware='ED2-V1'")
    assert prepare()["phase"] == "PROVISIONING"
    assert (
        s.conn.execute("SELECT source_type FROM iot.stations WHERE station_id=%s", (s.ids["a"],)).fetchone()[
            0
        ]
        == "DEVICE"
    )


def test_130_hello_overwrites_old_ed1_capability(scene, tmp_path):
    s = scene
    ed2 = s.bundle("ED2-V1", "0.1.1")
    state = mutate(s, probe(s, {**ED2, "uname_machine": ED2_UNAME}), "prepare", {"bundle_id": ed2}, "normal")
    node = "hw130-" + state["gateway_id"]
    keys = tmp_path / "keys"
    keys.mkdir(mode=0o700)
    (keys / (node + ".key")).write_text("a" * 64)
    (keys / (node + ".key")).chmod(0o600)
    # 同一台盒子以前按 ED1 记过能力行；凭据开通在别处测，这里直接摆好
    s.conn.execute(
        "INSERT INTO iot.sensor_app_gateway_capabilities(gateway_id,hardware,vendor_firmware,"
        "config_schema,launcher_version) VALUES(%s,'ED1-V2','2.1.6','HH-CONFIG-v1','0.9.0')",
        (state["gateway_id"],),
    )
    s.conn.execute("SET LOCAL session_replication_role=replica")
    s.conn.execute(
        "INSERT INTO iot.mqtt_identities(gateway_id,node_id,username,client_id,credential_version,status,"
        "sync_status,approval_id,expires_at) SELECT gateway_id,%s,%s,%s,1,'ACTIVE','SYNCED',mqtt_request_id,"
        "now()+interval '1 day' FROM iot.gateway_onboardings WHERE id=%s",
        (node, node, node, state["id"]),
    )
    s.conn.execute("SET LOCAL session_replication_role=origin")
    nonce = s.conn.execute(
        "UPDATE iot.gateway_onboardings SET phase='WAITING_DEVICE',credential_version=1,"
        "delivered_at=now() WHERE id=%s RETURNING install_nonce",
        (state["id"],),
    ).fetchone()[0]
    version, package = s.conn.execute(
        "SELECT version,package_sha256 FROM iot.sensor_app_releases JOIN iot.gateway_install_bundles "
        "USING(release_id) WHERE bundle_id=%s",
        (ed2,),
    ).fetchone()
    caps = {
        "max_devices": 16,
        "max_channels": 64,
        "app_version": version,
        "app_package_sha256": package,
        "local_health": "HEALTHY",
    }
    at = int(datetime.now(UTC).timestamp() * 1000)
    parts = [
        "HH-GATEWAY-ONBOARDING-v1",
        state["id"],
        nonce,
        node,
        "1",
        "boot-1",
        "nonce-1",
        version,
        package,
        "16",
        "64",
        str(at),
        "HEALTHY",
    ]
    signature = hmac.new(bytes.fromhex("a" * 64), "\n".join(parts).encode(), hashlib.sha256).hexdigest()
    caps["onboarding_proof"] = {
        "session_id": state["id"],
        "install_nonce": nonce,
        "observed_at_ms": at,
        "signature": signature,
    }
    receiver = OnboardingProofReceiver(
        lambda: SameTransaction(s.conn, "huahai_gateway_onboarding_worker"), control_directory=keys
    )
    assert receiver.handle_hello(
        "huahai/control/v1/devices/" + node + "/hello",
        {"node": node, "epoch": 1, "boot_id": "boot-1", "boot_nonce": "nonce-1", "capabilities": caps},
    )
    assert s.conn.execute(
        "SELECT hardware,vendor_firmware,config_schema,launcher_version "
        "FROM iot.sensor_app_gateway_capabilities "
        "WHERE gateway_id=%s",
        (state["gateway_id"],),
    ).fetchone() == ("ED2-V1", "0.1.1", "HH-CONFIG-v1", "1.0.0")


def test_130_startup_reports_missing_templates_and_never_fails(scene, tmp_path, capsys):
    s = scene
    s.bundle("ED2-V1", "0.1.1")
    version, fingerprint = s.conn.execute(
        "SELECT r.version,b.manifest->>'template_sha256' FROM iot.gateway_install_bundles b "
        "JOIN iot.sensor_app_releases r USING(release_id) WHERE b.hardware='ED2-V1'"
    ).fetchone()
    vault = tmp_path / "vault"
    vault.mkdir(mode=0o700)

    def report(connect, template):
        PrivateDelivery(
            connect, mqtt_directory=vault, control_directory=vault, config_templates=[template]
        ).report_templates()
        lines = capsys.readouterr().out.splitlines()
        # 走真登录的用例会在同一个库里留下别的安装包，只看本用例登记的
        return [line for line in lines if "version=" not in line or f"version={version} " in line]

    def worker():
        return SameTransaction(s.conn, "huahai_gateway_onboarding_worker")

    def broken():
        raise psycopg.OperationalError("synthetic")

    missing = (
        f"WARNING CONFIG_TEMPLATE_MISSING version={version} hardware=ED2-V1 template_sha256={fingerprint}"
    )
    loaded, *rest = report(worker, "# other template")
    assert loaded.startswith("CONFIG_TEMPLATE_LOADED ") and rest == [missing]
    template = (NEXT.parents[2] / "firmware/ed1_v2/config.v2.example.py").read_text()
    assert report(worker, template) == ["CONFIG_TEMPLATE_LOADED " + fingerprint]
    assert report(broken, template)[-1] == "CONFIG_TEMPLATE_CHECK_SKIPPED"


def test_130_attributes_and_grants_are_minimal(scene):
    c = scene.conn
    assert_unchanged_attributes(functions(scene))
    assert c.execute(
        "SELECT proowner::regrole::text,prosecdef,provolatile,"
        " ARRAY(SELECT grantee FROM aclexplode(proacl) WHERE grantee<>proowner)"
        " FROM pg_proc WHERE oid=to_regprocedure('iot.gateway_probe_accepted(jsonb)')"
    ).fetchone() == (DATA_OWNER, True, "s", [])
    for table in ("gateway_hardware_models", "gateway_hardware_profiles"):
        assert c.execute(
            "SELECT array_agg(a.grantee::regrole::text||':'||a.privilege_type ORDER BY 1) FROM pg_class k,"
            " aclexplode(k.relacl) a WHERE k.oid=to_regclass(%s) AND a.grantee<>k.relowner",
            ("iot." + table,),
        ).fetchone()[0] == [
            DATA_OWNER + ":SELECT",
            DISPATCH_OWNER + ":SELECT",
            "huahai_gateway_onboarding_worker:SELECT",
        ]


def test_130_rollback_restores_bodies_and_refuses_after_ed2(scene):
    s = scene
    roll_back_to(s, 133)  # 后面的改过 130 的函数体，要先退
    run_file(s, DOWN_131)
    applied = functions(s)
    run_file(s, UP)  # 已执行过：再跑一遍什么都不变
    assert functions(s) == applied

    def capability(hardware, vendor_firmware):
        s.conn.execute(
            "INSERT INTO iot.sensor_app_gateway_capabilities(gateway_id,hardware,vendor_firmware,"
            "config_schema,launcher_version) VALUES(%s,%s,%s,'HH-CONFIG-v1','1.0.0')",
            (begin(s)["gateway_id"], hardware, vendor_firmware),
        )

    capability("ED1-V1", "1.0.9")  # 130 之前就有的旧盒子，不挡回退

    class Undo(Exception):
        pass

    with pytest.raises(Undo), s.conn.transaction():
        run_file(s, DOWN)
        restored = functions(s)
        assert {name: row[0] for name, row in restored.items()} == {n: v[0] for n, v in FUNCTIONS.items()}
        assert_unchanged_attributes(restored)
        assert (
            s.conn.execute(
                "SELECT to_regclass('iot.gateway_hardware_models'),"
                "to_regclass('iot.gateway_hardware_profiles'),"
                "to_regprocedure('iot.gateway_probe_accepted(jsonb)')"
            ).fetchone()
            == (None,) * 3
        )
        assert dict(
            s.conn.execute(
                "SELECT conname,pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conrelid='iot.gateway_install_bundles'::regclass "
                "AND conname ~ 'hardware_check|firmware_check|profile'"
            ).fetchall()
        ) == {
            "gateway_install_bundles_hardware_check": "CHECK ((hardware = 'ED1-V2'::text))",
            "gateway_install_bundles_vendor_firmware_check": "CHECK ((vendor_firmware = '2.1.6'::text))",
        }
        run_file(s, UP)
        assert functions(s) == applied
        raise Undo

    def bundle():
        run_file(s, UP_131)  # ED2 的程序包比旧上限大，要有 131 才登记得进去
        s.bundle("ED2-V1", "0.1.1")
        run_file(s, DOWN_131)

    # 能力行、安装包各自单独就足以挡住回退，且什么都没改
    for add_ed2 in (lambda: capability("ED2-V1", "0.1.1"), bundle):
        with pytest.raises(Undo), s.conn.transaction():
            add_ed2()
            with pytest.raises(psycopg.errors.RaiseException, match="130 回退被拒绝：已有新型号"):
                run_file(s, DOWN)
            assert functions(s) == applied
            profiles = "SELECT count(*) FROM iot.gateway_hardware_profiles"
            assert s.conn.execute(profiles).fetchone()[0] == 2
            raise Undo


def test_130_aborts_when_a_body_is_not_the_reviewed_one(scene):
    s = scene
    roll_back_to(s, 133)  # 后面的改过 130 的函数体，要先退
    run_file(s, DOWN_131)
    run_file(s, DOWN)
    definition = s.conn.execute("SELECT pg_get_functiondef(to_regprocedure(%s))", (INITIAL_BODY,)).fetchone()[
        0
    ]
    s.conn.execute(definition.replace("IS DISTINCT FROM '2.1.6'", "IS DISTINCT FROM '2.1.7'"))
    with pytest.raises(psycopg.errors.RaiseException, match="130 被拒绝"):
        run_file(s, UP)
    assert s.conn.execute("SELECT to_regclass('iot.gateway_hardware_models')").fetchone()[0] is None
