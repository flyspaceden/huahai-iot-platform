"""农贸市场公开登记（迁移 060）与导出进程的库用例，只测主流程与权限。

只连本机专用测试库（.local/farm-dev/owner-dsn、runtime-dsn），没有就跳过。
公司 / 基地 / 塘每个模块建一次（iot 公司不可删）；登记行每个用例写入、结束删除。"""

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row

from huahai_iot_farm import market_export

ROOT = Path(__file__).resolve().parents[2]
OWNER_DSN = ROOT / ".local/farm-dev/owner-dsn"
RUNTIME_DSN = ROOT / ".local/farm-dev/runtime-dsn"
UP = ROOT / "sql/baseline/next/060_market_public_export.sql"
DOWN = ROOT / "sql/baseline/next/rollback/060_market_public_export_down.sql"
CODES = ("ta", "tb", "tz")


@pytest.fixture(scope="module")
def database():
    if not OWNER_DSN.exists() or not RUNTIME_DSN.exists():
        pytest.skip("专用本地PostgreSQL未配置")
    owner, runtime = OWNER_DSN.read_text().strip(), RUNTIME_DSN.read_text().strip()
    for dsn in (owner, runtime):
        info = psycopg.conninfo.conninfo_to_dict(dsn)
        assert info["host"] == "127.0.0.1" and info["dbname"] == "huahai_farm_local_20261015"

    def connect(role="runtime"):
        return psycopg.connect(owner if role == "owner" else runtime, row_factory=dict_row)

    return connect


def _company(c, name):
    org = uuid4()
    c.execute("INSERT INTO iot.organizations(organization_id,name) VALUES(%s,%s)", (org, name))
    c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (org,))
    return org


def _station(c, org, name, farm_enabled=True):
    station = uuid4()
    c.execute(
        "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type,province,city) "
        "VALUES(%s,%s,%s,%s,'AQUACULTURE','广东省','阳江市')",
        (station, org, "MKT-" + str(station), name),
    )
    c.execute(
        "UPDATE iot.stations SET status='ACTIVE',source_type='TEST_ONLY',data_truth='TEST_ONLY' "
        "WHERE station_id=%s",
        (station,),
    )
    if farm_enabled:
        c.execute(
            "INSERT INTO farm.site_settings(station_id,organization_id,business_timezone,farm_enabled_at) "
            "VALUES(%s,%s,'Asia/Shanghai',clock_timestamp())",
            (station, org),
        )
    group = uuid4()
    c.execute(
        "INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) "
        "VALUES(%s,%s,%s,'市场用例组')",
        (group, org, station),
    )
    return station, group


def _unit(c, org, station, group, name):
    unit = uuid4()
    c.execute(
        "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name,"
        "area_value,area_unit) VALUES(%s,%s,%s,%s,'POND',%s,5,'亩')",
        (unit, org, station, group, name),
    )
    return unit


@pytest.fixture(scope="module")
def companies(database):
    tag = uuid4().hex[:6]
    with database("owner") as c:
        a = _company(c, "市场用例公司A-" + tag)
        b = _company(c, "市场用例公司B-" + tag)
        cc = _company(c, "市场用例公司C-" + tag)
        s1, g1 = _station(c, a, "市场用例基地S1-" + tag)
        s1b, _ = _station(c, a, "市场用例基地S1b-" + tag)
        s2, g2 = _station(c, b, "市场用例基地S2-" + tag)
        s3, g3 = _station(c, cc, "市场用例基地S3-" + tag, farm_enabled=False)
        u1 = _unit(c, a, s1, g1, "现场一号塘")
        u2 = _unit(c, a, s1, g1, "现场二号塘")
        u4 = _unit(c, a, s1, g1, "现场四号塘")
        u3 = _unit(c, b, s2, g2, "现场三号塘")
        u5 = _unit(c, cc, s3, g3, "现场五号塘")
        member = uuid4()
        c.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'市场用例成员')",
                  (member,))
        c.execute(
            "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
            "VALUES(%s,%s,'FARMER','ALL_COMPANY')",
            (a, member),
        )
    return SimpleNamespace(
        company_a=a, company_b=b, company_c=cc, company_a_name="市场用例公司A-" + tag,
        station_s1=s1, station_s1b=s1b, station_s2=s2, station_s3=s3, station_s1_name="市场用例基地S1-" + tag,
        unit_u1=u1, unit_u2=u2, unit_u3=u3, unit_u4=u4, unit_u5=u5, member_a=member,
    )


