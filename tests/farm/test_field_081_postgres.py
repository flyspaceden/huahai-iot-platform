"""地块底座第 2 期（SQL 081）：地块档案表、平台作物清单、设备登记总闸放开到地块（POND + FIELD）。
只测主流程与安全：塘口经过四个函数的结果和放开前一样、只有地块的基地能列出地块并给地块登记盒子、
COOP 仍然拿不到、地块档案只能挂在地块上且作物只能取自作物清单、平台作物管理函数的规则与授权、
回退后地块又拿不到、作物清单一并删除。
前提：本地专用测试库（已执行到 next/077）。每个用例在一个事务内执行 081（去掉 BEGIN/COMMIT）、造数，
结束整体回滚，不把 081 提交进库。"""

import json
from datetime import timedelta
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_insurers_070_postgres import DSN_FILE, ROOT, _strip

from huahai_iot_admin.function_permissions import PERMISSION_CATALOG

NEXT = ROOT / "sql/baseline/next"
ADMIN = UUID("00000000-0000-4000-8000-000000000081")  # 每个用例在事务内建的平台超管（随回滚消失）
SERIAL = "SN-FIELD-081"
KEY_HASH = "f" * 64
TRACE = UUID("00000000-0000-4000-8000-0000000000aa")
ACTIONS = ("gateway.read", "gateway.create", "sensor.read", "sensor.create", "telemetry.read")
_STATIONS: dict = {}


@pytest.fixture
def tx():
    if not DSN_FILE.exists():
        pytest.skip("专用本地PostgreSQL未配置")
    with psycopg.connect(DSN_FILE.read_text().strip()) as c:
        assert c.info.dbname == "huahai_farm_local_20261015" and c.info.host == "127.0.0.1"
        try:
            _STATIONS.clear()
            _platform_admin(c)
            yield c
        finally:
            c.rollback()


def _platform_admin(c):
    """平台超管 + 平台超管角色的功能权限目录（线上结构测试库只有表结构，事务内补齐）。"""
    c.execute(
        "INSERT INTO iam.roles(role_code,name) VALUES('PLATFORM_SUPER_ADMIN','平台超级管理员') "
        "ON CONFLICT (role_code) DO NOTHING"
    )
    for item in PERMISSION_CATALOG:
        resource, _, action = item["code"].partition(":")
        c.execute(
            "INSERT INTO iam.permissions(permission_code,resource,action,risk_level,maker_checker_required) "
            "VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            (item["code"], resource, action or "access", item["risk_level"], item["maker_checker_required"]),
        )
    c.execute(
        "INSERT INTO iam.role_permissions(role_id,permission_id) SELECT r.role_id,p.permission_id "
        "FROM iam.roles r,iam.permissions p WHERE r.role_code='PLATFORM_SUPER_ADMIN' ON CONFLICT DO NOTHING"
    )
    c.execute(
        "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status) "
        "VALUES(%s,%s,'地块测试平台超管','$argon2id$local-081','ACTIVE')",
        (ADMIN, "field081-" + uuid4().hex[:8]),
    )
    c.execute(
        "INSERT INTO iam.user_roles(user_id,role_id,valid_from) SELECT %s,role_id,now()-interval '1 minute' "
        "FROM iam.roles WHERE role_code='PLATFORM_SUPER_ADMIN'",
        (ADMIN,),
    )


def as_platform(c):
    """本事务以平台超管身份拿设备登记相关的 capability（照 test_insurers_070 的 _act_as 写法）。"""
    session = c.execute(
        "INSERT INTO iam.admin_sessions(session_family_id,user_id,token_hash,csrf_hash,idle_expires_at,"
        "absolute_expires_at,auth_time) VALUES(gen_random_uuid(),%s,%s,repeat('b',64),"
        "now()+interval '1 hour',now()+interval '1 day',now()) RETURNING session_id",
        (ADMIN, uuid4().hex + uuid4().hex),
    ).fetchone()[0]
    for action in ACTIONS:
        c.execute(
            "INSERT INTO iam.request_capabilities(backend_pid,transaction_id,action,actor_id,session_id) "
            "VALUES(pg_backend_pid(),txid_current(),%s,%s,%s)",
            (action, ADMIN, session),
        )


def run_migration(c, name):
    c.execute(_strip((NEXT / name).read_text()))


