"""锦鲤通道第 2 步 Task 1：迁移 044（鱼档案四张表 + “管理鱼档案（锦鲤）”权限）。

前提：本地专用测试库已执行 next/044。每个用例在一个事务里执行、结束回滚（重跑迁移的用例除外：
迁移本身可重复执行，重跑后数据不变）。只测主要约定。
"""

from pathlib import Path

import psycopg
import pytest
from test_member_adjustments_postgres import ORG, OTHER_ORG, add_member, as_member
from test_member_adjustments_postgres import database as tx_database

ROOT = Path(__file__).resolve().parents[2]
UP = ROOT / "sql/baseline/next/044_koi_fish.sql"
TABLES = ("koi_fish", "koi_fish_events", "koi_fish_shows", "koi_fish_photos")
CODE = "koi.fish.manage"


def _update_columns(c, table):
    rows = c.execute(
        "SELECT a.attname FROM pg_attribute a WHERE a.attrelid=to_regclass(%s) AND a.attnum>0 "
        "AND NOT a.attisdropped AND has_column_privilege('huahai_farm_runtime',a.attrelid,a.attnum,'UPDATE')",
        ("farm." + table,),
    ).fetchall()
    return {r["attname"] for r in rows}


def test_tables_have_forced_rls_and_narrow_grants():
    with tx_database() as c:
        for table in TABLES:
            row = c.execute(
                "SELECT relrowsecurity,relforcerowsecurity,"
                "has_table_privilege('huahai_farm_runtime',oid,'SELECT') AS can_select,"
                "has_table_privilege('huahai_farm_runtime',oid,'INSERT') AS can_insert,"
                "has_table_privilege('huahai_farm_runtime',oid,'UPDATE') AS can_update_table,"
                "has_table_privilege('huahai_farm_runtime',oid,'DELETE') AS can_delete "
                "FROM pg_class WHERE oid=to_regclass(%s)",
                ("farm." + table,),
            ).fetchone()
            assert row is not None, table
            assert row["relrowsecurity"] and row["relforcerowsecurity"], table
            assert row["can_select"] and row["can_insert"], table
            assert not row["can_update_table"] and not row["can_delete"], table
        assert _update_columns(c, "koi_fish_events") == set()
        # 046 执行后多一列按列 UPDATE（files_purged_at，视频清文件用）
        after_046 = c.execute(
            "SELECT EXISTS(SELECT 1 FROM pg_attribute WHERE attrelid='farm.koi_fish_photos'::regclass "
            "AND attname='files_purged_at' AND NOT attisdropped) AS v"
        ).fetchone()["v"]
        expected = {"length_cm", "voided_at", "voided_by"} | ({"files_purged_at"} if after_046 else set())
        assert _update_columns(c, "koi_fish_photos") == expected
        assert _update_columns(c, "koi_fish_shows") == {"voided_at", "voided_by"}
        assert _update_columns(c, "koi_fish") == {
            "code", "variety", "birth_year", "sex", "origin", "breeder", "note", "unit_id",
            "status", "status_date", "version", "deleted_at", "deleted_by",
        }


def _unit(c, org):
    row = c.execute("SELECT unit_id FROM farm.production_units WHERE organization_id=%s LIMIT 1", (org,)).fetchone()
    assert row is not None, "演练公司应有生产单元"
    return row["unit_id"]


def _fish(c, org, code, user, **extra):
    columns = {"organization_id": org, "code": code, "variety": "KOHAKU", "unit_id": _unit(c, org),
               "created_by": user, **extra}
    names = ",".join(columns)
    marks = ",".join(["%s"] * len(columns))
    return c.execute(
        f"INSERT INTO farm.koi_fish({names}) VALUES({marks}) RETURNING fish_id", tuple(columns.values())
    ).fetchone()["fish_id"]