def _clear(c):
    patterns = [code + "-%" for code in CODES]
    c.execute("DELETE FROM farm.market_public_ponds WHERE pond_code LIKE ANY(%s)", (patterns,))
    c.execute("DELETE FROM farm.market_public_bases WHERE base_code = ANY(%s)", (list(CODES),))


READING_INSERT = (
    "INSERT INTO farm.market_public_readings(organization_id,unit_id,reading_key,gateway_id,channel_id,"
    "metric_code,public_label,metric_name,unit,sort_order) "
)
BASE_INSERT = "INSERT INTO farm.market_public_bases(organization_id,station_id,base_code) "
POND_INSERT = (
    "INSERT INTO farm.market_public_ponds(organization_id,station_id,unit_id,pond_code,pond_name,"
    "enabled,registered_by) "
)


def _reading(c, org, unit, key, channel, metric, order):
    c.execute(
        READING_INSERT + "VALUES(%s,%s,%s,%s,%s,%s,%s,'溶解氧','mg/L',%s)",
        (org, unit, key, uuid4(), channel, metric, "溶解氧 · " + key, order),
    )


@pytest.fixture
def world(database, companies):
    w = companies
    with database("owner") as c:
        _clear(c)
        for org, station, code in (
            (w.company_a, w.station_s1, "ta"),
            (w.company_a, w.station_s1b, "tz"),
            (w.company_b, w.station_s2, "tb"),
        ):
            c.execute(BASE_INSERT + "VALUES(%s,%s,%s)", (org, station, code))
        for org, station, unit, code, enabled in (
            (w.company_a, w.station_s1, w.unit_u1, "ta-01", True),
            (w.company_a, w.station_s1, w.unit_u2, "ta-02", False),
            (w.company_a, w.station_s1b, w.unit_u4, "tz-01", True),  # 塘在 S1，却登记到 S1b 名下
            (w.company_b, w.station_s2, w.unit_u3, "tb-01", True),
        ):
            c.execute(POND_INSERT + "VALUES(%s,%s,%s,%s,%s,%s,'用例')",
                      (org, station, unit, code, "公开" + code, enabled))
        _reading(c, w.company_a, w.unit_u1, "r2", "c2", 41201, 2)
        _reading(c, w.company_a, w.unit_u1, "r1", "c1", 41206, 1)
        _reading(c, w.company_b, w.unit_u3, "r1", "c1", 41206, 1)
    yield w
    with database("owner") as c:
        _clear(c)


def task_actor(database, company):
    with database() as c:
        actor = c.execute("SELECT farm.ensure_runtime_task_actor(%s) AS a", (company,)).fetchone()["a"]
        c.commit()
    return actor


def as_task_actor(database, company, sql):
    actor = task_actor(database, company)
    assert actor is not None
    with database() as c:
        c.execute("SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true)",
                  (str(actor), str(company)))
        return c.execute(sql).fetchone()


def as_member(database, company, member, sql):
    with database() as c:
        c.execute("SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true)",
                  (str(member), str(company)))
        return c.execute(sql).fetchone()


def as_owner(database, sql):
    with database("owner") as c:
        return c.execute(sql).fetchone()


