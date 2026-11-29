"""资料分类与归属层级（迁移 062）的库用例，只测主流程与权限 / 约束。

只连本机专用测试库（.local/farm-dev/owner-dsn、runtime-dsn），没有就跳过。
模块开头先 DOWN、UP、UP（验证回退与可重复执行）；公司 / 基地 / 塘每个模块建一次。"""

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
UP = ROOT / "sql/baseline/next/062_lab_document_category.sql"
DOWN = ROOT / "sql/baseline/next/rollback/062_lab_document_category_down.sql"
# 062 之前 farm.invalidate_quality_reports 的函数体指纹（122 迁移同样校验它）
ORIGINAL_TRIGGER_MD5 = "0c73a59e978e799983d026a2fca1c53e"


def _has_scoped_rows(c, exclude_org=None):
    """是否存在 062 回退会拒绝的资料（062 已装时才有这些列）。"""
    has_column = c.execute(
        "SELECT 1 FROM information_schema.columns WHERE table_schema='farm' AND table_name='lab_documents' "
        "AND column_name='scope_level'"
    ).fetchone()
    if not has_column:
        return False
    return c.execute(
        "SELECT 1 FROM farm.lab_documents WHERE (scope_level<>'UNIT' OR category<>'LAB_REPORT' "
        "OR valid_until IS NOT NULL) AND organization_id IS DISTINCT FROM %s LIMIT 1",
        (exclude_org,),
    ).fetchone() is not None


@pytest.fixture(scope="module")
def database():
    if not OWNER_DSN.exists() or not RUNTIME_DSN.exists():
        pytest.skip("专用本地PostgreSQL未配置")
    owner, runtime = OWNER_DSN.read_text().strip(), RUNTIME_DSN.read_text().strip()
    for dsn in (owner, runtime):
        info = psycopg.conninfo.conninfo_to_dict(dsn)
        assert info["host"] == "127.0.0.1" and info["dbname"] == "huahai_farm_local_20261015"
    with psycopg.connect(owner, autocommit=True) as c:
        # 库里若已有公司级 / 基地级资料（版本不可删），062 不能回退，只验证可重复执行
        for path in ((UP, UP) if _has_scoped_rows(c) else (DOWN, UP, UP)):
            c.execute(path.read_text(encoding="utf-8"))

    def connect(role="owner"):
        return psycopg.connect(owner if role == "owner" else runtime, row_factory=dict_row)

    return connect


@pytest.fixture(scope="module")
def world(database):
    tag = uuid4().hex[:6]
    with database() as c:
        org = uuid4()
        c.execute("INSERT INTO iot.organizations(organization_id,name) VALUES(%s,%s)", (org, "资料分类用例-" + tag))
        c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (org,))
        station = uuid4()
        c.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type,province,city) "
            "VALUES(%s,%s,%s,%s,'AQUACULTURE','广东省','阳江市')",
            (station, org, "LDC-" + str(station), "资料分类基地-" + tag),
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
            "INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) VALUES(%s,%s,%s,'资料组')",
            (group, org, station),
        )
        unit = uuid4()
        c.execute(
            "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name,status) "
            "VALUES(%s,%s,%s,%s,'POND','资料一号塘','ACTIVE')",
            (unit, org, station, group),
        )
        user = uuid4()
        c.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'资料用例成员')", (user,))
        asset = uuid4()
        c.execute(
            "INSERT INTO farm.media_assets(asset_id,organization_id,uploaded_by,client_asset_id,sha256,content_type,"
            "byte_size,upload_state,upload_purpose) VALUES(%s,%s,%s,%s,%s,'application/pdf',10,'VERIFIED','LAB_REPORT')",
            (asset, org, user, uuid4(), "0" * 64),
        )
    return SimpleNamespace(database=database, org=org, station=station, unit=unit, user=user, asset=asset)


def _doc(c, w, **cols):
    """插一条资料，返回 document_id；默认是 v2 旧形状（只填 unit_ids）。"""
    doc = uuid4()
    values = {"unit_ids": [w.unit], "model_version": 2, **cols}
    names = ",".join(values)
    marks = ",".join(["%s"] * len(values))
    c.execute(
        f"INSERT INTO farm.lab_documents(organization_id,document_id,title,current_version,status,created_by,{names}) "
        f"VALUES(%s,%s,'资料',1,'ACTIVE',%s,{marks})",
        (w.org, doc, w.user, *values.values()),
    )
    return doc


def test_062_columns_defaults_and_existing_rows(world):
    with world.database() as c:
        doc = _doc(c, world)
        row = c.execute(
            "SELECT category,scope_level,station_ids,valid_until FROM farm.lab_documents WHERE document_id=%s",
            (doc,),
        ).fetchone()
    assert row == {"category": "LAB_REPORT", "scope_level": "UNIT", "station_ids": [], "valid_until": None}


@pytest.mark.parametrize(
    "cols",
    [
        {"category": "QUALIFICATION", "scope_level": "COMPANY"},  # 公司级带了 unit_ids
        {"category": "QUALIFICATION", "scope_level": "STATION", "unit_ids": [], "station_ids": []},
        {"unit_ids": []},  # 塘级没有塘
        {"valid_until": "2027-01-01"},  # 检测报告不能填有效期
    ],
)
def test_062_scope_shape_rejects_mismatch(world, cols):
    with world.database() as c, pytest.raises(psycopg.errors.CheckViolation):
        _doc(c, world, **cols)


