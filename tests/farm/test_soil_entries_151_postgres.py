"""SQL 151：直接填写的土壤化验值 farm.soil_nutrient_entries 和修改记录 farm.soil_nutrient_entry_events。
只测主流程与权限安全：只能挂地块、别家公司读不到、运行账号删不了也改不了记录、有数据时拒绝回退、可重复执行。
前提：本地专用测试库（已执行到 next/150）。
每个用例在一个事务内执行 151（去掉 BEGIN/COMMIT），造数，结束整体回滚。"""

from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_insurers_070_postgres import DSN_FILE, ROOT, _company, _strip

NEXT = ROOT / "sql/baseline/next"
UP, DOWN = "151_soil_nutrient_entries.sql", "rollback/151_soil_nutrient_entries_down.sql"


def run_migration(c, name):
    c.execute("DROP TABLE IF EXISTS pg_temp._m151_contract")  # 同一事务里再跑一次时先清掉核对用的临时表
    c.execute(_strip((NEXT / name).read_text()))


@pytest.fixture
def tx():
    assert DSN_FILE.exists(), "专用本地PostgreSQL未配置"
    with psycopg.connect(DSN_FILE.read_text().strip()) as c:
        assert c.info.dbname == "huahai_farm_local_20261015" and c.info.host == "127.0.0.1"
        try:
            if c.execute("SELECT to_regclass('farm.soil_nutrient_entries')").fetchone()[0]:
                # 库里已执行过 151、可能留着别的用例的数据：本事务内清空，结束回滚
                c.execute("TRUNCATE farm.soil_nutrient_entries, farm.soil_nutrient_entry_events")
            farm = _company(c, "示例化验公司", units=0)
            c.org, c.station = farm.org, farm.station
            c.person = c.execute(
                "INSERT INTO farm.business_users(display_name) VALUES('示例填写人') RETURNING user_id"
            ).fetchone()[0]
            run_migration(c, UP)
            yield c
        finally:
            c.rollback()


def make_unit(c, unit_type):
    group = c.execute(
        "SELECT group_id FROM farm.management_groups WHERE station_id=%s LIMIT 1", (c.station,)
    ).fetchone()[0]
    return c.execute(
        "INSERT INTO farm.production_units(organization_id,station_id,group_id,unit_type,name) "
        "VALUES(%s,%s,%s,%s,%s) RETURNING unit_id",
        (c.org, c.station, group, unit_type, "示例" + uuid4().hex[:6]),
    ).fetchone()[0]


def insert_entry(c, unit, *, n="96", day="2026-12-18"):
    with c.transaction():
        entry = c.execute(
            "INSERT INTO farm.soil_nutrient_entries(organization_id,unit_id,sampled_on,n_value,created_by,"
            "updated_by) VALUES(%s,%s,%s,%s,%s,%s) RETURNING entry_id",
            (c.org, unit, day, n, c.person, c.person),
        ).fetchone()[0]
        c.execute(
            "INSERT INTO farm.soil_nutrient_entry_events(entry_id,version,organization_id,after_value,actor) "
            "VALUES(%s,1,%s,%s,%s)",
            (entry, c.org, Jsonb({"n_value": n}), c.person),
        )
    return entry


def as_company(c, org):
    c.execute("SET LOCAL ROLE huahai_farm_runtime")
    c.execute("SELECT set_config('farm.organization_id',%s,true)", (str(org),))


def counts(c):
    return tuple(
        c.execute(f"SELECT count(*) FROM farm.{table}").fetchone()[0]
        for table in ("soil_nutrient_entries", "soil_nutrient_entry_events")
    )


def test_only_fields_and_value_limits(tx):
    field = make_unit(tx, "FIELD")
    insert_entry(tx, field)
    with pytest.raises(psycopg.errors.CheckViolation, match="SOIL_ENTRY_UNIT_NOT_FIELD"):
        insert_entry(tx, make_unit(tx, "POND"))
    for bad in ({"n": None}, {"n": "0"}, {"n": "10000.01"}, {"day": "1999-12-31"}):
        with pytest.raises(psycopg.errors.CheckViolation):
            insert_entry(tx, field, **bad)


def test_company_boundary_and_runtime_cannot_delete_or_rewrite(tx):
    insert_entry(tx, make_unit(tx, "FIELD"))
    other = _company(tx, "示例别家公司", units=0).org
    as_company(tx, tx.org)
    assert counts(tx) == (1, 1)
    for sql in (
        "DELETE FROM farm.soil_nutrient_entries",
        "UPDATE farm.soil_nutrient_entries SET created_by=created_by",
        "DELETE FROM farm.soil_nutrient_entry_events",
        "UPDATE farm.soil_nutrient_entry_events SET after_value='{}'",
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), tx.transaction():
            tx.execute(sql)
    tx.execute("RESET ROLE")
    as_company(tx, other)
    assert counts(tx) == (0, 0)


def test_rerun_keeps_data_and_rollback_refuses_until_empty(tx):
    insert_entry(tx, make_unit(tx, "FIELD"))
    run_migration(tx, UP)
    assert counts(tx) == (1, 1)
    with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState), tx.transaction():
        run_migration(tx, DOWN)
    tx.execute("TRUNCATE farm.soil_nutrient_entries, farm.soil_nutrient_entry_events")
    run_migration(tx, DOWN)
    run_migration(tx, DOWN)
    assert tx.execute("SELECT to_regclass('farm.soil_nutrient_entries')").fetchone()[0] is None