def test_registry_returns_only_enabled_ponds_of_own_company(database, world):
    data = as_task_actor(database, world.company_a, "SELECT farm.market_public_registry() AS r")["r"]
    assert data["company_name"] == world.company_a_name
    assert [b["code"] for b in data["bases"]] == ["ta"]
    assert [p["code"] for p in data["bases"][0]["ponds"]] == ["ta-01"]  # ta-02 已停用；tb-01 是别的公司
    assert data["bases"][0]["name"] == world.station_s1_name  # base_name 为空时用系统里的名字
    assert [r["key"] for r in data["bases"][0]["ponds"][0]["readings"]] == ["r1", "r2"]
    assert set(data["bases"][0]["ponds"][0]) == {
        "code", "name", "unit_id", "area_value", "area_unit", "readings"}
    assert set(data["bases"][0]["ponds"][0]["readings"][0]) == {
        "key", "label", "metric_name", "unit", "gateway_id", "channel_id", "metric_code"}


def test_registry_refused_for_ordinary_member_and_for_owner_session(database, world):
    with pytest.raises(psycopg.Error) as member:
        as_member(database, world.company_a, world.member_a, "SELECT farm.market_public_registry()")
    assert "SCOPE_FORBIDDEN" in str(member.value)
    with pytest.raises(psycopg.Error) as owner:
        as_owner(database, "SELECT farm.market_public_registry()")
    assert "RUNTIME_TASK_IDENTITY_REQUIRED" in str(owner.value)


