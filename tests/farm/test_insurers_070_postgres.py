"""保险公司查看授权（SQL 070）：farm.insurers / insurer_members / insurer_grants / insurer_grant_stations /
insurer_grant_units 与 admin_rpc.insurer_* 平台管理函数。
前提：本地专用测试库（已执行到 next/061）。每个用例在一个事务内先执行 070（可重复执行）、造数，结束回滚。"""

import json
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest

from huahai_iot_admin.security import hash_admin_password

ROOT = Path(__file__).resolve().parents[2]
DSN_FILE = ROOT / ".local/farm-dev/owner-dsn"
UP = ROOT / "sql/baseline/next/070_insurers.sql"
DOWN = ROOT / "sql/baseline/next/rollback/070_insurers_down.sql"
# 071–077 都依赖 070（070 的回退在它们还在时拒绝执行）：按 077→076→075→074→073→072→071 的顺序先回退已存在的，
# 事务结束整体回滚
_NEXT = ROOT / "sql/baseline/next"
LATER_DOWNS = (
    ("farm.insurer_display_view()", _NEXT / "rollback/077_insurer_display_accounts_down.sql"),
    ("farm.insurer_alert_reserve(uuid,text,text,text)", _NEXT / "rollback/076_insurer_alert_push_down.sql"),
    ("farm.insurer_preview(uuid)", _NEXT / "rollback/075_insurer_screen_down.sql"),
    ("admin_rpc.insurer_member_unbind_wechat(uuid,jsonb)", _NEXT / "rollback/074_insurer_phase2_down.sql"),
    ("farm.insurer_can_read_unit(uuid)", _NEXT / "rollback/073_history_contract_reapprove_insurer_down.sql"),
    ("farm.insurer_can_read_unit(uuid)", _NEXT / "rollback/072_insurer_read_access_down.sql"),
    ("farm.guard_insurer_membership()", _NEXT / "rollback/071_insurer_phone_exclusive_down.sql"),
)
BASIC = ["PROFILE", "READINGS", "DEVICES", "WEATHER"]
TABLES = ("insurers", "insurer_members", "insurer_grants", "insurer_grant_stations", "insurer_grant_units")


def _strip(text):
    return "\n".join(line for line in text.splitlines() if line.strip() not in {"BEGIN;", "COMMIT;"})


@contextmanager
def _owner_tx(apply=True):
    if not DSN_FILE.exists():
        pytest.skip("专用本地PostgreSQL未配置")
    dsn = DSN_FILE.read_text().strip()
    with psycopg.connect(dsn) as c:
        assert c.info.dbname == "huahai_farm_local_20261015" and c.info.host == "127.0.0.1"
        try:
            if apply:
                c.execute(_strip(UP.read_text()))
            yield c
        finally:
            c.rollback()


def _admin_user(c, name, *, platform):
    user = c.execute(
        "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status) "
        "VALUES(%s,%s,%s,'ACTIVE') RETURNING user_id",
        ("insurer-" + uuid4().hex[:10], name, hash_admin_password("local-insurer-" + uuid4().hex)),
    ).fetchone()[0]
    if platform:
        c.execute("INSERT INTO iam.roles(role_code,name) VALUES('PLATFORM_SUPER_ADMIN','平台超级管理员') "
                  "ON CONFLICT (role_code) DO NOTHING")
        c.execute(
            "INSERT INTO iam.user_roles(user_id,role_id,valid_from) "
            "SELECT %s,role_id,now()-interval '1 minute' FROM iam.roles WHERE role_code='PLATFORM_SUPER_ADMIN'",
            (user,),
        )
    session = c.execute(
        "INSERT INTO iam.admin_sessions(session_family_id,user_id,token_hash,csrf_hash,idle_expires_at,"
        "absolute_expires_at,auth_time) VALUES(gen_random_uuid(),%s,repeat('a',64),repeat('b',64),"
        "now()+interval '1 hour',now()+interval '1 day',now()) RETURNING session_id",
        (user,),
    ).fetchone()[0]
    return user, session


def _act_as(c, user, session):
    """本事务的后台操作人换成 user（先清掉本事务已有的 surface.backend.access 授权）。"""
    c.execute("RESET ROLE")
    c.execute("SET LOCAL session_replication_role=replica")
    c.execute("DELETE FROM iam.request_capabilities WHERE backend_pid=pg_backend_pid() "
              "AND transaction_id=txid_current()")
    c.execute("SET LOCAL session_replication_role=origin")
    c.execute(
        "INSERT INTO iam.request_capabilities(backend_pid,transaction_id,action,actor_id,session_id) "
        "VALUES(pg_backend_pid(),txid_current(),'surface.backend.access',%s,%s)",
        (user, session),
    )
    c.execute("SET LOCAL ROLE huahai_admin_login")


def _as_owner(c, sql, params=()):
    c.execute("RESET ROLE")
    try:
        return c.execute(sql, params).fetchone()
    finally:
        c.execute("SET LOCAL ROLE huahai_admin_login")


