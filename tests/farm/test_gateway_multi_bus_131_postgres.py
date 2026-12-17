"""131 一台盒子多路 485：总线清单按型号、旧名字沿用、保存时核对、首次接入、程序包上限、回退。

只在显式指定的本机审计库运行；每条用例都在一个不提交的事务里做完再整体回滚。
"""
# ruff: noqa: F401,F811

import base64
import hashlib
import json
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_gateway_hardware_130_postgres import DOWN as DOWN_130
from test_gateway_hardware_130_postgres import NEXT, as_admin, assert_reason, begin, run_file
from test_gateway_hardware_130_postgres import functions as hardware_functions
from test_gateway_hardware_130_postgres import scene as hardware_scene
from test_pond_maps_postgres import isolated_scene, maps_scene

from huahai_iot.sensor_configuration import (
    CapabilityProfile,
    ConfigurationError,
    GatewayConfiguration,
    Template,
    compile_configuration,
    encoded,
)
from huahai_iot_admin.sensor_catalog import canonical_template, template_sha256
from huahai_iot_admin.sensor_config_repository import SensorConfigurationRepository
from huahai_iot_admin.sensor_initial_models import SensorInitializationConfiguration
from huahai_iot_admin.sensor_initial_repository import SensorInitializationRepository

UP = NEXT / "131_gateway_multi_bus.sql"
DOWN = NEXT / "rollback/131_gateway_multi_bus_down.sql"
UP_139 = NEXT / "139_sensor_model_platform.sql"  # 139 也改了首次接入的选项函数，核对 131 原文前先退掉
DOWN_139 = NEXT / "rollback/139_sensor_model_platform_down.sql"
ONE, TWO = ["rs485-1"], ["rs485-1", "rs485-2"]
DATA_OWNER = "huahai_admin_data_rpc_owner"
ADMIN = ["huahai_admin_login"]
# 函数 → 131 之前的 md5(prosrc)、属主、search_path、除属主外能执行的角色
FUNCTIONS = {
    "admin_rpc.sensor_configuration_get_pre_collection_066(uuid)": (
        "45a95b0d53734a11c25ec28da68d4bd2", DATA_OWNER, "pg_catalog, iot, iam", []),
    "admin_rpc.sensor_configuration_get_pond_core_097(uuid)": (
        "151cb6093230ba1449b2272f781226ee", DATA_OWNER, "pg_catalog, iot, iam", []),
    "admin_rpc.sensor_initial_get_core(uuid)": (
        "63868a6959652f71bb5c4f261a0ad30c", DATA_OWNER, "pg_catalog, iot, iam", []),
    "admin_rpc.sensor_initial_bundle(uuid,uuid,uuid)": (
        "9cd38e59d1a8f00ee5f7562eb0f79283", DATA_OWNER, "pg_catalog, farm, iot, admin_rpc, iam", ADMIN),
    "admin_rpc.sensor_initial_validate(uuid,uuid,bigint,bigint,jsonb)": (
        "9b7e0d0beb9170f5a522c4ff3a9c0d47", DATA_OWNER, "pg_catalog, admin_rpc, farm, iot", ADMIN),
    "operator_rpc.sensor_app_release_register(text,text,text,text)": (
        "fb45d7f217a101149d2ed3bce47ad3a1", "huahai_config_dispatch_owner",
        "pg_catalog, operator_rpc, iot", ["huahai_release_operator"]),
}  # fmt: skip


class AdminSession:
    """后台仓储要的受保护调用：在本用例的事务里用后台登录角色执行真实函数。"""

    def __init__(self, s):
        self.s = s

    def _protected_rpc(self, _action, statement, values, **_scope):
        return as_admin(self.s, statement, values)


@pytest.fixture
def scene(hardware_scene):
    s = hardware_scene
    s.conn.execute(
        "INSERT INTO iam.permissions(permission_code,resource,action) "
        "VALUES('sensor:create','sensor','create') ON CONFLICT DO NOTHING"
    )
    s.conn.execute(
        "INSERT INTO iam.role_permissions(role_id,permission_id) SELECT role_id,permission_id "
        "FROM iam.roles,iam.permissions WHERE role_code='PLATFORM_SUPER_ADMIN' "
        "AND permission_code='sensor:create' ON CONFLICT DO NOTHING"
    )
    s.conn.execute(
        "INSERT INTO iam.request_capabilities(backend_pid,transaction_id,action,actor_id,session_id) "
        "SELECT backend_pid,transaction_id,'sensor.create',actor_id,session_id FROM iam.request_capabilities "
        "WHERE transaction_id=txid_current() AND action='gateway.update'"
    )
    s.boxes = SensorConfigurationRepository(AdminSession(s), CapabilityProfile(max_buses=1))
    s.initial = SensorInitializationRepository(AdminSession(s))
    return s


