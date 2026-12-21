"""摄像头小改 Task 1：迁移 150（拍照钟点放宽到每天 24 轮；盒子页读数函数多给 WiFi 名称）。

本机专用测试库（.local/farm-dev/owner-dsn）。每个用例一个不提交的事务，用例里先执行一遍 150，结束整体回滚。
只测主流程和回退。
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from test_orchard_camera_120_postgres import OWNER_DSN, _company, _insert

NEXT = Path(__file__).resolve().parents[2] / "sql/baseline/next"
UP = NEXT / "150_camera_small_fixes.sql"
DOWN = NEXT / "rollback/150_camera_small_fixes_down.sql"
RUNTIME = "huahai_farm_runtime"
AT = datetime(2026, 12, 21, 12, tzinfo=UTC)


@pytest.fixture
def owner():
    if not OWNER_DSN.exists():
        pytest.skip("未起本机专用测试库")
    with psycopg.connect(OWNER_DSN.read_text().strip(), row_factory=dict_row) as c:
        assert c.info.host == "127.0.0.1" and c.info.dbname == "huahai_farm_local_20261015"
        try:
            yield c
        finally:
            c.rollback()


def run_file(c, path):
    """在本用例事务里执行迁移文件（去掉它自己的 BEGIN / COMMIT）。"""
    c.execute("DROP TABLE IF EXISTS _m150_contract")  # 正式执行时随提交消失
    lines = [line for line in path.read_text().splitlines() if line not in ("BEGIN;", "COMMIT;")]
    with c.transaction():
        c.execute("\n".join(lines))


@pytest.fixture
def scene(owner):
    user = _insert(owner, "farm.business_users", user_id=uuid4(), display_name="摄像头小改用例")["user_id"]
    run_file(owner, UP)
    return SimpleNamespace(c=owner, user=user, farm=_company(owner, user, "示例果园"))


def hello(c, farm, at, **capabilities):
    c.execute(
        "INSERT INTO iot.sensor_control_hello_events(gateway_id,node_id,control_epoch,boot_nonce,boot_id,"
        "capabilities,received_at) VALUES(%s,%s,1,'nonce-1','boot-1',%s,%s)",
        (farm.gateway, farm.code, Jsonb(capabilities), at),
    )


def box_records(c, farm):
    """照线上：运行账号、设好公司后调函数。"""
    with c.transaction():
        c.execute("SET LOCAL ROLE " + RUNTIME)
        c.execute("SELECT set_config('farm.organization_id',%s,true)", (str(farm.org),))
        value = c.execute("SELECT farm.device_box_records(%s) AS v", (farm.gateway,)).fetchone()["v"]
        c.execute("RESET ROLE")
    return value


def capture_check(c):
    return c.execute(
        "SELECT pg_get_constraintdef(oid) AS d FROM pg_constraint"
        " WHERE conname='camera_schedules_capture_hours_check'"
    ).fetchone()["d"]


def test_device_box_records_wifi_ssid_hex(scene):
    s = scene
    assert box_records(s.c, s.farm)["wifi_ssid_hex"] is None  # 还没 hello
    hello(s.c, s.farm, AT - timedelta(hours=1), wifi_ssid_hex="aa")
    hello(s.c, s.farm, AT, wifi_ssid_hex="e69e9ce59bad", camera_ptz_v1=True)
    value = box_records(s.c, s.farm)
    assert value["wifi_ssid_hex"] == "e69e9ce59bad"
    assert {"gateway_code", "hardware", "app", "app_history", "config_history", "calibrations"} <= set(value)
    # 最新一条不合格（不是 hex、大写、单数个字符、太长）或没这个键：当没有，不往回找旧的
    for at, bad in enumerate(("xyz", "E69E", "abc", "ab" * 33, None), start=1):
        hello(s.c, s.farm, AT + timedelta(minutes=at), **({} if bad is None else {"wifi_ssid_hex": bad}))
        assert box_records(s.c, s.farm)["wifi_ssid_hex"] is None, bad


def test_schedule_constraint_allows_24_but_not_empty_or_out_of_range(scene):
    s = scene

    def save(hours):
        with s.c.transaction():
            s.c.execute(
                "INSERT INTO farm.camera_schedules(gateway_id,organization_id,capture_hours,ai_hours,"
                "updated_by) VALUES(%s,%s,%s::smallint[],'{}',%s) ON CONFLICT (gateway_id) DO UPDATE"
                " SET capture_hours=EXCLUDED.capture_hours",
                (s.farm.gateway, s.farm.org, hours, s.user),
            )

    save(list(range(24)))
    for hours in ([], [24], [1, None]):
        with pytest.raises(psycopg.errors.CheckViolation):
            save(hours)


def test_rollback_refuses_when_more_than_12_hours(scene):
    s = scene
    _insert(
        s.c,
        "farm.camera_schedules",
        gateway_id=s.farm.gateway,
        organization_id=s.farm.org,
        capture_hours=list(range(6, 19)),
        ai_hours=[],
        updated_by=s.user,
    )
    hello(s.c, s.farm, AT, wifi_ssid_hex="aa")
    before = capture_check(s.c)
    with pytest.raises(psycopg.Error, match="CAMERA_SCHEDULE_TOO_MANY_HOURS"):
        run_file(s.c, DOWN)
    assert capture_check(s.c) == before and "24" in before
    assert box_records(s.c, s.farm)["wifi_ssid_hex"] == "aa"


def test_apply_twice_rollback_twice_and_apply_again(scene):
    s = scene

    def contract():
        return s.c.execute(
            "SELECT farm._history_contract_ok() AS ok,farm._history_contract_hash() AS h"
        ).fetchone()

    before = contract()
    hello(s.c, s.farm, AT, wifi_ssid_hex="aa")
    run_file(s.c, UP)  # 夹具已执行过一次：可重复执行
    assert "<= 24" in capture_check(s.c)
    # 共用测试库里别的用例（如 24 轮的接口用例）会留下超过 12 轮的计划：本事务里删掉（用例结束回滚）
    s.c.execute("DELETE FROM farm.camera_schedules WHERE cardinality(capture_hours) > 12")
    _insert(
        s.c,
        "farm.camera_schedules",
        gateway_id=s.farm.gateway,
        organization_id=s.farm.org,
        capture_hours=list(range(7, 19)),
        ai_hours=[11],
        updated_by=s.user,
    )  # 12 轮可以回退
    run_file(s.c, DOWN)
    run_file(s.c, DOWN)
    assert "<= 12" in capture_check(s.c)
    assert "wifi_ssid_hex" not in box_records(s.c, s.farm)
    owner_and_grants = s.c.execute(
        "SELECT r.rolname,p.prosecdef,p.proconfig,has_function_privilege(%s,p.oid,'EXECUTE') AS run,"
        "has_function_privilege('public',p.oid,'EXECUTE') AS pub"
        " FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner"
        " WHERE p.oid=to_regprocedure('farm.device_box_records(uuid)')",
        (RUNTIME,),
    ).fetchone()
    assert owner_and_grants == {
        "rolname": "huahai_farm_iot_read_owner",
        "prosecdef": True,
        "proconfig": ["search_path=pg_catalog"],
        "run": True,
        "pub": False,
    }
    run_file(s.c, UP)
    assert box_records(s.c, s.farm)["wifi_ssid_hex"] == "aa"
    assert contract() == before