def _company(c, name, *, business_type="AQUACULTURE", units=2):
    org = c.execute("INSERT INTO iot.organizations(name) VALUES(%s) RETURNING organization_id",
                    (name + uuid4().hex[:6],)).fetchone()[0]
    c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (org,))
    if business_type != "AQUACULTURE":
        c.execute("UPDATE iot.organizations SET business_type=%s WHERE organization_id=%s", (business_type, org))
    station = c.execute(
        "INSERT INTO iot.stations(organization_id,station_code,name,station_type) "
        "VALUES(%s,%s,%s,'AQUACULTURE') RETURNING station_id",
        (org, "INS-" + uuid4().hex[:12], name + "基地"),
    ).fetchone()[0]
    c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (station,))
    group = c.execute("INSERT INTO farm.management_groups(organization_id,station_id,name) "
                      "VALUES(%s,%s,'一组') RETURNING group_id", (org, station)).fetchone()[0]
    unit_ids = [
        c.execute("INSERT INTO farm.production_units(organization_id,station_id,group_id,unit_type,name) "
                  "VALUES(%s,%s,%s,'POND',%s) RETURNING unit_id",
                  (org, station, group, f"{n}号塘")).fetchone()[0]
        for n in range(1, units + 1)
    ]
    return SimpleNamespace(org=str(org), station=str(station), units=[str(u) for u in unit_ids])


def _person(c, phone, *, company=None, status="ACTIVE"):
    user = c.execute("INSERT INTO farm.business_users(display_name,phone) VALUES('养殖户',%s) RETURNING user_id",
                     (phone,)).fetchone()[0]
    if company:
        c.execute("INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode,status) "
                  "VALUES(%s,%s,'FARMER','ALL_COMPANY',%s)", (company, user, status))
    return user


def _cmd():
    return json.dumps({"command_id": str(uuid4())})


def _create(c, name="保险公司甲"):
    return c.execute("SELECT admin_rpc.insurer_create(%s,%s,%s::jsonb)", (name, "备注", _cmd())).fetchone()[0]


def _add_member(c, insurer, phone, name="理赔员"):
    return c.execute("SELECT admin_rpc.insurer_member_add(%s,%s,%s,%s::jsonb)",
                     (insurer, name, phone, _cmd())).fetchone()[0]


def _save_grant(c, insurer, body, grant_id=None, version=None):
    return c.execute("SELECT admin_rpc.insurer_grant_save(%s,%s,%s::jsonb,%s,%s::jsonb)",
                     (insurer, grant_id, json.dumps(body), version, _cmd())).fetchone()[0]


def _body(company, *, mode="UNITS", units=(), stations=(), categories=("READINGS", "DEVICES", "WEATHER"),
          valid_from=None, valid_until=None):
    today = date.today()
    return {"organization_id": company.org,
            "scope": {"mode": mode, "unit_ids": list(units), "station_ids": list(stations)},
            "categories": list(categories),
            "valid_from": valid_from or (today - timedelta(days=1)).isoformat(),
            "valid_until": valid_until or (today + timedelta(days=364)).isoformat(),
            "note": "保单 A-1"}


@pytest.fixture
def platform_tx():
    with _owner_tx() as c:
        farm = _company(c, "授权养殖")
        user, session = _admin_user(c, "保险测试平台超管", platform=True)
        _act_as(c, user, session)
        yield c, farm, user, session


def test_create_insurer_add_member_and_grant_round_trip(platform_tx):
    c, farm, user, _ = platform_tx
    insurer = _create(c)
    assert (insurer["name"], insurer["status"], insurer["version"]) == ("保险公司甲", "ACTIVE", 1)
    member = _add_member(c, insurer["insurer_id"], "+8613900000001")
    assert (member["phone"], member["status"], member["wechat_bound"]) == ("13900000001", "ACTIVE", False)
    grant = _save_grant(c, insurer["insurer_id"], _body(farm, units=farm.units))
    assert grant["categories"] == BASIC and grant["state"] == "ACTIVE"
    assert sorted(u["unit_id"] for u in grant["scope"]["units"]) == sorted(farm.units)

    row = next(i for i in c.execute("SELECT admin_rpc.insurer_list()").fetchone()[0]["items"]
               if i["insurer_id"] == insurer["insurer_id"])
    assert (row["member_count"], row["grant_count"], row["unit_count"]) == (1, 1, 1 * 2)
    groups = c.execute("SELECT admin_rpc.insurer_unit_matrix(%s)", (insurer["insurer_id"],)).fetchone()[0]["groups"]
    units = {u["unit_id"]: u for g in groups for u in g["units"]}
    assert set(units) == set(farm.units)
    assert all(u["active"] == BASIC and u["pending"] == [] for u in units.values())
    assert _as_owner(c, "SELECT count(*) FROM iot.audit_logs WHERE actor_id=%s AND object_type IN "
                        "('insurer','insurer_member','insurer_grant')", (str(user),))[0] == 3
    # 保险公司的人绝不写入养殖公司成员表
    assert _as_owner(c, "SELECT count(*) FROM farm.company_memberships WHERE user_id=%s",
                     (member["user_id"],))[0] == 0