def call(c, fn, *args):
    marks = ",".join(["%s"] * len(args))
    return c.execute(f"SELECT {fn}({marks})", args).fetchone()[0]


def make_station(c):
    org = c.execute(
        "INSERT INTO iot.organizations(name) VALUES(%s) RETURNING organization_id",
        ("地块测试公司" + uuid4().hex[:6],),
    ).fetchone()[0]
    c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (org,))
    station = c.execute(
        "INSERT INTO iot.stations(organization_id,station_code,name,station_type) "
        "VALUES(%s,%s,'地块测试基地','AQUACULTURE') RETURNING station_id",
        (org, "FLD-" + uuid4().hex[:12]),
    ).fetchone()[0]
    c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (station,))
    group = c.execute(
        "INSERT INTO farm.management_groups(organization_id,station_id,name) "
        "VALUES(%s,%s,'一组') RETURNING group_id",
        (org, station),
    ).fetchone()[0]
    _STATIONS[station] = (org, group)
    return station


def make_unit(c, unit_type, station=None):
    station = station or make_station(c)
    org, group = _STATIONS[station]
    return c.execute(
        "INSERT INTO farm.production_units(organization_id,station_id,group_id,unit_type,name,code) "
        "VALUES(%s,%s,%s,%s,%s,%s) RETURNING unit_id",
        (org, station, group, unit_type, unit_type + "单元", uuid4().hex[:6]),
    ).fetchone()[0]


def insert_profile(c, unit, *, crop_code):
    sql = "SELECT organization_id FROM farm.production_units WHERE unit_id=%s"
    org = c.execute(sql, (unit,)).fetchone()[0]
    person = c.execute(
        "INSERT INTO farm.business_users(display_name) VALUES('地块档案测试人') RETURNING user_id"
    ).fetchone()[0]
    c.execute(
        "INSERT INTO farm.field_profiles(organization_id,unit_id,crop_code,updated_by) VALUES(%s,%s,%s,%s)",
        (org, unit, crop_code, person),
    )
    c.execute(
        "INSERT INTO farm.field_profile_events(organization_id,unit_id,version,before_value,"
        "after_value,actor) VALUES(%s,%s,1,NULL,%s,%s)",
        (org, unit, Jsonb({"crop_code": crop_code}), person),
    )


def add_box(c, station, unit, name="塘口盒子"):
    return call(
        c,
        "admin_rpc.gateway_onboarding_create_for_pond",
        station,
        unit,
        name,
        "",
        SERIAL + uuid4().hex[:4],
        uuid4().hex * 2,
        TRACE,
    )


def pond_views(c, station, pond):
    """塘口经过四个函数看到的全部结果（时间点固定在“刚才”，前后可比）。"""
    at = c.execute("SELECT clock_timestamp()").fetchone()[0] - timedelta(microseconds=1)
    options = call(c, "admin_rpc.pond_options", station, "gateway.create")
    return (
        call(c, "farm.pond_admin_unit", pond, ADMIN),
        [
            {k: v for k, v in item.items() if k != "unit_type"}
            for item in options["items"]
            if item["unit_id"] == str(pond)
        ],
        call(c, "farm.pond_gateway_relations", pond, at),
        call(c, "farm.pond_point_options", pond, at),
    )


def test_field_can_pass_the_device_gate_and_pond_is_unchanged(tx):
    station = make_station(tx)
    pond, field = make_unit(tx, "POND", station), make_unit(tx, "FIELD", station)
    as_platform(tx)
    add_box(tx, station, pond)
    before = pond_views(tx, station, pond)
    assert before[2] and before[2][0]["unit_id"] == str(pond)  # 塘口上有一个登记的盒子
    assert call(tx, "farm.pond_admin_unit", field, ADMIN) is None  # 迁移前不认地块
    run_migration(tx, "081_field_device_context.sql")
    after = pond_views(tx, station, pond)
    assert {k: v for k, v in after[0].items() if k != "unit_type"} == before[0]
    assert after[0]["unit_type"] == "POND"
    assert after[1:] == before[1:]
    assert call(tx, "farm.pond_admin_unit", field, ADMIN)["unit_type"] == "FIELD"
    coop = make_unit(tx, "COOP", station)
    assert call(tx, "farm.pond_admin_unit", coop, ADMIN) is None
    with pytest.raises(psycopg.errors.RaiseException, match="RESOURCE_NOT_FOUND"), tx.transaction():
        call(tx, "farm.pond_point_options", coop, tx.execute("SELECT now()").fetchone()[0])


