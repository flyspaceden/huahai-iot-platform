"""每塘最新 AI 分析表与读写函数（迁移 061）的库用例，只测主流程与权限。

只连本机专用测试库（.local/farm-dev/owner-dsn、runtime-dsn），没有就跳过。
模块开头先 DOWN、UP、UP（验证回退与可重复执行）；公司 / 基地 / 塘每个模块建一次（iot 公司不可删）。
用例按顺序依赖同一口塘的分析行：写入 → 成员可读 → 他司看不到 → 清除。"""

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

ROOT = Path(__file__).resolve().parents[2]
OWNER_DSN = ROOT / ".local/farm-dev/owner-dsn"
RUNTIME_DSN = ROOT / ".local/farm-dev/runtime-dsn"
UP = ROOT / "sql/baseline/next/061_pond_water_analysis.sql"
DOWN = ROOT / "sql/baseline/next/rollback/061_pond_water_analysis_down.sql"
PAYLOAD = {"status": "OK", "level": "LOW", "items": []}


@pytest.fixture(scope="module")
def database():
    if not OWNER_DSN.exists() or not RUNTIME_DSN.exists():
        pytest.skip("专用本地PostgreSQL未配置")
    owner, runtime = OWNER_DSN.read_text().strip(), RUNTIME_DSN.read_text().strip()
    for dsn in (owner, runtime):
        info = psycopg.conninfo.conninfo_to_dict(dsn)
        assert info["host"] == "127.0.0.1" and info["dbname"] == "huahai_farm_local_20261015"
    with psycopg.connect(owner, autocommit=True) as c:
        for path in (DOWN, UP, UP):
            c.execute(path.read_text(encoding="utf-8"))

    def connect(role="runtime"):
        return psycopg.connect(owner if role == "owner" else runtime, row_factory=dict_row)

    return connect


def _company(c, name):
    org = uuid4()
    c.execute("INSERT INTO iot.organizations(organization_id,name) VALUES(%s,%s)", (org, name))
    c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (org,))
    return org


def _station(c, org, name):
    station = uuid4()
    c.execute(
        "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type,province,city) "
        "VALUES(%s,%s,%s,%s,'AQUACULTURE','广东省','阳江市')",
        (station, org, "AIW-" + str(station), name),
    )
    c.execute(
        "UPDATE iot.stations SET status='ACTIVE',source_type='TEST_ONLY',data_truth='TEST_ONLY' "
        "WHERE station_id=%s",
        (station,),
    )
    c.execute(
        "INSERT INTO farm.site_settings(station_id,organization_id,business_timezone,farm_enabled_at) "
        "VALUES(%s,%s,'Asia/Shanghai',clock_timestamp())",
        (station, org),
    )
    group = uuid4()
    c.execute(
        "INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) "
        "VALUES(%s,%s,%s,'分析用例组')",
        (group, org, station),
    )
    return station, group


def _unit(c, org, station, group, name, unit_type="POND", status="ACTIVE"):
    unit = uuid4()
    c.execute(
        "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name,"
        "status) VALUES(%s,%s,%s,%s,%s,%s,%s)",
        (unit, org, station, group, unit_type, name, status),
    )
    return unit


@pytest.fixture(scope="module")
def world(database):
    tag = uuid4().hex[:6]
    with database("owner") as c:
        a = _company(c, "分析用例公司A-" + tag)
        b = _company(c, "分析用例公司B-" + tag)
        s1, g1 = _station(c, a, "分析用例基地S1-" + tag)
        s2, g2 = _station(c, b, "分析用例基地S2-" + tag)
        pond_a = _unit(c, a, s1, g1, "分析一号塘")
        coop_a = _unit(c, a, s1, g1, "分析鸡舍", unit_type="COOP")
        idle_a = _unit(c, a, s1, g1, "分析停用塘", status="INACTIVE")
        pond_b = _unit(c, b, s2, g2, "分析三号塘")
        members = {}
        for org in (a, b):
            member = uuid4()
            c.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'分析用例成员')",
                      (member,))
            c.execute(
                "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
                "VALUES(%s,%s,'FARMER','ALL_COMPANY')",
                (org, member),
            )
            members[org] = member
    return SimpleNamespace(database=database, company_a=a, company_b=b, pond_a=pond_a, coop_a=coop_a,
                           idle_a=idle_a, pond_b=pond_b, members=members)


