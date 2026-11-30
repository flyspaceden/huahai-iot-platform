"""大屏“本塘资料”：公司 / 基地 / 塘三层与分类字段（真实库主流程 + limit 上限）。

只连本机专用测试库（.local/farm-dev/owner-dsn、runtime-dsn），没有就跳过。
公司 A：基地 S1（塘 P1）、S2（塘 P3）；每层一份资料，原件写在临时目录。"""

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from test_screen_ponds import BASE, UNIT, http_scene, publish_http  # noqa: F401

from huahai_iot_admin import screen_pond_documents as docs
from huahai_iot_farm.repository import FarmError

ROOT = Path(__file__).resolve().parents[2]
OWNER_DSN = ROOT / ".local/farm-dev/owner-dsn"
RUNTIME_DSN = ROOT / ".local/farm-dev/runtime-dsn"
UP = ROOT / "sql/baseline/next/062_lab_document_category.sql"


@pytest.fixture(scope="module")
def scene(tmp_path_factory):
    if not OWNER_DSN.exists() or not RUNTIME_DSN.exists():
        pytest.skip("专用本地PostgreSQL未配置")
    owner, runtime = OWNER_DSN.read_text().strip(), RUNTIME_DSN.read_text().strip()
    for dsn in (owner, runtime):
        info = psycopg.conninfo.conninfo_to_dict(dsn)
        assert info["host"] == "127.0.0.1" and info["dbname"] == "huahai_farm_local_20261015"
    with psycopg.connect(owner, autocommit=True) as c:
        c.execute(UP.read_text(encoding="utf-8"))  # 062 可重复执行

    from huahai_iot_farm.repository import PostgresFarmRepository

    tag = uuid4().hex[:6]
    s = SimpleNamespace(storage=tmp_path_factory.mktemp("screen-lab-docs"))
    with psycopg.connect(owner, row_factory=dict_row) as c:
        s.org = uuid4()
        c.execute("INSERT INTO iot.organizations(organization_id,name) VALUES(%s,%s)", (s.org, "大屏资料-" + tag))
        c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (s.org,))

        def station(name):
            sid, group = uuid4(), uuid4()
            c.execute(
                "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type,province,city) "
                "VALUES(%s,%s,%s,%s,'AQUACULTURE','广东省','阳江市')",
                (sid, s.org, "SLD-" + str(sid), name + tag),
            )
            c.execute("UPDATE iot.stations SET status='ACTIVE',source_type='TEST_ONLY',data_truth='TEST_ONLY' "
                      "WHERE station_id=%s", (sid,))
            c.execute("INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) "
                      "VALUES(%s,%s,%s,'资料组')", (group, s.org, sid))
            return sid, group

        def pond(sid, group, name):
            uid = uuid4()
            c.execute(
                "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name,status) "
                "VALUES(%s,%s,%s,%s,'POND',%s,'ACTIVE')",
                (uid, s.org, sid, group, name),
            )
            return uid

        def member(role, owner_flag):
            user = uuid4()
            c.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,%s)", (user, role + tag))
            membership = c.execute(
                "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
                "VALUES(%s,%s,%s,'ALL_COMPANY') RETURNING membership_id",
                (s.org, user, role),
            ).fetchone()["membership_id"]
            if owner_flag:
                c.execute("INSERT INTO farm.wechat_identities(user_id,appid,openid) VALUES(%s,'wx-screen-docs',%s)",
                          (user, "openid-" + user.hex))
                c.execute(
                    "INSERT INTO farm.company_permission_owners(organization_id,user_id,membership_id,state,version,"
                    "appointed_by) VALUES(%s,%s,%s,'ACTIVE',1,%s)",
                    (s.org, user, membership, user),
                )
            return user

        def doc(category, scope, created, *, stations=(), units=(), valid_until=None):
            did, aid = uuid4(), uuid4()
            raw = f"原件-{category}-{scope}-{did}".encode()
            c.execute(
                "INSERT INTO farm.media_assets(asset_id,organization_id,uploaded_by,client_asset_id,sha256,content_type,"
                "byte_size,upload_state,upload_purpose) VALUES(%s,%s,%s,%s,%s,'application/pdf',%s,'VERIFIED',"
                "'LAB_REPORT')",
                (aid, s.org, s.owner, uuid4(), hashlib.sha256(raw).hexdigest(), len(raw)),
            )
            (s.storage / str(aid)).write_bytes(raw)
            c.execute(
                "INSERT INTO farm.lab_documents(organization_id,document_id,title,current_version,status,created_by,"
                "created_at,model_version,category,scope_level,station_ids,unit_ids,valid_until) "
                "VALUES(%s,%s,%s,1,'ACTIVE',%s,%s,2,%s,%s,%s,%s,%s)",
                (s.org, did, f"{category}-{scope}", s.owner, created, category, scope, list(stations),
                 list(units), valid_until),
            )
            payload = {"schema_version": 2, "document_id": str(did), "title": f"{category}-{scope}",
                       "filename": f"{category}.pdf", "status": "ACTIVE", "category": category,
                       "scope_level": scope, "station_ids": [str(x) for x in stations],
                       "unit_ids": [str(x) for x in units], "samples": [],
                       "source": {"generation": str(uuid4()), "asset_id": str(aid)}}
            c.execute(
                "INSERT INTO farm.lab_document_versions(organization_id,document_id,version,asset_id,payload,"
                "created_by) VALUES(%s,%s,1,%s,%s,%s)",
                (s.org, did, aid, Jsonb(payload), s.owner),
            )
            return did

        s.s1, g1 = station("一号基地")
        s.s2, g2 = station("二号基地")
        s.p1, s.p3 = pond(s.s1, g1, "P1"), pond(s.s2, g2, "P3")
        s.owner = member("COMPANY_ADMIN", True)
        s.viewer = member("SCREEN_VIEWER", False)  # 只看大屏的人
        base = datetime.now(UTC) - timedelta(days=1)
        s.company = doc("QUALIFICATION", "COMPANY", base, valid_until="2027-06-30")
        s.station1 = doc("OTHER", "STATION", base + timedelta(minutes=1), stations=[s.s1])
        s.station2 = doc("QUALIFICATION", "STATION", base + timedelta(minutes=2), stations=[s.s2])
        s.pond1 = doc("LAB_REPORT", "UNIT", base + timedelta(minutes=3), units=[s.p1])
        s.pond3 = doc("LAB_REPORT", "UNIT", base + timedelta(minutes=4), units=[s.p3])
        c.commit()

    repo = PostgresFarmRepository(lambda: psycopg.connect(runtime))
    s.repo = repo

    def service(actor):
        """真实库事务；只把“电脑登录 → 业务身份”的关联换成指定成员。"""
        return SimpleNamespace(
            repository=SimpleNamespace(linked_actor=lambda _admin: {"user_id": actor}, run=repo.run),
            private_storage_root=s.storage,
        )

    s.service = service
    s.user = SimpleNamespace(user_id=str(uuid4()))
    s.station_view = lambda sid: SimpleNamespace(
        station_id=sid, organization_id=s.org, data_truth="TEST_ONLY", source_type="TEST_ONLY", truth_label="本地",
    )
    return s