def test_station_with_only_fields_lists_them_for_onboarding(tx):
    run_migration(tx, "081_field_device_context.sql")
    station = make_station(tx)
    field = make_unit(tx, "FIELD", station=station)
    make_unit(tx, "COOP", station=station)
    as_platform(tx)
    items = call(tx, "admin_rpc.pond_options", station, "gateway.create")["items"]
    assert [(i["unit_id"], i["unit_type"]) for i in items] == [(str(field), "FIELD")]
    assert "business_user_id" not in items[0]


def test_gateway_onboarding_for_a_field(tx):
    run_migration(tx, "081_field_device_context.sql")
    station = make_station(tx)
    field = make_unit(tx, "FIELD", station=station)
    as_platform(tx)
    made = call(
        tx,
        "admin_rpc.gateway_onboarding_create_for_pond",
        station,
        field,
        "地块盒子",
        "",
        SERIAL,
        KEY_HASH,
        TRACE,
    )
    assert made is not None and made["unit_id"] == str(field)
    assert tx.execute("SELECT unit_id FROM farm.gateway_pond_targets WHERE unit_id=%s", (field,)).fetchone()
    at = tx.execute("SELECT clock_timestamp()").fetchone()[0] - timedelta(microseconds=1)
    assert [g["gateway_id"] for g in call(tx, "farm.pond_gateway_relations", field, at)] == [
        made["gateway_id"]
    ]


# 部署说明 §16.11.4 里“确认不要这些数据后再回退”的清理语句（导出备份之后、以 huahai_owner 执行）
CLEAR_FIELD_DATA = (
    "TRUNCATE farm.field_profile_events, farm.field_profiles",
    "DELETE FROM farm.crops WHERE NOT builtin",
    "UPDATE farm.crops SET status='ACTIVE' WHERE builtin AND status<>'ACTIVE'",
)


def test_field_profile_only_for_fields_and_rollback_refused_with_data(tx):
    """地块档案只能挂在地块上；还有地块档案、修改记录、后台新加的作物时，081 回退拒绝执行（不静默删数据）。"""
    run_migration(tx, "081_field_device_context.sql")
    with pytest.raises(psycopg.errors.CheckViolation, match="FIELD_PROFILE_UNIT_NOT_FIELD"), tx.transaction():
        insert_profile(tx, make_unit(tx, "POND"), crop_code="lychee")
    insert_profile(tx, make_unit(tx, "FIELD"), crop_code="lychee")
    with pytest.raises(psycopg.errors.RaiseException), tx.transaction():  # 修改记录只追加
        tx.execute("DELETE FROM farm.field_profile_events")
    as_crop_admin(tx)
    crop_create(tx, "白菜")
    tx.execute("RESET ROLE")
    with (
        pytest.raises(
            psycopg.errors.ObjectNotInPrerequisiteState,
            match=r"081 回退被拒绝：还有地块档案 1 条、修改记录 1 条、需保留的作物（.*白菜.*）",
        ),
        tx.transaction(),
    ):
        run_migration(tx, "rollback/081_field_device_context_down.sql")
    assert tx.execute("SELECT count(*) FROM farm.field_profiles").fetchone()[0] == 1


def test_rollback_refused_while_a_builtin_crop_is_disabled(tx):
    """内置作物被停用：重新执行 081 会把它恢复成启用，所以也拒绝回退。"""
    run_migration(tx, "081_field_device_context.sql")
    tx.execute("UPDATE farm.crops SET status='DISABLED' WHERE crop_code='lychee'")
    with (
        pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match=r"内置，已停用"),
        tx.transaction(),
    ):
        run_migration(tx, "rollback/081_field_device_context_down.sql")