def box(s, hardware=None):
    """一台归在合成塘里的新盒子；hardware 为空就是没有能力行的旧盒子。"""
    gateway = begin(s)["gateway_id"]
    if hardware:
        s.conn.execute(
            "INSERT INTO iot.sensor_app_gateway_capabilities(gateway_id,hardware,vendor_firmware,"
            "config_schema,launcher_version) VALUES(%s,%s,'1.0.0','HH-CONFIG-v1','1.0.0')",
            (gateway, hardware),
        )
    return gateway


def bus_ids(s, gateway):
    return s.conn.execute("SELECT iot.gateway_bus_ids(%s)", (gateway,)).fetchone()[0]


def target(gateway, names):
    buses = [name if isinstance(name, dict) else {"bus_id": name} for name in names]
    return GatewayConfiguration.model_validate({"node_id": "hw130-" + gateway, "buses": buses, "devices": []})


def raw_save(s, gateway, names, expected=0, *, body=None):
    """直接调数据库保存函数，绕过后端的核对。"""
    raw = compile_configuration(target(gateway, names), expected + 1, CapabilityProfile()).payload
    raw = raw if body is None else body(json.loads(raw))
    return as_admin(
        s,
        "SELECT admin_rpc.sensor_configuration_save_for_pond(%s,%s,%s,%s,%s,%s,%s,%s)",
        (
            gateway,
            s.ids["ua"],
            expected,
            raw.decode(),
            hashlib.sha256(raw).hexdigest(),
            uuid4().hex * 2,
            uuid4().hex * 2,
            str(uuid4()),
        ),
    )


def stored(s, gateway):
    raw = s.conn.execute(
        "SELECT canonical_payload FROM iot.sensor_configuration_versions WHERE gateway_id=%s "
        "ORDER BY revision DESC LIMIT 1",
        (gateway,),
    ).fetchone()[0]
    return json.loads(raw)


def mark_applied(s, gateway):
    s.conn.execute(
        "UPDATE iot.sensor_configuration_state SET reported_revision=desired_revision,sync_status='APPLIED' "
        "WHERE gateway_id=%s",
        (gateway,),
    )


def old_version(s, gateway, names):
    """131 之前就存下的配置：跳过触发器摆好。"""
    raw = compile_configuration(target(gateway, names), 1, CapabilityProfile())
    s.conn.execute("SET LOCAL session_replication_role=replica")
    s.conn.execute(
        "INSERT INTO iot.sensor_configuration_versions(gateway_id,revision,node_id,station_id,"
        "canonical_payload,payload_hash,created_by) VALUES(%s,1,%s,%s,%s,%s,%s)",
        (gateway, "hw130-" + gateway, s.ids["a"], raw.payload.decode(), raw.sha256, s.actor),
    )
    s.conn.execute(
        "INSERT INTO iot.sensor_configuration_state(gateway_id,desired_revision,reported_revision,"
        "reported_hash,sync_status) VALUES(%s,1,1,%s,'APPLIED')",
        (gateway, raw.sha256),
    )
    s.conn.execute("SET LOCAL session_replication_role=origin")


def test_131_bus_list_by_model(scene):
    s = scene
    for hardware, names in [(None, ONE), ("ED1-V1", ONE), ("ED1-V2", ONE), ("ED2-V1", TWO)]:
        gateway = box(s, hardware)
        assert bus_ids(s, gateway) == names
        snapshot = s.boxes.get(gateway, s.ids["ua"])
        assert snapshot["bus_ids"] == names and snapshot["payload"] is None
        assert [b["bus_id"] for b in s.initial.options(s.ids["ua"], gateway)["buses"]] == names