def test_062_company_and_station_rows_accepted(world):
    with world.database() as c:
        company = _doc(c, world, category="QUALIFICATION", scope_level="COMPANY", unit_ids=[],
                       valid_until="2027-06-30")
        station = _doc(c, world, category="OTHER", scope_level="STATION", unit_ids=[],
                       station_ids=[world.station])
        rows = c.execute(
            "SELECT document_id,scope_level FROM farm.lab_documents WHERE document_id=ANY(%s)",
            ([company, station],),
        ).fetchall()
        hit = c.execute(
            "SELECT count(*) AS n FROM farm.lab_documents WHERE station_ids @> ARRAY[%s]::uuid[]", (world.station,)
        ).fetchone()["n"]
        index = c.execute("SELECT to_regclass('farm.lab_document_station_ids') AS i").fetchone()["i"]
    assert {r["scope_level"] for r in rows} == {"COMPANY", "STATION"}
    assert hit >= 1 and index is not None


def test_062_non_lab_report_version_does_not_invalidate_reports(world):
    with world.database() as c:
        c.execute("SELECT set_config('farm.organization_id',%s,true),set_config('farm.actor_id',%s,true)",
                  (str(world.org), str(world.user)))
        report = c.execute(
            "INSERT INTO farm.quality_reports(organization_id,report_type,unit_id,unit_ids,title,date_from,date_to,"
            "time_from,time_to,time_zone,created_by) VALUES(%s,'POND_PERIOD',%s,%s,'用例报告','2026-01-01',"
            "'2026-01-02','2026-01-01T00:00+08','2026-01-03T00:00+08','Asia/Shanghai',%s) RETURNING report_id",
            (world.org, world.unit, [world.unit], world.user),
        ).fetchone()["report_id"]

        def generation():
            return c.execute("SELECT expected_generation AS g FROM farm.quality_reports WHERE report_id=%s",
                             (report,)).fetchone()["g"]

        def version(doc, payload):
            c.execute(
                "INSERT INTO farm.lab_document_versions(organization_id,document_id,version,asset_id,payload,"
                "created_by) VALUES(%s,%s,1,%s,%s,%s)",
                (world.org, doc, world.asset, Jsonb(payload), world.user),
            )

        before = generation()
        qualification = _doc(c, world, category="QUALIFICATION", scope_level="COMPANY", unit_ids=[])
        version(qualification, {"category": "QUALIFICATION", "samples": []})
        assert generation() == before
        report_doc = _doc(c, world)
        version(report_doc, {"samples": [{"unit_id": str(world.unit)}]})  # 旧版本不带 category
        assert generation() == before + 1
        # 检测报告改存为资质：v2 仍要让引用过它的报告失效
        c.execute(
            "INSERT INTO farm.lab_document_versions(organization_id,document_id,version,asset_id,payload,"
            "created_by) VALUES(%s,%s,2,%s,%s,%s)",
            (world.org, report_doc, world.asset, Jsonb({"category": "QUALIFICATION", "samples": []}), world.user),
        )
        assert generation() == before + 2
        c.rollback()


def test_062_down_restores_previous_shape(world):
    with world.database() as c:
        _doc(c, world, category="QUALIFICATION", scope_level="COMPANY", unit_ids=[])
        c.commit()
    with world.database() as c:
        c.autocommit = True
        with pytest.raises(psycopg.errors.RaiseException, match="不能回退 062"):
            c.execute(DOWN.read_text(encoding="utf-8"))
        c.execute("ROLLBACK")
        if _has_scoped_rows(c, exclude_org=world.org):
            pytest.skip("库里有其他用例留下的公司级 / 基地级资料，不能演练回退")
        c.execute("DELETE FROM farm.lab_documents WHERE organization_id=%s AND (scope_level<>'UNIT' "
                  "OR category<>'LAB_REPORT' OR valid_until IS NOT NULL)", (world.org,))
        c.execute(DOWN.read_text(encoding="utf-8"))
        cols = c.execute(
            "SELECT count(*) AS n FROM information_schema.columns WHERE table_schema='farm' "
            "AND table_name='lab_documents' AND column_name IN ('category','scope_level','station_ids','valid_until')"
        ).fetchone()["n"]
        fn = c.execute(
            "SELECT md5(prosrc) AS m,prosecdef,proconfig,pg_get_userbyid(proowner) AS owner FROM pg_proc "
            "WHERE oid='farm.invalidate_quality_reports()'::regprocedure"
        ).fetchone()
        with pytest.raises(psycopg.errors.CheckViolation):
            _doc(c, world, unit_ids=[])
        c.execute(UP.read_text(encoding="utf-8"))
    assert cols == 0
    assert fn == {"m": ORIGINAL_TRIGGER_MD5, "prosecdef": True, "proconfig": ["search_path=pg_catalog, pg_temp"],
                  "owner": "huahai_farm_iot_read_owner"}
