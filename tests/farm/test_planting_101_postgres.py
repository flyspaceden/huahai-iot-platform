"""第 4 期（SQL 101）：种植记录表 farm.planting_records。
只测主流程与权限安全：只能挂地块、用料两项只给施肥/打药、照片最多 9 张、别家公司读不到、有数据时拒绝回退。
前提：本地专用测试库（已执行到 next/099）。每个用例在一个事务内执行 101（去掉 BEGIN/COMMIT），造数，结束整体回滚。"""

from uuid import uuid4

import psycopg
import pytest
from test_insurers_070_postgres import DSN_FILE, ROOT, _company, _strip

NEXT = ROOT / "sql/baseline/next"


def run_migration(c, name):
    c.execute(_strip((NEXT / name).read_text()))


@pytest.fixture
def tx():
    if not DSN_FILE.exists():
        pytest.skip("专用本地PostgreSQL未配置")
    with psycopg.connect(DSN_FILE.read_text().strip()) as c:
        assert c.info.dbname == "huahai_farm_local_20261015" and c.info.host == "127.0.0.1"
        try:
            farm = _company(c, "种植记录测试", units=0)
            c.org, c.station = farm.org, farm.station
            c.person = c.execute(
                "INSERT INTO farm.business_users(display_name) VALUES('种植记录测试人') RETURNING user_id"
            ).fetchone()[0]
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
        (c.org, c.station, group, unit_type, unit_type + uuid4().hex[:6]),
    ).fetchone()[0]


def insert_planting(c, unit, *, record_type, material_name=None, material_amount=None, photo_ids=()):
    # 用保存点包住：失败只回到这里，不废掉整个测试事务
    with c.transaction():
        return c.execute(
            "INSERT INTO farm.planting_records(organization_id,station_id,unit_id,record_type,occurred_at,"
            "material_name,material_amount,photo_ids,client_command_id,created_by) "
            "VALUES(%s,%s,%s,%s,clock_timestamp(),%s,%s,%s::uuid[],%s,%s) RETURNING record_id",
            (c.org, c.station, unit, record_type, material_name, material_amount,
             [str(p) for p in photo_ids], uuid4(), c.person),
        ).fetchone()[0]


def other_org(c):
    return _company(c, "种植记录别家", units=0).org


def as_company(c, org):
    c.execute("SET LOCAL ROLE huahai_farm_runtime")
    c.execute("SELECT set_config('farm.organization_id',%s,true)", (str(org),))


def test_planting_record_only_for_fields_and_material_only_for_fertilize_or_spray(tx):
    run_migration(tx, "101_planting_records.sql")
    field, pond = make_unit(tx, "FIELD"), make_unit(tx, "POND")
    insert_planting(tx, field, record_type="FERTILIZE", material_name="复合肥", material_amount="25 公斤")
    with pytest.raises(psycopg.Error):
        insert_planting(tx, pond, record_type="PATROL")
    with pytest.raises(psycopg.errors.CheckViolation):
        insert_planting(tx, field, record_type="PATROL", material_name="复合肥")
    with pytest.raises(psycopg.errors.CheckViolation):
        insert_planting(tx, field, record_type="PATROL", photo_ids=[uuid4() for _ in range(10)])


def test_other_company_cannot_read(tx):
    run_migration(tx, "101_planting_records.sql")
    insert_planting(tx, make_unit(tx, "FIELD"), record_type="IRRIGATE")
    as_company(tx, tx.org)
    assert tx.execute("SELECT count(*) FROM farm.planting_records").fetchone()[0] == 1
    tx.execute("RESET ROLE")
    as_company(tx, other_org(tx))
    assert tx.execute("SELECT count(*) FROM farm.planting_records").fetchone()[0] == 0


def test_rollback_refuses_when_rows_exist(tx):
    run_migration(tx, "101_planting_records.sql")
    insert_planting(tx, make_unit(tx, "FIELD"), record_type="HARVEST")
    with pytest.raises(psycopg.Error):
        run_migration(tx, "rollback/101_planting_records_down.sql")