def test_131_trigger_rejects_wrong_bus_list(scene):
    s = scene
    ed1, ed2, plain = box(s, "ED1-V2"), box(s, "ED2-V1"), box(s)

    def twice(body):
        body["buses"].append(body["buses"][0])
        return encoded(body)

    for gateway, names, body in [
        (ed2, ONE, None),
        (ed2, ["rs485-1", "rs485-3"], None),
        (ed2, ["rs485-1"], twice),  # 条数对、名字重复
        (ed1, TWO, None),
        (ed1, ["rs485-2"], None),
        (plain, TWO, None),
    ]:
        assert_reason(
            s,
            lambda gateway=gateway, names=names, body=body: raw_save(s, gateway, names, body=body),
            "CONFIG_BUS_LIST_INVALID",
        )
    for gateway, names in [(ed1, ONE), (ed2, TWO), (plain, ONE)]:
        assert raw_save(s, gateway, names)["revision"] == 1
    # 后端先核对，同一个原因码
    with pytest.raises(ConfigurationError, match="CONFIG_BUS_LIST_INVALID"):
        s.boxes.save(ed2, target(ed2, ONE), 1, "once", unit_id=s.ids["ua"])


def test_131_old_name_is_kept(scene):
    s = scene
    for hardware in (None, "ED1-V1", "ED1-V2"):
        gateway = box(s, hardware)
        old_version(s, gateway, ["rs485"])
        assert bus_ids(s, gateway) == ["rs485"]
        assert_reason(s, lambda g=gateway: raw_save(s, g, ONE, 1), "CONFIG_BUS_LIST_INVALID")
        desired = target(gateway, [{"bus_id": "rs485", "baudrate": 4800}])
        assert s.boxes.save(gateway, desired, 1, "once-" + gateway, unit_id=s.ids["ua"])["revision"] == 2
    # 换成两路的盒子：路数不同了，以型号为准，不自动改名
    s.conn.execute(
        "UPDATE iot.sensor_app_gateway_capabilities SET hardware='ED2-V1' WHERE gateway_id=%s", (gateway,)
    )
    assert bus_ids(s, gateway) == TWO
    blocked = s.initial.options(s.ids["ua"], gateway)
    assert (blocked["can_create"], blocked["readiness"]["reason_code"]) == (False, "CONFIG_BUS_LIST_INVALID")
    assert s.boxes.save(gateway, target(gateway, TWO), 2, "twice", unit_id=s.ids["ua"])["revision"] == 3


def test_bus_settings_saved_before_first_probe(scene):
    s = scene
    ed2 = box(s, "ED2-V1")
    desired = target(ed2, [{"bus_id": "rs485-1", "baudrate": 4800}, {"bus_id": "rs485-2", "baudrate": 9600}])
    s.boxes.save(ed2, desired, 0, "once", unit_id=s.ids["ua"])
    mark_applied(s, ed2)
    options = s.initial.options(s.ids["ua"], ed2)
    assert [(b["bus_id"], b["baudrate"]) for b in options["buses"]] == [("rs485-1", 4800), ("rs485-2", 9600)]
    assert options["can_create"] is True


def publish_template(s, template):
    """把合成型号登记成公司已发布的一版：迁移 139 起，存设置时型号必须发布过。"""
    org = s.ids["org"]
    draft = s.conn.execute(
        "INSERT INTO iot.sensor_template_drafts(organization_id,template_id,manufacturer,model_name,"
        "protocol_type,source_ref,created_by) "
        "VALUES(%s,%s,'本地合成','合成溶氧','MODBUS_RTU','仅本地合成协议',%s) RETURNING draft_id",
        (org, template.template_id, s.actor),
    ).fetchone()[0]
    s.conn.execute(
        "INSERT INTO "
        "iot.sensor_template_versions(organization_id,template_id,version,manufacturer,model_name,"
        "protocol_type,canonical_template,template_hash,evidence_snapshot,sample_frames_snapshot,"
        "source_draft_id,published_by) "
        "VALUES(%s,%s,1,'本地合成','合成溶氧','MODBUS_RTU',%s,%s,'[]','[]',%s,%s)",
        (
            org,
            template.template_id,
            Jsonb(canonical_template(template)),
            template_sha256(template),
            draft,
            s.actor,
        ),
    )