def test_rollback_succeeds_after_field_data_is_cleared(tx):
    """按部署说明清掉地块档案、修改记录、后台新加的作物并把内置作物恢复启用后，回退成功、表和函数都删掉。"""
    run_migration(tx, "081_field_device_context.sql")
    insert_profile(tx, make_unit(tx, "FIELD"), crop_code="lychee")
    tx.execute("UPDATE farm.crops SET status='DISABLED' WHERE crop_code='cherry_tomato'")
    as_crop_admin(tx)
    crop_create(tx, "白菜")  # 后台新加的作物
    tx.execute("RESET ROLE")
    for statement in CLEAR_FIELD_DATA:
        tx.execute(statement)
    run_migration(tx, "rollback/081_field_device_context_down.sql")
    assert call(tx, "farm.pond_admin_unit", make_unit(tx, "FIELD"), ADMIN) is None
    assert tx.execute("SELECT to_regclass('farm.field_profiles'),to_regclass('farm.crops')").fetchone() == (
        None,
        None,
    )
    assert crop_functions(tx) == []
    assert tx.execute(
        "SELECT to_regprocedure('admin_rpc.crop_json(text)'),"
        "to_regprocedure('admin_rpc.crop_write_audit(uuid,text,character,jsonb,text,jsonb,jsonb)'),"
        "to_regprocedure('farm.crop_field_counts()')"
    ).fetchone() == (None, None, None)


def test_rollback_refused_while_a_box_sits_on_a_field(tx):
    run_migration(tx, "081_field_device_context.sql")
    station = make_station(tx)
    field = make_unit(tx, "FIELD", station=station)
    as_platform(tx)
    add_box(tx, station, field, "地块盒子")
    with (
        pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match="当前登记在地块上"),
        tx.transaction(),
    ):
        run_migration(tx, "rollback/081_field_device_context_down.sql")


def test_rollback_refused_while_another_function_uses_field_profiles(tx):
    """守卫一：081 之外还有函数引用地块档案（如 083）时拒绝回退。"""
    run_migration(tx, "081_field_device_context.sql")
    tx.execute(
        "CREATE FUNCTION farm.test_081_uses_field_profiles() RETURNS bigint LANGUAGE sql "
        "AS 'SELECT count(*) FROM farm.field_profiles'"
    )
    with (
        pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match="test_081_uses_field_profiles"),
        tx.transaction(),
    ):
        run_migration(tx, "rollback/081_field_device_context_down.sql")


def test_rollback_refused_for_a_role_that_cannot_bypass_rls(tx):
    """执行角色守卫：不能绕过行级安全的角色看不全数据，直接拒绝。"""
    run_migration(tx, "081_field_device_context.sql")
    with (
        pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match="不能绕过行级安全"),
        tx.transaction(),
    ):
        tx.execute("SET LOCAL ROLE huahai_farm_runtime")
        run_migration(tx, "rollback/081_field_device_context_down.sql")


# ── 平台作物清单（farm.crops）与平台作物管理函数（admin_rpc.crop_*）───────────────────────────
CROP_FUNCTIONS = ("crop_create", "crop_delete", "crop_list", "crop_update")


def as_crop_admin(c):
    """本事务以平台超管身份经后台登录角色调用平台函数（照 test_insurers_070 的 _act_as）。"""
    session = c.execute(
        "INSERT INTO iam.admin_sessions(session_family_id,user_id,token_hash,csrf_hash,idle_expires_at,"
        "absolute_expires_at,auth_time) VALUES(gen_random_uuid(),%s,%s,repeat('b',64),"
        "now()+interval '1 hour',now()+interval '1 day',now()) RETURNING session_id",
        (ADMIN, uuid4().hex + uuid4().hex),
    ).fetchone()[0]
    c.execute(
        "INSERT INTO iam.request_capabilities(backend_pid,transaction_id,action,actor_id,session_id) "
        "VALUES(pg_backend_pid(),txid_current(),'surface.backend.access',%s,%s)",
        (ADMIN, session),
    )
    c.execute("SET LOCAL ROLE huahai_admin_login")


def command(command_id=None):
    return json.dumps({"command_id": str(command_id or uuid4())})


def crop_create(c, name, command_id=None):
    return c.execute("SELECT admin_rpc.crop_create(%s,%s::jsonb)", (name, command(command_id))).fetchone()[0]


def crop_update(c, code, patch, version):
    return c.execute(
        "SELECT admin_rpc.crop_update(%s,%s::jsonb,%s,%s::jsonb)",
        (code, json.dumps(patch), version, command()),
    ).fetchone()[0]


