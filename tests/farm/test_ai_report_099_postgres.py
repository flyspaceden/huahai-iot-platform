"""地块底座第 2 期（SQL 099）：AI 分析报告的范围放开到地块，取数上下文给出单元类型和地块档案（作物名连表取）。
只测主流程：塘口和地块都进 context、只有地块的基地也能出报告、回退后又只认塘口。
前提：本地专用测试库（执行到 next/077 并已提交 090–093，或更晚）。每个用例在一个事务内补上还没执行的 094、095、097，
再执行 099（去掉 BEGIN/COMMIT），造数，结束整体回滚，不把 099 提交进库。"""

from datetime import date, timedelta
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from test_insurers_070_postgres import DSN_FILE, ROOT, _company, _strip

NEXT = ROOT / "sql/baseline/next"
TODAY = date.today()
START, END = TODAY - timedelta(days=70), TODAY - timedelta(days=41)  # 已结束的一期
# 库里还没有这一步时才执行（本地库可能停在 093，也可能已执行到 098）
NEEDED = (
    ("SELECT to_regclass('farm.ai_report_jobs')", "094_ai_report_core.sql"),
    ("SELECT to_regprocedure('farm.ai_report_claim()')", "095_ai_report_worker.sql"),
    ("SELECT to_regclass('farm.field_profiles')", "097_field_device_context.sql"),
)


def run_migration(c, name):
    c.execute(_strip((NEXT / name).read_text()))


@pytest.fixture
def tx():
    if not DSN_FILE.exists():
        pytest.skip("专用本地PostgreSQL未配置")
    with psycopg.connect(DSN_FILE.read_text().strip()) as c:
        assert c.info.dbname == "huahai_farm_local_20261015" and c.info.host == "127.0.0.1"
        try:
            for probe, name in NEEDED:
                if c.execute(probe).fetchone()[0] is None:
                    run_migration(c, name)
            run_migration(c, "099_ai_report_fields.sql")
            yield c
        finally:
            c.rollback()


def call(c, fn, *args):
    """以运行账号、这家公司的任务身份调用（照 test_ai_report_095_postgres 的 _call）。"""
    c.execute("SET LOCAL ROLE huahai_farm_runtime")
    c.execute("SELECT set_config('farm.organization_id',%s,true)", (c.org,))
    try:
        return c.execute(f"SELECT {fn}({','.join(['%s'] * len(args))})", args).fetchone()[0]
    finally:
        c.execute("RESET ROLE")
        c.execute("SELECT set_config('farm.organization_id','',true)")


def reportable_grant(c, *, ponds=1):
    """一家水产养殖公司（ponds 口塘）、一家保险公司和按整个基地授权、填了保险期、开了 DOCUMENTS 的授权。"""
    farm = _company(c, "报告地块养殖", units=ponds)
    c.org = farm.org
    insurer = c.execute(
        "INSERT INTO farm.insurers(name) VALUES(%s) RETURNING insurer_id", ("地块报告保险" + uuid4().hex[:6],)
    ).fetchone()[0]
    grant = c.execute(
        "INSERT INTO farm.insurer_grants(insurer_id,organization_id,scope_mode,categories,valid_from,"
        "valid_until,insured_from,insured_until) VALUES(%s,%s,'STATIONS',"
        "ARRAY['PROFILE','READINGS','DOCUMENTS','WEATHER'],"
        "(%s::date)::timestamp AT TIME ZONE 'Asia/Shanghai',"
        "(%s::date)::timestamp AT TIME ZONE 'Asia/Shanghai',%s,%s) RETURNING grant_id",
        (insurer, farm.org, START, START + timedelta(days=365), START, START + timedelta(days=364)),
    ).fetchone()[0]
    c.execute(
        "INSERT INTO farm.insurer_grant_stations(grant_id,station_id) VALUES(%s,%s)", (grant, farm.station)
    )
    g = SimpleNamespace(grant=str(grant), org=farm.org)
    return g, farm.station, (farm.units[0] if farm.units else None)