def probe_task(s, gateway):
    """登记一个合成型号和测点，走真实函数建首次接入任务。"""
    template = Template.model_validate(
        {
            "template_id": "multi-bus-" + uuid4().hex,
            "version": 1,
            "source_ref": "仅本地合成协议",
            "blocks": [{"block_id": "water", "function": 3, "start": 0, "count": 1}],
            "outputs": [
                {
                    "channel_key": "oxygen",
                    "metric_code": 41206,
                    "unit": "mg/L",
                    "block_id": "water",
                    "register_offset": 0,
                    "data_type": "u16",
                    "byte_order": "AB",
                    "scale": 0.1,
                }
            ],
        }
    )
    point, org = str(uuid4()), s.ids["org"]
    s.conn.execute("SET LOCAL session_replication_role=replica")  # 测试库没有指标数据，补一条
    s.conn.execute(
        "INSERT INTO iot.metric_definitions(code,name,unit,value_type,registry_status,current_version_id) "
        "VALUES(41206,'溶解氧','mg/L','NUMBER','ACTIVE',%s) ON CONFLICT DO NOTHING",
        (str(uuid4()),),
    )
    s.conn.execute("SET LOCAL session_replication_role=origin")
    s.conn.execute(
        "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) VALUES(%s,%s,'合成测点',%s)",
        (point, s.ids["a"], s.actor),
    )
    s.conn.execute(
        "INSERT INTO farm.pond_measurement_points(point_id,organization_id,unit_id) VALUES(%s,%s,%s)",
        (point, org, s.ids["ua"]),
    )
    publish_template(s, template)
    body = {
        "unit_id": s.ids["ua"],
        "gateway_id": gateway,
        "point_id": point,
        "name": "第二路探头",
        "template_id": template.template_id,
        "template_version": 1,
    }
    return s.initial.create(
        SimpleNamespace(model_dump=lambda mode: body), "create-once", str(uuid4())
    )["initialization_id"]  # fmt: skip


def test_131_first_probe_on_second_port(scene):
    s = scene
    ed2 = box(s, "ED2-V1")
    task = probe_task(s, ed2)
    settings = SensorInitializationConfiguration(
        unit_id=s.ids["ua"],
        expected_task_version=1,
        expected_revision=0,
        bus_id="rs485-2",
        modbus_address=1,
        interval_seconds=30,
        enabled_channel_keys=["oxygen"],
    )
    s.initial.preview(task, settings)
    assert s.initial.save(task, settings, "save-once", str(uuid4()))["job"]["phase"] == "CONFIGURED"
    saved = stored(s, ed2)
    defaults = {"baudrate": 9600, "data_bits": 8, "parity": "N", "stop_bits": 1}
    assert saved["buses"] == [{"bus_id": name, **defaults} for name in TWO]
    assert [d["bus_id"] for d in saved["devices"]] == ["rs485-2"]


def test_131_release_limit_by_model(scene):
    s = scene

    def register(hardware, total):
        files, left = [], total
        while left:
            size = min(left, 65536)
            body = b"#" * size
            files.append((f"m{len(files)}.py", body))
            left -= size
        entries = [
            {"path": path, "size": len(body), "sha256": hashlib.sha256(body).hexdigest()}
            for path, body in files
        ]
        manifest = encoded(
            {
                "schema": "HH-APP-PACKAGE-v1",
                "version": "t131-" + uuid4().hex[:12],
                "files": entries,
                "total_size": total,
                "target_hardware": hardware,
                "vendor_firmware_min": "1.0.0",
                "vendor_firmware_max": "1.0.0",
                "config_schema_min": "HH-CONFIG-v1",
                "config_schema_max": "HH-CONFIG-v1",
                "min_launcher_version": "1.0.0",
            }
        )
        supplied = [
            {**entry, "body_b64": base64.b64encode(body).decode()}
            for entry, (_, body) in zip(entries, files, strict=True)
        ]
        with s.conn.transaction():
            s.conn.execute("SET LOCAL ROLE huahai_release_operator")
            result = s.conn.execute(
                "SELECT operator_rpc.sensor_app_release_register(%s,%s,%s,%s)",
                (manifest.decode(), hashlib.sha256(manifest).hexdigest(), "e" * 64, json.dumps(supplied)),
            ).fetchone()[0]
            s.conn.execute("RESET ROLE")
        return result

    limit = s.conn.execute(
        "SELECT max_package_bytes FROM iot.gateway_hardware_models WHERE hardware='ED2-V1'"
    ).fetchone()[0]
    for hardware, total in [("ED1-V2", 131072), ("ED2-V1", 131073), ("ED2-V1", limit)]:
        assert register(hardware, total)["replayed"] is False
    for hardware, total in [("ED1-V2", 131073), ("ED1-V1", 131073), ("ED2-V1", limit + 1)]:
        assert_reason(s, lambda h=hardware, t=total: register(h, t), "APP_RELEASE_INVALID")