def _list(s, actor, unit):
    return docs.list_documents(
        s.service(actor), s.user, s.station_view(s.s1), uuid4(), unit, page_key="screen-docs", limit=50,
    )


def test_screen_lists_three_levels_with_category_fields(scene):
    s = scene
    value = _list(s, s.viewer, s.p1)
    got = [(UUID(str(r["document_id"])), r["category"], r["scope_level"], r["valid_until"]) for r in value["items"]]
    # 顺序仍为 created_at DESC：塘级、S1 基地级、公司级；不含 S2 基地级与 P3 塘级
    assert got == [
        (s.pond1, "LAB_REPORT", "UNIT", None),
        (s.station1, "OTHER", "STATION", None),
        (s.company, "QUALIFICATION", "COMPANY", "2027-06-30"),
    ]
    assert value["items"][2]["download_path"].endswith(f"/documents/{s.company}/versions/1/original")
    assert value["items"][2]["filename"] == "QUALIFICATION.pdf"


def test_screen_scope_limits_company_and_station_documents(scene):
    s = scene

    def rows(unit):
        def read(tx):
            tx.pagination = ("screen-docs", None, 50, {})
            return docs._rows(tx, unit)
        return {
            UUID(str(r["document_id"])) for r in s.repo.run(
                s.viewer, s.org, read, read_only=True, admin_id=s.user.user_id,
                iam_stations=[str(s.s1)], screen_surface=True,
            )
        }

    assert rows(s.p1) == {s.company, s.station1, s.pond1}
    # iam_stations=[S1] 时 S2 的基地级、P3 的塘级一律读不到
    assert not rows(s.p3) & {s.station2, s.pond3}
    # 走 S1 大屏取 P3：塘不在本基地，直接拒绝
    with pytest.raises(FarmError) as denied:
        _list(s, s.viewer, s.p3)
    assert denied.value.status == 404