def test_grant_dates_are_beijing_days_and_state_is_derived(platform_tx):
    c, farm, _, _ = platform_tx
    insurer = _create(c)
    grant = _save_grant(c, insurer["insurer_id"],
                        _body(farm, units=farm.units[:1], valid_from="2026-11-17", valid_until="2027-11-16"))
    assert (grant["valid_from"], grant["valid_until"]) == ("2026-11-17", "2027-11-16")
    stored = _as_owner(c, "SELECT valid_from = '2026-11-17 00:00+08'::timestamptz, "
                          "valid_until = '2027-11-17 00:00+08'::timestamptz FROM farm.insurer_grants "
                          "WHERE grant_id=%s", (grant["grant_id"],))
    assert stored == (True, True)

    future = (date.today() + timedelta(days=30)).isoformat()
    pending = _save_grant(c, insurer["insurer_id"],
                          _body(farm, units=farm.units[1:], categories=("ALERTS",), valid_from=future,
                                valid_until=(date.today() + timedelta(days=400)).isoformat()))
    assert pending["state"] == "PENDING" and pending["expires_in_days"] is None
    groups = c.execute("SELECT admin_rpc.insurer_unit_matrix(%s)", (insurer["insurer_id"],)).fetchone()[0]["groups"]
    unit = next(u for g in groups for u in g["units"] if u["unit_id"] == farm.units[1])
    assert unit["active"] == [] and unit["pending"] == ["PROFILE", "ALERTS"]


def test_grant_rejects_other_company_units_and_koi_company(platform_tx):
    c, farm, user, session = platform_tx
    c.execute("RESET ROLE")
    other = _company(c, "别家养殖", units=1)
    koi = _company(c, "锦鲤", business_type="KOI", units=1)
    _act_as(c, user, session)
    insurer = _create(c)
    with pytest.raises(psycopg.Error, match="GRANT_SCOPE_INVALID"), c.transaction():
        _save_grant(c, insurer["insurer_id"], _body(farm, units=[farm.units[0], other.units[0]]))
    with pytest.raises(psycopg.Error, match="COMPANY_NOT_GRANTABLE"), c.transaction():
        _save_grant(c, insurer["insurer_id"], _body(koi, units=koi.units))


def test_member_phone_rules(platform_tx):
    c, farm, user, session = platform_tx
    c.execute("RESET ROLE")
    _person(c, "+8613900000011", company=farm.org)                    # 在用的养殖公司成员
    _person(c, "+8613900000012", company=farm.org, status="LEFT")     # 在所有公司都已离开
    _act_as(c, user, session)
    first, second = _create(c, "保险甲"), _create(c, "保险乙")
    with pytest.raises(psycopg.Error, match="PHONE_BELONGS_TO_FARM"), c.transaction():
        _add_member(c, first["insurer_id"], "+8613900000011")
    _add_member(c, first["insurer_id"], "+8613900000013")
    with pytest.raises(psycopg.Error, match="PHONE_BELONGS_TO_OTHER_INSURER"), c.transaction():
        _add_member(c, second["insurer_id"], "+8613900000013")
    stopped = _add_member(c, second["insurer_id"], "+8613900000012")
    assert stopped["status"] == "ACTIVE"


def test_non_platform_admin_is_refused():
    with _owner_tx() as c:
        user, session = _admin_user(c, "普通后台成员", platform=False)
        _act_as(c, user, session)
        with pytest.raises(psycopg.Error, match="ROLE_FORBIDDEN"), c.transaction():
            c.execute("SELECT admin_rpc.insurer_list()")


def test_migration_070_round_trip():
    with _owner_tx() as c:
        for marker, down in LATER_DOWNS:
            if c.execute("SELECT to_regprocedure(%s) IS NOT NULL", (marker,)).fetchone()[0]:
                c.execute(_strip(down.read_text()))
        c.execute(_strip(DOWN.read_text()))
        c.execute(_strip(DOWN.read_text()))  # 可重复执行
        assert c.execute("SELECT " + ",".join(f"to_regclass('farm.{t}')" for t in TABLES)).fetchone() == (None,) * 5
        assert c.execute("SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace "
                         "WHERE (n.nspname='admin_rpc' AND p.proname LIKE 'insurer%%') "
                         "OR (n.nspname='farm' AND p.proname IN ('insurer_grant_unit_rows',"
                         "'person_is_active_insurer'))").fetchone()[0] == 0
        c.execute(_strip(UP.read_text()))
        c.execute(_strip(UP.read_text()))  # 可重复执行
        assert all(c.execute("SELECT " + ",".join(f"to_regclass('farm.{t}') IS NOT NULL" for t in TABLES)).fetchone())
