"""锦鲤识别 Task 1：迁移 093（放开 `koi` 品种，只给锦鲤公司）。

前提：本地专用测试库（.local/farm-dev/owner-dsn）。模块开始时 owner 自动提交连接依次执行
090（保证表存在，可重复执行）、093_down、093、093（验证可重复执行）。090 测试的夹具会把两个函数换回旧版，
所以这里自己再执行 093，不依赖执行顺序。每个数据用例在一个事务里建数据、结束回滚。
用 owner 把演练公司临时改成 KOI 公司（随事务回滚）。只测主要约定。"""

from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from test_kb_recognition_090_postgres import FALLBACK, PRIMARY, _asset, _fails, _images, _retry
from test_member_adjustments_postgres import DSN_FILE, ORG, add_member, as_member
from test_member_adjustments_postgres import database as tx_database

ROOT = Path(__file__).resolve().parents[2]
UP_090 = ROOT / "sql/baseline/next/090_kb_recognition.sql"
UP = ROOT / "sql/baseline/next/093_kb_recognition_koi.sql"
DOWN = ROOT / "sql/baseline/next/rollback/093_kb_recognition_koi_down.sql"
INVALID = "KB_RECOGNITION_SPECIES_INVALID"


@pytest.fixture(scope="module", autouse=True)
def migrated():
    if not DSN_FILE.exists():
        pytest.skip("未起本机专用测试库")
    dsn = DSN_FILE.read_text().strip()
    with psycopg.connect(dsn, autocommit=True) as c:
        assert c.info.dbname == "huahai_farm_local_20261015" and c.info.host == "127.0.0.1"
        c.execute(UP_090.read_text())
        c.execute(DOWN.read_text())
        c.execute(UP.read_text())
        c.execute(UP.read_text())


@pytest.fixture
def c():
    with tx_database() as connection:
        yield connection


def _set_type(c, business_type):
    c.execute("RESET ROLE")
    c.execute("UPDATE iot.organizations SET business_type=%s WHERE organization_id=%s", (business_type, ORG))


def _create(c, user, species):
    """与 090 测试的 _create 同形，品种可指定。"""
    assets = [_asset(c, user)]
    as_member(c, user)
    return c.execute(
        "SELECT farm.kb_recognition_create(%s,%s,NULL,'',%s,%s,%s,'h1') AS r",
        (uuid4(), species, PRIMARY, FALLBACK, _images(assets)),
    ).fetchone()["r"]


def _count(c, user, species):
    c.execute("RESET ROLE")
    return c.execute(
        "SELECT count(*) AS n FROM farm.kb_recognition_jobs WHERE created_by=%s AND species_key=%s",
        (user, species),
    ).fetchone()["n"]


def test_koi_create_only_in_koi_company(c):
    user, _ = add_member(c, "FARMER")
    _set_type(c, "AQUACULTURE")
    _fails(c, INVALID, lambda: _create(c, user, "koi"))
    assert _count(c, user, "koi") == 0
    _set_type(c, "KOI")
    job = _create(c, user, "koi")["job_id"]
    c.execute("RESET ROLE")
    row = c.execute("SELECT species_key FROM farm.kb_recognition_jobs WHERE job_id=%s", (job,)).fetchone()
    assert row["species_key"] == "koi"


def test_koi_retry_blocked_after_company_type_change(c):
    user, _ = add_member(c, "FARMER")
    _set_type(c, "KOI")
    koi_job = _create(c, user, "koi")["job_id"]
    fish_job = _create(c, user, "fish")["job_id"]
    _set_type(c, "AQUACULTURE")
    as_member(c, user)
    _fails(c, INVALID, lambda: _retry(c, "MINE", koi_job))
    assert _count(c, user, "koi") == 1
    as_member(c, user)
    retried = _retry(c, "MINE", fish_job)
    assert retried["replayed"] is False and _count(c, user, "fish") == 2


def test_species_check_constraint_single_and_lists_koi(c):
    rows = c.execute(
        "SELECT pg_get_constraintdef(oid) AS d FROM pg_constraint "
        "WHERE conrelid='farm.kb_recognition_jobs'::regclass AND contype='c' "
        "AND pg_get_constraintdef(oid) LIKE '%%species_key%%'"
    ).fetchall()
    assert len(rows) == 1 and "'koi'" in rows[0]["d"]


def test_down_refuses_when_koi_rows_exist(c):
    user, _ = add_member(c, "FARMER")
    _set_type(c, "KOI")
    job = _create(c, user, "koi")["job_id"]
    c.execute("RESET ROLE")
    with pytest.raises(psycopg.Error) as error, c.transaction():
        c.execute(DOWN.read_text())
    assert "锦鲤识别记录" in str(error.value)
    assert _count(c, user, "koi") == 1
    assert c.execute("SELECT 1 FROM farm.kb_recognition_jobs WHERE job_id=%s", (job,)).fetchone()