def crop_delete(c, code, version):
    return c.execute("SELECT admin_rpc.crop_delete(%s,%s,%s::jsonb)", (code, version, command())).fetchone()[
        0
    ]


def crop_functions(c):
    return [
        r[0]
        for r in c.execute(
            "SELECT p.oid::regprocedure::text FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace "
            "WHERE n.nspname='admin_rpc' AND p.proname = ANY(%s) ORDER BY 1",
            (list(CROP_FUNCTIONS),),
        )
    ]


def test_builtin_crops_seeded(tx):
    run_migration(tx, "081_field_device_context.sql")
    rows = tx.execute(
        "SELECT crop_code,name,builtin,status FROM farm.crops ORDER BY sort_order,name"
    ).fetchall()
    assert rows == [
        ("lychee", "荔枝", True, "ACTIVE"),
        ("longan", "龙眼", True, "ACTIVE"),
        ("cherry_tomato", "圣女果", True, "ACTIVE"),
        ("agarwood", "沉香", True, "ACTIVE"),
    ]


def test_crop_create_is_idempotent_and_names_are_unique(tx):
    run_migration(tx, "081_field_device_context.sql")
    as_crop_admin(tx)
    command_id = uuid4()
    made = crop_create(tx, " 白菜 ", command_id)
    assert made["name"] == "白菜" and made["builtin"] is False and made["status"] == "ACTIVE"
    assert len(made["crop_code"]) == 14 and made["crop_code"].startswith("c_")
    int(made["crop_code"][2:], 16)  # 12 位十六进制
    assert made["crop_code"][2:] == made["crop_code"][2:].lower() and made["field_count"] == 0
    assert crop_create(tx, " 白菜 ", command_id) == made  # 同一操作编号重放第一次结果
    with pytest.raises(psycopg.errors.RaiseException, match="CROP_NAME_TAKEN"), tx.transaction():
        crop_create(tx, "白菜")
    listed = tx.execute("SELECT admin_rpc.crop_list()").fetchone()[0]["items"]
    assert [i["name"] for i in listed] == ["荔枝", "龙眼", "圣女果", "沉香", "白菜"]
    tx.execute("RESET ROLE")
    assert (
        tx.execute(
            "SELECT count(*) FROM iot.audit_logs WHERE actor_id=%s AND action='crop.create' AND object_id=%s",
            (str(ADMIN), made["crop_code"]),
        ).fetchone()[0]
        == 1
    )


def test_crop_update_rules(tx):
    run_migration(tx, "081_field_device_context.sql")
    as_crop_admin(tx)
    with pytest.raises(psycopg.errors.RaiseException, match="CROP_BUILTIN"), tx.transaction():
        crop_update(tx, "lychee", {"name": "妃子笑"}, 1)
    made = crop_create(tx, "白菜")
    renamed = crop_update(tx, made["crop_code"], {"name": "大白菜"}, 1)
    assert (renamed["name"], renamed["version"]) == ("大白菜", 2)
    with pytest.raises(psycopg.errors.RaiseException, match="VERSION_CONFLICT"), tx.transaction():
        crop_update(tx, made["crop_code"], {"name": "小白菜"}, 1)
    disabled = crop_update(tx, "lychee", {"status": "DISABLED"}, 1)
    assert (disabled["name"], disabled["status"], disabled["version"]) == ("荔枝", "DISABLED", 2)


def test_crop_delete_rules(tx):
    run_migration(tx, "081_field_device_context.sql")
    as_crop_admin(tx)
    with pytest.raises(psycopg.errors.RaiseException, match="CROP_BUILTIN"), tx.transaction():
        crop_delete(tx, "lychee", 1)
    used, unused = crop_create(tx, "白菜"), crop_create(tx, "菜心")
    tx.execute("RESET ROLE")
    insert_profile(tx, make_unit(tx, "FIELD"), crop_code=used["crop_code"])
    tx.execute("SET LOCAL ROLE huahai_admin_login")
    listed = {i["crop_code"]: i for i in tx.execute("SELECT admin_rpc.crop_list()").fetchone()[0]["items"]}
    assert listed[used["crop_code"]]["field_count"] == 1  # 跨公司合计，只给数字
    with pytest.raises(psycopg.errors.RaiseException, match="CROP_IN_USE"), tx.transaction():
        crop_delete(tx, used["crop_code"], 1)
    assert crop_delete(tx, unused["crop_code"], 1)["crop_code"] == unused["crop_code"]
    tx.execute("RESET ROLE")
    assert (
        tx.execute("SELECT count(*) FROM farm.crops WHERE crop_code=%s", (unused["crop_code"],)).fetchone()[0]
        == 0
    )