def test_fish_code_unique_per_company():
    with tx_database() as c:
        user, _ = add_member(c, "MANAGER")
        c.execute("RESET ROLE")
        _fish(c, ORG, "K-001", user)
        with pytest.raises(psycopg.errors.UniqueViolation):
            with c.transaction():
                _fish(c, ORG, "k-001", user)
        # 另一家公司同编号可以
        _fish(c, OTHER_ORG, "K-001", user)
        # 已删除的鱼不占编号
        deleted = _fish(c, ORG, "K-002", user)
        c.execute(
            "UPDATE farm.koi_fish SET deleted_at=clock_timestamp(),deleted_by=%s WHERE fish_id=%s", (user, deleted)
        )
        _fish(c, ORG, "K-002", user)


def test_status_date_consistency():
    with tx_database() as c:
        user, _ = add_member(c, "MANAGER")
        c.execute("RESET ROLE")
        with pytest.raises(psycopg.errors.CheckViolation):
            with c.transaction():
                _fish(c, ORG, "K-010", user, status="SOLD")
        with pytest.raises(psycopg.errors.CheckViolation):
            with c.transaction():
                _fish(c, ORG, "K-011", user, status_date="2026-11-26")
        _fish(c, ORG, "K-012", user, status="SOLD", status_date="2026-11-26")
        # 软删除两列一起填
        with pytest.raises(psycopg.errors.CheckViolation):
            with c.transaction():
                _fish(c, ORG, "K-013", user, deleted_at="2026-11-26T00:00:00Z")


def _set_type(c, value):
    c.execute("RESET ROLE")
    c.execute("UPDATE iot.organizations SET business_type=%s WHERE organization_id=%s", (value, ORG))


def test_koi_fish_manage_hidden_for_aquaculture():
    with tx_database() as c:
        _set_type(c, "AQUACULTURE")
        manager, _ = add_member(c, "MANAGER")
        assert CODE not in as_member(c, manager).permissions()
        _set_type(c, "KOI")
        for role, expected in (("MANAGER", True), ("FARMER", True), ("TECHNICIAN", True), ("OBSERVER", False)):
            user, _ = add_member(c, role)
            assert (CODE in as_member(c, user).permissions()) is expected, role
        c.execute("RESET ROLE")
        roles = {
            r["role_code"]
            for r in c.execute("SELECT role_code FROM farm.role_default_items WHERE item_key='koi_fish'").fetchall()
        }
        assert roles == {"COMPANY_ADMIN", "MANAGER", "TECHNICIAN", "FARMER"}
        # 系统任务账号：新建时的显式拒绝清单含新码；已有的系统任务账号都补了拒绝
        body = c.execute(
            "SELECT prosrc FROM pg_proc WHERE oid=to_regprocedure('farm.ensure_runtime_task_actor(uuid)')"
        ).fetchone()["prosrc"]
        # 091 之后清单末尾还会再加 AI 识别两码，这里只核对 044 加的码在清单里
        assert "'koi.water.submit','koi.fish.manage'" in body
        missing = c.execute(
            "SELECT count(*) AS n FROM farm.runtime_task_actors t WHERE NOT EXISTS("
            "SELECT 1 FROM farm.member_permission_overrides o WHERE o.membership_id=t.membership_id "
            "AND o.permission_code=%s AND o.allowed=false)",
            (CODE,),
        ).fetchone()["n"]
        assert missing == 0


def _snapshot(c):
    versions = c.execute("SELECT role_code,version FROM farm.role_definitions ORDER BY role_code").fetchall()
    defaults = c.execute(
        "SELECT role_code FROM farm.role_default_items WHERE item_key='koi_fish' ORDER BY role_code"
    ).fetchall()
    denies = c.execute(
        "SELECT count(*) FROM farm.member_permission_overrides WHERE permission_code=%s", (CODE,)
    ).fetchone()
    return versions, defaults, denies


def test_rerun_is_noop():
    dsn = (ROOT / ".local/farm-dev/owner-dsn").read_text().strip()
    with psycopg.connect(dsn, autocommit=True) as c:
        before = _snapshot(c)
        c.execute(UP.read_text())
        assert _snapshot(c) == before
        assert c.execute("SELECT to_regclass('farm.koi_fish') IS NOT NULL").fetchone()[0]
