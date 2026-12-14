"""锦鲤月度养殖报告 Task 1：迁移 102（月度报告表、文件用途）。

只连本机任务专用测试库（.local/farm-dev/owner-dsn、runtime-dsn）。属主连接执行迁移、清表、给别的公司插行；
运行账号在公司上下文里（farm.organization_id）验证行级安全、约束和授权。每个用例开始和结束都清空报告表。
只测主要约定。
"""

from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row

from huahai_iot_farm.local_fixture import LOCAL_IDS, seed_local_fixture

ROOT = Path(__file__).resolve().parents[2]
OWNER_DSN = ROOT / ".local/farm-dev/owner-dsn"
RUNTIME_DSN = ROOT / ".local/farm-dev/runtime-dsn"
UP = ROOT / "sql/baseline/next/102_koi_monthly_reports.sql"
ORG_A = LOCAL_IDS["organization_id"]
ORG_B = LOCAL_IDS["other_organization_id"]
QUEUE = "INSERT INTO farm.koi_monthly_reports(organization_id,month) VALUES(%s,%s)"


def _connect(path, row_factory=dict_row):
    if not path.exists():
        pytest.skip("未起本机专用测试库")
    dsn = path.read_text().strip()
    info = psycopg.conninfo.conninfo_to_dict(dsn)
    assert info["host"] == "127.0.0.1" and info["dbname"] == "huahai_farm_local_20261015"
    return psycopg.connect(dsn, autocommit=True, row_factory=row_factory)


def _clean(c):
    if c.execute("SELECT to_regclass('farm.koi_monthly_reports') IS NOT NULL AS ok").fetchone()["ok"]:
        c.execute("DELETE FROM farm.koi_monthly_reports")
    # 只删本用例账号上传的文件（同库其它任务的数据不动）
    c.execute(
        "DELETE FROM farm.media_assets WHERE uploaded_by IN "
        "(SELECT user_id FROM farm.business_users WHERE display_name='月报用例')"
    )


def _in_company(c, org, sql, params=()):
    """运行账号在某公司上下文里执行一条语句（事务内 set_config，走行级安全）。"""
    with c.transaction():
        c.execute("SELECT set_config('farm.organization_id',%s,true)", (str(org),))
        cur = c.execute(sql, params)
        return cur.fetchone() if cur.description else None


@pytest.fixture
def world():
    with _connect(OWNER_DSN, row_factory=psycopg.rows.tuple_row) as plain:
        seed_local_fixture(plain)  # 本地演练公司（可重复执行）
    with _connect(OWNER_DSN) as owner, _connect(RUNTIME_DSN) as runtime:
        if UP.exists():
            owner.execute(UP.read_text())
            owner.execute(UP.read_text())  # 可重复执行
        _clean(owner)
        user = owner.execute(
            "INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'月报用例') RETURNING user_id",
            (uuid4(),),
        ).fetchone()["user_id"]
        try:
            yield SimpleNamespace(owner=owner, runtime=runtime, user=user)
        finally:
            _clean(owner)


def test_runtime_can_queue_one_report_per_month(world):
    row = _in_company(
        world.runtime, ORG_A,
        "INSERT INTO farm.koi_monthly_reports(organization_id,month) VALUES(%s,'2026-11-01') "
        "RETURNING state, attempts, next_attempt_at IS NOT NULL AS has_next",
        (ORG_A,),
    )
    assert row == {"state": "QUEUED", "attempts": 0, "has_next": True}
    with pytest.raises(psycopg.errors.UniqueViolation):
        _in_company(world.runtime, ORG_A,
                    QUEUE, (ORG_A, "2026-11-01"))
    with pytest.raises(psycopg.errors.CheckViolation):
        _in_company(world.runtime, ORG_A,
                    QUEUE, (ORG_A, "2026-11-02"))
    # 运行账号不能在别的公司名下插
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        _in_company(world.runtime, ORG_A,
                    QUEUE, (ORG_B, "2026-10-01"))


def test_other_company_rows_invisible(world):
    world.owner.execute(
        "INSERT INTO farm.koi_monthly_reports(organization_id,month) VALUES(%s,'2026-11-01')", (ORG_B,)
    )
    _in_company(world.runtime, ORG_A,
                QUEUE, (ORG_A, "2026-11-01"))
    seen = _in_company(world.runtime, ORG_A, "SELECT count(*) AS n FROM farm.koi_monthly_reports")
    assert seen["n"] == 1
    updated = _in_company(
        world.runtime, ORG_A,
        "WITH u AS (UPDATE farm.koi_monthly_reports SET attempts=1 WHERE organization_id=%s RETURNING 1) "
        "SELECT count(*) AS n FROM u",
        (ORG_B,),
    )
    assert updated["n"] == 0


def test_state_shape_and_purpose(world):
    report = _in_company(
        world.runtime, ORG_A,
        QUEUE + " RETURNING report_id",
        (ORG_A, "2026-11-01"),
    )["report_id"]
    with pytest.raises(psycopg.errors.CheckViolation):
        _in_company(world.runtime, ORG_A,
                    "UPDATE farm.koi_monthly_reports SET state='READY', closing_keeping=1, pdf_sha256=%s, "
                    "payload='{}', generated_at=clock_timestamp() WHERE report_id=%s", ("0" * 64, report))
    with pytest.raises(psycopg.errors.CheckViolation):
        _in_company(world.runtime, ORG_A,
                    "UPDATE farm.koi_monthly_reports SET state='RUNNING', lease_until=clock_timestamp() "
                    "WHERE report_id=%s", (report,))
    with pytest.raises(psycopg.errors.CheckViolation):
        _in_company(world.runtime, ORG_A,
                    "UPDATE farm.koi_monthly_reports SET attempts=6 WHERE report_id=%s", (report,))

    for purpose in ("KOI_MONTHLY_REPORT", "AI_REPORT_COMPANY"):
        world.owner.execute(
            "INSERT INTO farm.media_assets(organization_id,uploaded_by,client_asset_id,sha256,content_type,"
            "byte_size,upload_state,upload_purpose) VALUES(%s,%s,%s,%s,'application/pdf',1000,'VERIFIED',%s)",
            (ORG_A, world.user, uuid4(), "0" * 64, purpose),
        )
    asset = world.owner.execute(
        "SELECT asset_id FROM farm.media_assets "
        "WHERE organization_id=%s AND upload_purpose='KOI_MONTHLY_REPORT'",
        (ORG_A,),
    ).fetchone()["asset_id"]
    # 形状齐全的 READY 能写进去（运行账号）
    _in_company(world.runtime, ORG_A,
                "UPDATE farm.koi_monthly_reports SET state='READY', closing_keeping=1, asset_id=%s, "
                "pdf_sha256=%s, payload='{}', generated_at=clock_timestamp() WHERE report_id=%s",
                (asset, "0" * 64, report))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        _in_company(world.runtime, ORG_A, "DELETE FROM farm.koi_monthly_reports")