def test_field_profile_crop_must_come_from_the_crop_list(tx):
    run_migration(tx, "081_field_device_context.sql")
    assert (
        tx.execute(
            "SELECT count(*) FROM information_schema.columns WHERE table_schema='farm' "
            "AND table_name='field_profiles' AND column_name='crop_name'"
        ).fetchone()[0]
        == 0
    )
    for code in ("rice", "other"):  # 不在清单里的编码、原来的“其他”都不行
        with pytest.raises(psycopg.errors.ForeignKeyViolation), tx.transaction():
            insert_profile(tx, make_unit(tx, "FIELD"), crop_code=code)


def test_crops_are_read_only_for_runtime_and_functions_are_platform_only(tx):
    run_migration(tx, "081_field_device_context.sql")
    tx.execute("SET LOCAL ROLE huahai_farm_runtime")
    assert tx.execute("SELECT count(*) FROM farm.crops").fetchone()[0] == 4
    for sql in (
        "INSERT INTO farm.crops(crop_code,name) VALUES('rice','水稻')",
        "UPDATE farm.crops SET status='DISABLED'",
        "DELETE FROM farm.crops WHERE crop_code='lychee'",
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), tx.transaction():
            tx.execute(sql)
    tx.execute("RESET ROLE")
    functions = crop_functions(tx)
    assert len(functions) == 4
    for fn in functions:
        public_execute, runtime_execute = tx.execute(
            "SELECT EXISTS(SELECT 1 FROM pg_proc p, aclexplode(p.proacl) a WHERE p.oid=%s::regprocedure "
            "AND a.grantee=0 AND a.privilege_type='EXECUTE'), "
            "has_function_privilege('huahai_farm_runtime',%s::regprocedure,'EXECUTE')",
            (fn, fn),
        ).fetchone()
        assert (public_execute, runtime_execute) == (False, False), fn


def test_crop_field_counts_is_only_for_the_platform_function_owner(tx):
    run_migration(tx, "081_field_device_context.sql")
    fn = "farm.crop_field_counts()"
    assert tx.execute(
        "SELECT has_function_privilege('huahai_farm_runtime',%s::regprocedure,'EXECUTE'),"
        "has_function_privilege('huahai_admin_login',%s::regprocedure,'EXECUTE'),"
        "EXISTS(SELECT 1 FROM pg_proc p, aclexplode(p.proacl) a WHERE p.oid=%s::regprocedure "
        "AND a.grantee=0 AND a.privilege_type='EXECUTE'),"
        "has_function_privilege('huahai_admin_rpc_owner',%s::regprocedure,'EXECUTE')",
        (fn, fn, fn, fn),
    ).fetchone() == (False, False, False, True)
    # 后台函数属主不再能直接读地块档案表
    assert not tx.execute(
        "SELECT has_any_column_privilege('huahai_admin_rpc_owner','farm.field_profiles','SELECT')"
    ).fetchone()[0]


def test_rollback_refused_while_another_function_uses_crops(tx):
    """依赖守卫也认只引用作物清单的函数。"""
    run_migration(tx, "081_field_device_context.sql")
    tx.execute(
        "CREATE FUNCTION farm.test_081_uses_crops() RETURNS bigint LANGUAGE sql "
        "AS 'SELECT count(*) FROM farm.crops'"
    )
    with (
        pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match="test_081_uses_crops"),
        tx.transaction(),
    ):
        run_migration(tx, "rollback/081_field_device_context_down.sql")


def test_081_refuses_an_old_shape_field_profiles_table(tx):
    """执行过旧版 081（地块档案带 crop_name）的本机库：直接报错，要求先回退。"""
    tx.execute(
        "CREATE TABLE farm.field_profiles(organization_id uuid, unit_id uuid, crop_code text, crop_name text)"
    )
    with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match="先执行回退"), tx.transaction():
        run_migration(tx, "081_field_device_context.sql")