def add_field(c, g, station, *, crop_code, texture="LOAM", capacity="32.0", name="荔枝一区"):
    group = c.execute(
        "SELECT group_id FROM farm.management_groups WHERE station_id=%s LIMIT 1", (station,)
    ).fetchone()[0]
    unit = c.execute(
        "INSERT INTO farm.production_units(organization_id,station_id,group_id,unit_type,name) "
        "VALUES(%s,%s,%s,'FIELD',%s) RETURNING unit_id",
        (g.org, station, group, name),
    ).fetchone()[0]
    person = c.execute(
        "INSERT INTO farm.business_users(display_name) VALUES('地块报告测试人') RETURNING user_id"
    ).fetchone()[0]
    c.execute(
        "INSERT INTO farm.field_profiles(organization_id,unit_id,crop_code,soil_texture,field_capacity_pct,"
        "updated_by) VALUES(%s,%s,%s,%s,%s,%s)",
        (g.org, unit, crop_code, texture, capacity, person),
    )
    return str(unit)


def claimed_job(c, g, station):
    assert call(c, "farm.ai_report_enqueue", g.grant, station, "MONTH", 1, START, END) is not None
    job = call(c, "farm.ai_report_claim")
    assert job is not None
    return job


def test_context_lists_fields_with_crop(tx):
    g, station, pond = reportable_grant(tx)
    field = add_field(tx, g, station, crop_code="lychee")
    job = claimed_job(tx, g, station)
    units = call(tx, "farm.ai_report_context", job["job_id"], job["lease_token"])["units"]
    assert {(u["unit_type"], u["crop_code"]) for u in units} == {("POND", None), ("FIELD", "lychee")}
    by_id = {u["unit_id"]: u for u in units}
    assert by_id[field]["crop_name"] == "荔枝" and by_id[field]["soil_texture"] == "LOAM"
    assert by_id[field]["field_capacity_pct"] == "32.00"
    assert {k: by_id[pond][k] for k in ("crop_name", "soil_texture", "field_capacity_pct")} == dict.fromkeys(
        ("crop_name", "soil_texture", "field_capacity_pct")
    )
    # 地块的读数也能经报告的读数函数取（范围跟着 context 走，不报 RESOURCE_NOT_FOUND）
    left = tx.execute(
        "SELECT (extract(epoch FROM (%s::date)::timestamp AT TIME ZONE 'Asia/Shanghai')*1000)::bigint",
        (START,),
    ).fetchone()[0]
    tx.execute("SET LOCAL ROLE huahai_farm_runtime")
    tx.execute("SELECT set_config('farm.organization_id',%s,true)", (g.org,))
    rows = tx.execute(
        "SELECT count(*) FROM farm.ai_report_channel_rows(%s,%s,%s,%s,%s)",
        (job["job_id"], job["lease_token"], field, left, left + 86_400_000),
    ).fetchone()[0]
    tx.execute("RESET ROLE")
    assert rows == 0


def test_field_only_base_is_reportable_and_rollback_restores_ponds_only(tx):
    g, station, _ = reportable_grant(tx, ponds=0)
    add_field(tx, g, station, crop_code="agarwood", texture=None, capacity=None, name="沉香一区")
    grants = call(tx, "farm.ai_report_grants")
    assert [x["station_ids"] for x in grants if x["grant_id"] == g.grant] == [[station]]
    job = claimed_job(tx, g, station)
    [unit] = call(tx, "farm.ai_report_context", job["job_id"], job["lease_token"])["units"]
    assert (unit["unit_type"], unit["crop_name"], unit["soil_texture"]) == ("FIELD", "沉香", None)
    run_migration(tx, "rollback/099_ai_report_fields_down.sql")
    assert [x for x in call(tx, "farm.ai_report_grants") if x["grant_id"] == g.grant] == []
    with pytest.raises(psycopg.Error, match="RESOURCE_NOT_FOUND"), tx.transaction():
        tx.execute("SET LOCAL ROLE huahai_farm_runtime")
        tx.execute("SELECT set_config('farm.organization_id',%s,true)", (g.org,))
        tx.execute("SELECT farm.ai_report_context(%s,%s)", (job["job_id"], job["lease_token"]))