def test_screen_original_for_company_document(scene):
    s = scene

    def original(document):
        return docs.original_metadata(
            s.service(s.viewer), s.user, s.station_view(s.s1), uuid4(), s.p1, document, 1,
        )

    metadata = original(s.company)
    assert metadata["document_id"] == str(s.company) and metadata["content_type"] == "application/pdf"
    assert docs.original_bytes(s.service(s.viewer), metadata).startswith("原件-QUALIFICATION".encode())
    assert original(s.station1)["document_id"] == str(s.station1)
    for document in (s.station2, s.pond3):
        with pytest.raises(FarmError) as denied:
            original(document)
        assert denied.value.status in {403, 404}


def test_screen_limit_accepts_50_rejects_51(http_scene, monkeypatch):  # noqa: F811
    client, _, _, _ = http_scene
    publish_http(client)
    seen = []

    def fake(*_args, limit, **_kwargs):
        seen.append(limit)
        return {"items": [], "next_cursor": None}

    monkeypatch.setattr(docs, "list_documents", fake)
    path = f"/api/iot/admin/v1/screens/{BASE}/ponds/{UNIT}/documents"
    assert client.get(path, params={"limit": 50}).status_code == 200
    assert client.get(path, params={"limit": 51}).status_code == 422
    assert seen == [50]


def test_office_screen_account_reads_company_and_own_station_documents_only(scene):
    """办公室大屏幕账号（没有业务身份，farm.admin_id 指向它，范围只含 S1）：
    P1 能列出并下载公司级、S1 基地级资料；S2 基地级拒绝。"""
    s = scene
    admin = uuid4()
    with psycopg.connect(OWNER_DSN.read_text().strip()) as c:
        c.execute(
            "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status) "
            "VALUES(%s,%s,'资料大屏','$argon2id$test-only','ACTIVE')",
            (admin, "screen-docs-" + admin.hex[:12]),
        )
        c.execute(
            "INSERT INTO iam.screen_accounts(organization_id,admin_user_id,name,scope_mode,created_by) "
            "VALUES(%s,%s,'资料大屏','STATIONS',%s)",
            (s.org, admin, s.owner),
        )
        c.execute("INSERT INTO iam.user_station_scopes(user_id,station_id) VALUES(%s,%s)", (admin, s.s1))
        c.commit()

    screen = SimpleNamespace(
        repository=SimpleNamespace(linked_actor=lambda _admin: None, run=s.repo.run),
        private_storage_root=s.storage,
    )
    user = SimpleNamespace(user_id=str(admin))
    value = docs.list_documents(screen, user, s.station_view(s.s1), uuid4(), s.p1, page_key="screen-docs", limit=50)
    assert {UUID(str(r["document_id"])) for r in value["items"]} == {s.company, s.station1, s.pond1}

    def original(document):
        return docs.original_metadata(screen, user, s.station_view(s.s1), uuid4(), s.p1, document, 1)

    for document in (s.company, s.station1):
        metadata = original(document)
        assert metadata["document_id"] == str(document)
        assert docs.original_bytes(screen, metadata).startswith("原件-".encode())
    with pytest.raises(FarmError) as denied:
        original(s.station2)
    assert denied.value.status in {403, 404}