def test_runtime_role_cannot_touch_registry_tables(database, world):
    for table in ("market_public_bases", "market_public_ponds", "market_public_readings"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            as_task_actor(database, world.company_a, f"SELECT count(*) FROM farm.{table}")


def test_constraints_reject_bad_codes(database, world):
    w = world
    bad = [
        (POND_INSERT + "VALUES(%s,%s,%s,'TA_01','x',true,'用例')",
         (w.company_a, w.station_s1, w.unit_u2), psycopg.errors.CheckViolation),
        (BASE_INSERT + "VALUES(%s,%s,'T A')", (w.company_b, w.station_s1), psycopg.errors.CheckViolation),
        (READING_INSERT + "VALUES(%s,%s,'do',%s,'c9',41206,'x','x','',1)",
         (w.company_a, w.unit_u1, uuid4()), psycopg.errors.CheckViolation),
        (READING_INSERT + "SELECT organization_id,unit_id,'r9',gateway_id,channel_id,metric_code,"
         "'x','x','',9 FROM farm.market_public_readings WHERE unit_id=%s AND reading_key='r1'",
         (w.unit_u1,), psycopg.errors.UniqueViolation),
        (READING_INSERT + "VALUES(%s,%s,'r8',%s,'c8',41206,%s,'x','',1)",
         (w.company_a, w.unit_u1, uuid4(), "字" * 41), psycopg.errors.CheckViolation),
    ]
    with database("owner") as c:
        for sql, params, error in bad:
            with pytest.raises(error), c.transaction():
                c.execute(sql, params)


def test_pond_registered_under_wrong_base_is_not_returned(database, world):
    data = as_task_actor(database, world.company_a, "SELECT farm.market_public_registry() AS r")["r"]
    codes = [p["code"] for b in data["bases"] for p in b["ponds"]]
    assert "tz-01" not in codes and "tz" not in [b["code"] for b in data["bases"]]


def test_rollback_and_reapply(database):
    owner = OWNER_DSN.read_text().strip()
    with psycopg.connect(owner, autocommit=True) as c:
        for path in (DOWN, UP, UP):
            c.execute(path.read_text(encoding="utf-8"))
        names = c.execute(
            "SELECT count(*) FROM pg_class WHERE oid IN (to_regclass('farm.market_public_bases'),"
            "to_regclass('farm.market_public_ponds'),to_regclass('farm.market_public_readings'))"
        ).fetchone()[0]
        function = c.execute("SELECT to_regprocedure('farm.market_public_registry()')").fetchone()[0]
        assert names == 3 and function


# ---------------------------------------------------------------- 一轮导出（系统任务身份）

NOW = datetime(2026, 11, 26, 6, 35, 0, tzinfo=UTC)


def service(database, tmp_path):
    from huahai_iot_farm.repository import PostgresFarmRepository
    from huahai_iot_farm.service import FarmService

    return FarmService(PostgresFarmRepository(database), private_storage_root=tmp_path,
                       load_alert_provider_from_environment=False, load_alert_channels_from_environment=False)


def test_export_once_writes_only_registered_pond_with_empty_readings(database, world, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    result = market_export.export_once(service(database, tmp_path), str(world.company_a), out, now=NOW)
    assert result["processed"] is True and result["ponds"] == 1 and result["failed_series"] == 0
    index = json.loads((out / "index.json").read_text(encoding="utf-8"))
    assert [p["code"] for b in index["bases"] for p in b["ponds"]] == ["ta-01"]
    # 本机库里这口塘没有读数：出空读数而不是报错
    readings = index["bases"][0]["ponds"][0]["readings"]
    assert len(readings) == 2 and all(r["value"] is None and r["observed_at"] is None for r in readings)
    assert "analysis" not in index["bases"][0]["ponds"][0]  # 系统任务身份读得到分析表，但这口塘没有分析行
    pond = json.loads((out / "pond-ta-01.json").read_text(encoding="utf-8"))
    assert pond["series"] == {"24h": [], "7d": [], "30d": []}
    text = (out / "index.json").read_text(encoding="utf-8")
    for secret in (world.unit_u1, world.unit_u2, world.unit_u3, world.unit_u4, "tb-01", "现场"):
        assert str(secret) not in text
    assert sorted(p.name for p in out.iterdir()) == ["index.json", "pond-ta-01.json"]


def test_export_once_carries_analysis_written_by_task_identity(database, world, tmp_path, caplog):
    import logging

    from huahai_iot_farm import water_analysis_model as model
    from psycopg.types.json import Jsonb

    fix = json.loads((ROOT / "tests/farm/fixtures/water_analysis_yx_10min.json").read_text())
    at = 1795590000000  # 测试1塘 11-25 15:00 北京，模型给出 OK / LOW

    def latest(name):
        points = [p for p in fix[name] if at - model.FRESH_MS <= p[0] <= at]
        return (points[-1][1], points[-1][0]) if points else None

    series = {k: [tuple(p) for p in fix[k] if at - model.HISTORY_MS <= p[0] <= at] for k in ("do", "temp", "ph")}
    payload = model.analyse(at, {k: latest(k) for k in ("temp", "ph", "do", "sal")}, series,
                            ("tan", "no2", "nh3", "tan_limit"))
    assert payload["status"] == "OK"
    actor = task_actor(database, world.company_a)
    with database() as c:
        c.execute("SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true)",
                  (str(actor), str(world.company_a)))
        c.execute("SELECT farm.pond_water_analysis_store(%s::uuid, 'OK', 1, %s::jsonb)",
                  (world.unit_u1, Jsonb(payload)))
    try:
        out = tmp_path / "out"
        out.mkdir()
        caplog.set_level(logging.WARNING)
        result = market_export.export_once(service(database, tmp_path), str(world.company_a), out,
                                           now=datetime.now(UTC))  # computed_at 是库里的真实时间
        assert result["processed"] is True
        pond = json.loads((out / "index.json").read_text(encoding="utf-8"))["bases"][0]["ponds"][0]
        assert pond["analysis"]["status"] == "OK"
        assert [i["key"] for i in pond["analysis"]["items"]] == ["tan", "no2"]
        assert "AI 分析读取失败" not in caplog.text
    finally:
        with database("owner") as c:
            c.execute("DELETE FROM farm.pond_water_analysis WHERE unit_id=%s", (world.unit_u1,))


def test_export_once_for_company_without_task_identity(database, world, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    result = market_export.export_once(service(database, tmp_path), str(world.company_c), out, now=NOW)
    assert result == {"processed": False, "state": "SCOPE_UNAVAILABLE"}
    assert list(out.iterdir()) == []
