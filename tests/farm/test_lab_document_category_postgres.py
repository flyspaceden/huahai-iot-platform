"""资料分类与归属层级（迁移 062）的库用例，只测主流程与权限 / 约束。

只连本机专用测试库（.local/farm-dev/owner-dsn、runtime-dsn），没有就跳过。
模块开头先 DOWN、UP、UP（验证回退与可重复执行）；公司 / 基地 / 塘每个模块建一次。"""

from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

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


# ---------- Task 4：公司 / 基地 / 塘三层可见 ----------


@pytest.fixture(scope="module")
def levels(database, tmp_path_factory):
    """公司 A：基地 S1（塘 P1、P2）、S2（塘 P3）；公司 B：一基地一塘。
    成员：A 公司负责人、只有 P1 的成员；B 公司负责人。每层各一份资料（直接写库）。"""
    import hashlib
    import io

    from PIL import Image

    from huahai_iot_farm.repository import PostgresFarmRepository

    tag = uuid4().hex[:6]
    storage = tmp_path_factory.mktemp("lab-levels")
    ids = SimpleNamespace(storage=storage)

    def station(c, org, name):
        sid = uuid4()
        c.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type,province,city) "
            "VALUES(%s,%s,%s,%s,'AQUACULTURE','广东省','阳江市')",
            (sid, org, "LDL-" + str(sid), name + tag),
        )
        group = uuid4()
        c.execute("INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) "
                  "VALUES(%s,%s,%s,'资料组')", (group, org, sid))
        return sid, group

    def pond(c, org, sid, group, name):
        uid = uuid4()
        c.execute(
            "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name,status) "
            "VALUES(%s,%s,%s,%s,'POND',%s,'ACTIVE')",
            (uid, org, sid, group, name),
        )
        return uid

    def member(c, org, role, mode, owner_flag):
        user = uuid4()
        c.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,%s)", (user, role + tag))
        membership = c.execute(
            "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
            "VALUES(%s,%s,%s,%s) RETURNING membership_id",
            (org, user, role, mode),
        ).fetchone()["membership_id"]
        if owner_flag:
            c.execute("INSERT INTO farm.wechat_identities(user_id,appid,openid) VALUES(%s,'wx-lab-levels',%s)",
                      (user, "openid-" + user.hex))
            c.execute(
                "INSERT INTO farm.company_permission_owners(organization_id,user_id,membership_id,state,version,"
                "appointed_by) VALUES(%s,%s,%s,'ACTIVE',1,%s)",
                (org, user, membership, user),
            )
        return user, membership

    def asset(c, org, user, raw=b"x" * 10, content_type="application/pdf"):
        aid = uuid4()
        c.execute(
            "INSERT INTO farm.media_assets(asset_id,organization_id,uploaded_by,client_asset_id,sha256,content_type,"
            "byte_size,upload_state,upload_purpose) VALUES(%s,%s,%s,%s,%s,%s,%s,'VERIFIED','LAB_REPORT')",
            (aid, org, user, uuid4(), hashlib.sha256(raw).hexdigest(), content_type, len(raw)),
        )
        return aid

    def doc(c, org, user, category, scope, *, stations=(), units=()):
        did, aid = uuid4(), asset(c, org, user)
        c.execute(
            "INSERT INTO farm.lab_documents(organization_id,document_id,title,current_version,status,created_by,"
            "model_version,category,scope_level,station_ids,unit_ids) "
            "VALUES(%s,%s,%s,1,'ACTIVE',%s,2,%s,%s,%s,%s)",
            (org, did, f"{category}-{scope}", user, category, scope, list(stations), list(units)),
        )
        payload = {"schema_version": 2, "document_id": str(did), "title": f"{category}-{scope}",
                   "filename": "a.pdf", "status": "ACTIVE", "category": category, "scope_level": scope,
                   "station_ids": [str(x) for x in stations], "unit_ids": [str(x) for x in units],
                   "samples": [], "source": {"generation": str(uuid4()), "asset_id": str(aid)}}
        c.execute(
            "INSERT INTO farm.lab_document_versions(organization_id,document_id,version,asset_id,payload,created_by) "
            "VALUES(%s,%s,1,%s,%s,%s)",
            (org, did, aid, Jsonb(payload), user),
        )
        return did, aid

    with database() as c:
        for key in ("a", "b"):
            org = uuid4()
            c.execute("INSERT INTO iot.organizations(organization_id,name) VALUES(%s,%s)",
                      (org, f"三层资料{key}-" + tag))
            c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (org,))
            setattr(ids, "org_" + key, org)
        a, b = ids.org_a, ids.org_b
        ids.s1, ids.g1 = station(c, a, "一号基地")
        ids.s2, ids.g2 = station(c, a, "二号基地")
        ids.p1 = pond(c, a, ids.s1, ids.g1, "P1")
        ids.p2 = pond(c, a, ids.s1, ids.g1, "P2")
        ids.p3 = pond(c, a, ids.s2, ids.g2, "P3")
        sb, gb = station(c, b, "别家基地")
        ids.pb = pond(c, b, sb, gb, "PB")
        ids.owner_a, _ = member(c, a, "COMPANY_ADMIN", "ALL_COMPANY", True)
        ids.reader, reader_member = member(c, a, "FARMER", "SCOPED", False)
        c.execute("INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
                  "VALUES(%s,%s,%s,%s)", (a, reader_member, ids.p1, ids.owner_a))
        ids.owner_b, _ = member(c, b, "COMPANY_ADMIN", "ALL_COMPANY", True)
        u = ids.owner_a
        ids.company, ids.company_asset = doc(c, a, u, "QUALIFICATION", "COMPANY")
        ids.station1, _ = doc(c, a, u, "QUALIFICATION", "STATION", stations=[ids.s1])
        ids.station2, ids.station2_asset = doc(c, a, u, "OTHER", "STATION", stations=[ids.s2])
        ids.pond1, _ = doc(c, a, u, "LAB_REPORT", "UNIT", units=[ids.p1])
        ids.pond1_qual, _ = doc(c, a, u, "QUALIFICATION", "UNIT", units=[ids.p1])
        ids.pond2, _ = doc(c, a, u, "LAB_REPORT", "UNIT", units=[ids.p2])
        ids.pond3, _ = doc(c, a, u, "LAB_REPORT", "UNIT", units=[ids.p3])
        ids.company_b, _ = doc(c, b, ids.owner_b, "QUALIFICATION", "COMPANY")
        # 真实原件（PNG），供 API 保存链路封存
        data = io.BytesIO()
        Image.new("RGB", (8, 8), "green").save(data, format="PNG")
        raw = data.getvalue()
        ids.png = asset(c, a, u, raw, "image/png")
        (storage / str(ids.png)).write_bytes(raw)
        ids.connect, ids.pond = database, pond

    runtime = RUNTIME_DSN.read_text().strip()
    ids.repo = PostgresFarmRepository(lambda: psycopg.connect(runtime))
    return ids