def functions(s):
    rows = s.conn.execute(
        "SELECT f.name,md5(p.prosrc),p.proowner::regrole::text,array_to_string(p.proconfig,';'),p.prosecdef,"
        " ARRAY(SELECT CASE a.grantee WHEN 0 THEN 'PUBLIC' ELSE a.grantee::regrole::text END"
        "  FROM aclexplode(p.proacl) a WHERE a.grantee<>p.proowner ORDER BY 1)"
        " FROM unnest(%s::text[]) f(name) JOIN pg_proc p ON p.oid=to_regprocedure(f.name)",
        (list(FUNCTIONS),),
    ).fetchall()
    found = {row[0]: row[1:] for row in rows}
    assert set(found) == set(FUNCTIONS)
    for name, (_, owner, path, grantees) in FUNCTIONS.items():
        assert found[name][1:] == (owner, "search_path=" + path, True, grantees), name
    return {name: row[0] for name, row in found.items()}


def test_131_rollback(scene):
    s = scene
    applied = functions(s)
    run_file(s, UP)  # 已执行过：再跑一遍什么都不变
    assert functions(s) == applied
    assert s.conn.execute(
        "SELECT proowner::regrole::text,prosecdef,provolatile,"
        " ARRAY(SELECT grantee::regrole::text FROM aclexplode(proacl) WHERE grantee<>proowner ORDER BY 1)"
        " FROM pg_proc WHERE oid=to_regprocedure('iot.gateway_bus_ids(uuid)')"
    ).fetchone() == ("huahai_owner", True, "s", [DATA_OWNER, "huahai_farm_iot_read_owner"])  # 后一个是 143 授的

    class Undo(Exception):
        pass

    # 单路的旧数据不管叫什么、有没有 ED1-V1 能力行，都不挡回退
    old_version(s, box(s), ["rs485"])
    old_version(s, box(s, "ED1-V1"), ONE)
    ed2 = box(s, "ED2-V1")
    with pytest.raises(Undo), s.conn.transaction():
        run_file(s, DOWN_139)
        run_file(s, DOWN)
        assert functions(s) == {name: row[0] for name, row in FUNCTIONS.items()}
        assert s.conn.execute(
            "SELECT to_regprocedure('iot.gateway_bus_ids(uuid)'),"
            "to_regprocedure('iot.sensor_configuration_bus_list_guard()'),"
            "(SELECT count(*) FROM pg_trigger WHERE tgname='sensor_configuration_bus_list_guard')"
        ).fetchone() == (None, None, 0)
        run_file(s, DOWN)  # 回退也可重复执行
        run_file(s, UP)
        run_file(s, UP_139)
        assert functions(s) == applied
        raise Undo
    raw_save(s, ed2, TWO)
    with pytest.raises(psycopg.errors.RaiseException, match="131 回退被拒绝：已有 1 版"):
        run_file(s, DOWN)
    assert functions(s) == applied and bus_ids(s, ed2) == TWO


def test_130_rollback_is_refused_while_131_is_applied(scene):
    s = scene
    gateway = box(s, "ED1-V2")
    before = hardware_functions(s), functions(s)
    with pytest.raises(psycopg.errors.RaiseException, match="130 回退被拒绝：131 还在"):
        run_file(s, DOWN_130)
    assert (hardware_functions(s), functions(s)) == before
    assert s.conn.execute("SELECT count(*) FROM iot.gateway_hardware_profiles").fetchone()[0] == 2
    assert s.boxes.get(gateway, s.ids["ua"])["bus_ids"] == ONE


def test_131_aborts_when_a_body_is_not_the_reviewed_one(scene):
    s = scene
    run_file(s, DOWN)
    name = "admin_rpc.sensor_initial_validate(uuid,uuid,bigint,bigint,jsonb)"
    definition = s.conn.execute("SELECT pg_get_functiondef(to_regprocedure(%s))", (name,)).fetchone()[0]
    s.conn.execute(definition.replace('"baudrate":9600', '"baudrate":4800'))
    with pytest.raises(psycopg.errors.RaiseException, match="131 被拒绝"):
        run_file(s, UP)
    assert s.conn.execute("SELECT to_regprocedure('iot.gateway_bus_ids(uuid)')").fetchone()[0] is None