class _Tx:
    def __init__(self, conn):
        self.conn = conn

    def execute(self, sql, params=None):
        return self.conn.execute(sql, params)

    def one(self, sql, params=None):
        return self.conn.execute(sql, params).fetchone()


@contextmanager
def _session(world, company, actor, role="runtime"):
    with world.database(role) as c:
        c.execute("SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true)",
                  (str(actor), str(company)))
        yield _Tx(c)


@contextmanager
def as_task_actor(world, company):
    with world.database() as c:
        actor = c.execute("SELECT farm.ensure_runtime_task_actor(%s) AS a", (company,)).fetchone()["a"]
        c.commit()
    assert actor is not None
    with _session(world, company, actor) as tx:
        yield tx


@contextmanager
def as_member(world, company):
    with _session(world, company, world.members[company]) as tx:
        yield tx


@contextmanager
def as_owner(world, company):
    with _session(world, company, world.members[company], role="owner") as tx:
        yield tx


def test_task_identity_stores_and_reads(world):
    with as_task_actor(world, world.company_a) as tx:
        units = tx.one("SELECT farm.pond_water_analysis_units() AS u")["u"]
        assert units == sorted(units, key=lambda u: u["unit_id"])
        ids = {u["unit_id"] for u in units}
        assert str(world.pond_a) in ids
        assert not ids & {str(world.coop_a), str(world.idle_a), str(world.pond_b)}
        tx.execute("SELECT farm.pond_water_analysis_store(%s,'OK',1,%s)", (world.pond_a, Jsonb(PAYLOAD)))
        tx.execute("SELECT farm.pond_water_analysis_store(%s,'NO_DATA',1,%s)",
                   (world.pond_a, Jsonb({"status": "NO_DATA"})))
        row = tx.one("SELECT farm.pond_water_analysis_read(%s) AS r", (world.pond_a,))["r"]
    assert row["status"] == "NO_DATA" and row["method_version"] == 1 and row["computed_at"]
    assert row["payload"] == {"status": "NO_DATA"}


def test_member_can_read_but_not_store(world):
    with as_member(world, world.company_a) as tx:
        row = tx.one("SELECT farm.pond_water_analysis_read(%s) AS r", (world.pond_a,))["r"]
        assert row["status"] == "NO_DATA"
        with pytest.raises(psycopg.Error, match="RUNTIME_TASK_IDENTITY_REQUIRED|SCOPE_FORBIDDEN"):
            tx.execute("SELECT farm.pond_water_analysis_store(%s,'OK',1,%s)", (world.pond_a, Jsonb(PAYLOAD)))


def test_owner_session_cannot_store(world):
    with as_owner(world, world.company_a) as tx, pytest.raises(
        psycopg.Error, match="RUNTIME_TASK_IDENTITY_REQUIRED"
    ):
        tx.execute("SELECT farm.pond_water_analysis_store(%s,'OK',1,%s)", (world.pond_a, Jsonb(PAYLOAD)))


def test_runtime_role_cannot_touch_table(world):
    with as_task_actor(world, world.company_a) as tx, pytest.raises(psycopg.errors.InsufficientPrivilege):
        tx.execute("SELECT count(*) FROM farm.pond_water_analysis")


def test_other_company_sees_nothing(world):
    with as_member(world, world.company_b) as tx:
        assert tx.one("SELECT farm.pond_water_analysis_read(%s) AS r", (world.pond_a,))["r"] is None
    with as_task_actor(world, world.company_b) as tx, pytest.raises(
        psycopg.Error, match="RESOURCE_NOT_FOUND"
    ):
        tx.execute("SELECT farm.pond_water_analysis_store(%s,'OK',1,%s)", (world.pond_a, Jsonb(PAYLOAD)))


def test_clear_removes_row(world):
    with as_task_actor(world, world.company_a) as tx:
        tx.execute("SELECT farm.pond_water_analysis_clear(%s)", (world.pond_a,))
        assert tx.one("SELECT farm.pond_water_analysis_read(%s) AS r", (world.pond_a,))["r"] is None