def _commit_pond(s, name, sid, group):
    with s.connect() as c:
        return s.pond(c, s.org_a, sid, group, name)


def _run(s, actor, operation, org=None):
    return s.repo.run(actor, org or s.org_a, operation)


def _listed(s, actor, org=None, **params):
    from huahai_iot_farm import quality_reports

    def read(tx):
        tx.pagination = ("lab-levels", None, 200, {})
        return quality_reports.list_lab(tx, params)

    return {UUID(str(row["document_id"])) for row in _run(s, actor, read, org)["items"]}


def test_unit_filter_lists_company_station_and_own_pond(levels):
    s = levels
    got = _listed(s, s.owner_a, unit_id=str(s.p1))
    assert {s.company, s.station1, s.pond1, s.pond1_qual} <= got
    assert not got & {s.station2, s.pond2, s.pond3, s.company_b}


def test_station_documents_follow_current_station_of_pond(levels):
    s = levels
    p4 = _commit_pond(s, "P4", s.s1, s.g1)
    assert s.station1 in _listed(s, s.owner_a, unit_id=str(p4))
    # 库不允许塘跨基地迁移（guard_unit_group_history），以二号基地新建塘验证按塘当前基地计算
    p5 = _commit_pond(s, "P5", s.s2, s.g2)
    got = _listed(s, s.owner_a, unit_id=str(p5))
    assert s.station2 in got and s.station1 not in got and s.company in got


def test_pond_only_reader_sees_company_and_own_station(levels):
    from huahai_iot_farm import lab_documents
    from huahai_iot_farm.repository import FarmError

    s = levels
    got = _listed(s, s.reader)
    # 塘级沿用基地共享只读：同基地 P2 的资料本来就能看；二号基地的一律看不到
    assert {s.company, s.station1, s.pond1} <= got
    assert not got & {s.station2, s.pond3}
    _run(s, s.reader, lambda tx: lab_documents.authorize_document_read(tx, s.company))
    with pytest.raises(FarmError) as denied:
        _run(s, s.reader, lambda tx: lab_documents.authorize_document_read(tx, s.station2))
    assert denied.value.status in {403, 404}


def test_other_company_never_sees_any_level(levels):
    from huahai_iot_farm.repository import FarmError

    s = levels
    got = _listed(s, s.owner_b, org=s.org_b)
    assert s.company_b in got
    assert not got & {s.company, s.station1, s.station2, s.pond1, s.pond2, s.pond3}
    with pytest.raises(FarmError):
        _listed(s, s.owner_b, org=s.org_a)


def test_category_and_scope_filters(levels):
    from huahai_iot_farm.repository import FarmError

    s = levels
    mine = {s.company, s.station1, s.station2, s.pond1, s.pond1_qual, s.pond2, s.pond3}
    assert _listed(s, s.owner_a, category="QUALIFICATION") & mine == {s.company, s.station1, s.pond1_qual}
    assert _listed(s, s.owner_a, scope_level="STATION") & mine == {s.station1, s.station2}
    assert _listed(s, s.owner_a, station_id=str(s.s2)) & mine == {s.company, s.station2, s.pond3}
    with pytest.raises(FarmError) as bad:
        _listed(s, s.owner_a, category="CONTRACT")
    assert bad.value.status == 422


def test_original_download_authorized_by_visibility(levels):
    from huahai_iot_farm import quality_reports
    from huahai_iot_farm.repository import FarmError

    s = levels

    def access(asset_id):
        def read(tx):
            row = tx.one("SELECT * FROM farm.media_assets WHERE organization_id=%s AND asset_id=%s",
                         (tx.org, asset_id))
            return quality_reports.authorize_asset(tx, row, purpose="DOWNLOAD")
        return _run(s, s.reader, read)

    assert str(access(s.company_asset)["asset_id"]) == str(s.company_asset)
    with pytest.raises(FarmError) as denied:
        access(s.station2_asset)
    assert denied.value.status in {403, 404}


def test_quality_facts_only_take_lab_report(levels):
    from huahai_iot_farm import quality_report_facts

    s = levels
    rows = _run(s, s.owner_a, lambda tx: quality_report_facts.lab_documents(tx, [s.p1], None))
    got = {UUID(str(row["document_id"])) for row in rows}
    assert s.pond1 in got and s.pond1_qual not in got and s.company not in got


def test_permissions_include_company_edit_flag(levels):
    from huahai_iot_farm import quality_reports

    s = levels
    assert _run(s, s.owner_a, quality_reports.permissions)["can_edit_company_lab"] is True
    assert _run(s, s.reader, quality_reports.permissions)["can_edit_company_lab"] is False


def test_options_station_options_follow_read_and_station_write(levels):
    from huahai_iot_farm import quality_reports

    s = levels
    owner = {UUID(str(r["station_id"])): r for r in _run(s, s.owner_a, quality_reports.options)["station_options"]}
    assert set(owner) == {s.s1, s.s2} and all(r["can_edit_lab"] for r in owner.values())
    assert owner[s.s1]["base_name"].startswith("一号基地")
    reader = _run(s, s.reader, quality_reports.options)["station_options"]
    assert [(UUID(str(r["station_id"])), r["can_edit_lab"]) for r in reader] == [(s.s1, False)]


def test_company_owner_creates_then_updates_company_doc_through_save_path(levels):
    """与 quality_report_api.save_lab 相同的三步：prepare → materialize → save_v2。"""
    from huahai_iot_farm import lab_documents, lab_source
    from huahai_iot_farm.lab_models import LabSaveV2

    s = levels

    def save(document_id, version, title):
        body = LabSaveV2.model_validate({
            "client_command_id": str(uuid4()), "schema_version": 2, "expected_version": version,
            "asset_id": str(s.png), "title": title, "filename": "营业执照.png", "status": "ACTIVE",
            "samples": [], "reason": "公司级资料", "category": "QUALIFICATION", "scope_level": "COMPANY",
            "valid_until": "2030-01-01",
        })
        prepared = _run(s, s.owner_a, lambda tx: lab_source.prepare(tx, body, document_id))
        seal = lab_source.materialize(s.storage, prepared)
        return _run(s, s.owner_a, lambda tx: lab_documents.save_v2(tx, body, document_id, source_evidence=seal))

    created = save(None, 0, "营业执照")
    updated = save(created["document_id"], 1, "营业执照（更正）")
    assert updated["version"] == 2 and updated["extraction_job_id"] is None
    detail = _run(s, s.owner_a, lambda tx: lab_documents.read_version(tx, created["document_id"]))
    assert detail["document"]["scope_level"] == "COMPANY" and detail["version"]["title"] == "营业执照（更正）"
    assert detail["permissions"]["can_edit_lab"] is True
    assert UUID(str(created["document_id"])) in _listed(s, s.reader)
