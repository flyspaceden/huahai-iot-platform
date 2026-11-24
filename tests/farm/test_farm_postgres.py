"""仅针对任务专用本地PostgreSQL，不连接历史库、不清空共享表。"""

import hashlib
import io
import os
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from huahai_iot_farm import create_farm_app
from huahai_iot_farm.local_fixture import LOCAL_IDS as I
from huahai_iot_farm.local_fixture import LOCAL_PROFILES, seed_local_fixture

ROOT = Path(__file__).resolve().parents[2]
PREFIX = "/api/iot/farm/v1"
ORG_PATH = PREFIX + "/organizations/" + I["organization_id"]


@pytest.fixture(scope="module")
def database():
    owner = Path(os.environ.get("HUAI_FARM_TEST_DSN_FILE", ROOT / ".local/farm-dev/owner-dsn"))
    runtime = ROOT / ".local/farm-dev/runtime-dsn"
    if not owner.exists() or not runtime.exists():
        pytest.skip("专用本地PostgreSQL未配置")
    dsn = owner.read_text().strip()
    with psycopg.connect(dsn) as connection:
        assert connection.info.dbname == "huahai_farm_local_20261015"
        seed_local_fixture(connection)

    def connect():
        connection = psycopg.connect(runtime.read_text().strip())
        assert connection.info.dbname == "huahai_farm_local_20261015"
        assert connection.info.user == "huahai_farm_runtime"
        return connection

    return connect


@pytest.fixture
def clients(database, tmp_path):
    app = create_farm_app(database, private_storage_root=tmp_path, local_test_mode=True)
    clients = {}
    for profile in ["farmer", "reviewer", "admin"]:
        client = TestClient(app)
        data = client.post(PREFIX + "/auth/local-session", json={"profile": profile}).json()["data"]
        client.headers["Authorization"] = "Bearer " + data["access_token"]
        data = client.post(
            PREFIX + "/auth/company-context", json={"organization_id": I["organization_id"]}
        ).json()["data"]
        client.headers["Authorization"] = "Bearer " + data["access_token"]
        clients[profile] = client
    return clients


def command(**kwargs):
    return {"client_command_id": str(uuid4()), **kwargs}


def post(client, path, body, status=201):
    # 与GUI共享专用库；只对明确可重试的事务忙按完全相同命令有限重试。
    for _ in range(3):
        response = client.post(ORG_PATH + path, json=body)
        if (
            response.status_code != 503
            or response.json().get("error", {}).get("reason_code") != "RETRYABLE_UNAVAILABLE"
        ):
            break
    assert response.status_code == status, response.text
    return response.json()["data"]


def download_media(client, lease):
    return client.get(lease["url"], headers=lease["headers"])


def unit(clients):
    return post(
        clients["admin"],
        "/units",
        command(group_id=I["group_id"], unit_type="POND", name="测试塘-" + str(uuid4())[:8]),
    )["unit_id"]


def stock(clients, unit_id=None, when="2026-10-15T08:00:00+08:00", count="100"):
    body = command(
        event_type="STOCK",
        occurred_at=when,
        unit_id=unit_id or unit(clients),
        species_id=I["species_id"],
        count=count,
        cycle_id=str(uuid4()),
    )
    return post(clients["farmer"], "/production/events", body), body


def event(clients, kind, cycle, when="2026-10-15T10:00:00+08:00", **kwargs):
    return post(
        clients["farmer"],
        "/production/events",
        command(event_type=kind, cycle_id=cycle, occurred_at=when, **kwargs),
    )


def test_bootstrap_auth_company_scope_and_unknown_fields(clients):
    farmer = clients["farmer"]
    b = farmer.get(ORG_PATH + "/bootstrap")
    assert b.status_code == 200
    assert b.json()["data"]["member"]["role_code"] == "FARMER"
    assert (
        farmer.get(PREFIX + "/organizations/" + I["other_organization_id"] + "/bootstrap").status_code == 403
    )
    assert (
        farmer.post(
            ORG_PATH + "/production/events",
            json=command(
                event_type="MORTALITY",
                occurred_at="2026-10-15T09:00:00+08:00",
                unit_id=I["unit_a_id"],
                count="1",
                actor_id=LOCAL_PROFILES["reviewer"],
            ),
        ).status_code
        == 422
    )
    farmer.cookies.set("__Host-huai_admin_session", "fake")
    assert farmer.get(ORG_PATH + "/bootstrap").status_code == 401


def test_idempotent_stock_and_parallel_retry(clients):
    client = clients["farmer"]
    u = unit(clients)
    body = command(
        event_type="STOCK",
        occurred_at="2026-10-15T08:00:00+08:00",
        unit_id=u,
        species_id=I["species_id"],
        count="100",
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(
            pool.map(lambda _: client.post(ORG_PATH + "/production/events", json=body), range(2))
        )
    assert all(r.status_code == 201 for r in responses), [r.text for r in responses]
    data = [r.json()["data"] for r in responses]
    assert data[0]["record_id"] == data[1]["record_id"]
    assert any(d["replayed"] for d in data)
    assert client.get(ORG_PATH + f"/units/{u}/workspace").json()["data"]["quantity"]["count"] == "100.000"
    changed = {**body, "count": "101"}
    assert client.post(ORG_PATH + "/production/events", json=changed).status_code == 409


def test_split_preserves_source_and_closes_only_all_destinations(clients):
    s, _ = stock(clients)
    u2 = unit(clients)
    u3 = unit(clients)
    split = post(
        clients["farmer"],
        "/production/events",
        command(
            event_type="TRANSFER",
            occurred_at="2026-10-15T09:00:00+08:00",
            source={"cycle_id": s["cycle_id"], "count": "100"},
            destinations=[{"unit_id": u2, "count": "60"}, {"unit_id": u3, "count": "40"}],
        ),
    )
    assert not split["discrepancies"]
    trace = clients["farmer"].get(ORG_PATH + f"/batches/{s['batch_id']}/trace").json()["data"]
    assert len(trace["cycles"]) == 3
    assert trace["batch"]["status"] == "ACTIVE"
    for cycle in trace["cycles"][:2]:
        event(clients, "CLOSE_CYCLE", cycle["cycle_id"])
    assert (
        clients["farmer"].get(ORG_PATH + f"/batches/{s['batch_id']}").json()["data"]["batch"]["status"]
        == "ACTIVE"
    )
    event(clients, "CLOSE_CYCLE", trace["cycles"][2]["cycle_id"])
    assert (
        clients["farmer"].get(ORG_PATH + f"/batches/{s['batch_id']}").json()["data"]["batch"]["status"]
        == "COMPLETED"
    )


def test_late_ordinary_keeps_closed_but_late_transfer_reopens(clients):
    s, _ = stock(clients)
    event(clients, "CLOSE_CYCLE", s["cycle_id"])
    late = event(clients, "MORTALITY", s["cycle_id"], "2026-10-15T09:00:00+08:00", count="2")
    assert late["effect_status"] == "POSTED"
    assert (
        clients["farmer"].get(ORG_PATH + f"/batches/{s['batch_id']}").json()["data"]["batch"]["status"]
        == "COMPLETED"
    )
    dest = unit(clients)
    late_transfer = post(
        clients["farmer"],
        "/production/events",
        command(
            event_type="TRANSFER",
            occurred_at="2026-10-15T09:30:00+08:00",
            source={"cycle_id": s["cycle_id"], "count": "20"},
            destinations=[{"unit_id": dest, "count": "20"}],
        ),
    )
    assert any(d["reason_code"] == "LATE_DESTINATION_REOPENED" for d in late_transfer["discrepancies"])
    assert (
        clients["farmer"].get(ORG_PATH + f"/batches/{s['batch_id']}").json()["data"]["batch"]["status"]
        == "ACTIVE"
    )


def test_void_close_reopens_or_marks_conflict_without_merging(clients):
    s, _ = stock(clients)
    closed = event(clients, "CLOSE_CYCLE", s["cycle_id"])
    post(
        clients["farmer"],
        f"/records/{closed['record_id']}/voids",
        command(expected_version=1, reason="误结束"),
        200,
    )
    assert (
        clients["farmer"].get(ORG_PATH + f"/batches/{s['batch_id']}").json()["data"]["batch"]["status"]
        == "ACTIVE"
    )
    u = unit(clients)
    s, _ = stock(clients, u)
    closed = event(clients, "CLOSE_CYCLE", s["cycle_id"])
    new, _ = stock(clients, u, "2026-10-15T12:00:00+08:00")
    reverted = post(
        clients["farmer"],
        f"/records/{closed['record_id']}/voids",
        command(expected_version=1, reason="旧轮误结束"),
        200,
    )
    assert any(d["reason_code"] == "CLOSURE_CONFLICT" for d in reverted["discrepancies"])
    trace = clients["farmer"].get(ORG_PATH + f"/batches/{s['batch_id']}").json()["data"]
    assert trace["batch"]["lifecycle_issue_state"] == "CLOSURE_CONFLICT"
    assert trace["cycles"][0]["state"] == "CONFLICT"
    assert (
        clients["farmer"].get(ORG_PATH + f"/units/{u}/workspace").json()["data"]["current_cycle"]["cycle_id"]
        == new["cycle_id"]
    )


def test_correction_reverses_once_review_is_versioned(clients):
    s, _ = stock(clients)
    first = event(clients, "MORTALITY", s["cycle_id"], count="10")
    payload = clients["farmer"].get(ORG_PATH + f"/records/{first['record_id']}").json()["data"]["payload"]
    payload["count"] = "5"
    corrected = post(
        clients["farmer"],
        f"/records/{first['record_id']}/corrections",
        command(expected_version=1, reason="录错尾数", production=payload),
        200,
    )
    assert corrected["revision"] == 2
    assert (
        clients["reviewer"]
        .post(
            ORG_PATH + f"/records/{first['record_id']}/reviews", json=command(revision=1, decision="VERIFIED")
        )
        .status_code
        == 409
    )
    reviewed = post(
        clients["reviewer"],
        f"/records/{first['record_id']}/reviews",
        command(revision=2, decision="VERIFIED"),
        200,
    )
    assert reviewed["review_status"] == "VERIFIED"
    trace = clients["farmer"].get(ORG_PATH + f"/batches/{s['batch_id']}").json()["data"]
    w = clients["farmer"].get(ORG_PATH + f"/units/{trace['cycles'][0]['unit_id']}/workspace").json()["data"]
    assert w["quantity"]["count"] == "95.000"
    void = command(expected_version=2, reason="实际未死亡")
    a = post(clients["farmer"], f"/records/{first['record_id']}/voids", void, 200)
    b = post(clients["farmer"], f"/records/{first['record_id']}/voids", void, 200)
    assert b["replayed"] and a["record_id"] == b["record_id"]


def test_reviewer_exemption_only_for_designated_company(clients):
    u = unit(clients)
    r = post(
        clients["reviewer"],
        "/production/events",
        command(
            event_type="STOCK",
            unit_id=u,
            species_id=I["species_id"],
            count="50",
            occurred_at="2026-10-15T08:00:00+08:00",
        ),
    )
    assert r["review_status"] == "EXEMPT"
    assert clients["farmer"].get(ORG_PATH + "/review-queue").status_code == 403


def test_warehouse_allocation_feed_return_without_double_deduction(clients):
    lot = post(
        clients["admin"],
        "/feed-lots",
        command(product_id=I["product_id"], lot_number="WAREHOUSE-TEST-" + str(uuid4())),
    )["lot_id"]
    farmer = clients["farmer"]
    assert farmer.get(ORG_PATH + "/inventory/balances", params={"lot_id": lot}).json()["data"]["items"] == []
    issued = post(
        farmer,
        "/inventory/documents",
        command(
            document_type="ISSUE",
            occurred_at="2026-10-15T08:00:00+08:00",
            lines=[
                {
                    "lot_id": lot,
                    "quantity_kg": "100",
                    "from_warehouse_id": I["base_warehouse_id"],
                    "recipient_group_id": I["group_id"],
                }
            ],
        ),
    )
    assert any(d["reason_code"] == "WAREHOUSE_BALANCE_NEGATIVE" for d in issued["discrepancies"])
    assert (
        farmer.get(ORG_PATH + "/inventory/balances", params={"lot_id": lot}).json()["data"]["items"][0][
            "quantity_kg"
        ]
        == "-100.000"
    )
    a, _ = stock(clients)
    b, _ = stock(clients)
    ca = farmer.get(ORG_PATH + f"/batches/{a['batch_id']}").json()["data"]["cycles"][0]
    cb = farmer.get(ORG_PATH + f"/batches/{b['batch_id']}").json()["data"]["cycles"][0]
    allocation_command = command(
        issue_line_id=issued["line_ids"][0],
        source_binding_revision_id=issued["revision_id"],
        occurred_at="2026-10-15T08:30:00+08:00",
        allocations=[
            {"unit_id": ca["unit_id"], "quantity_kg": "60"},
            {"unit_id": cb["unit_id"], "quantity_kg": "30"},
        ],
    )
    allocations = post(farmer, "/material-allocations", allocation_command)
    retry = post(farmer, "/material-allocations", allocation_command)
    assert retry["replayed"]
    assert retry["records"] == serializable_records(allocations["records"])
    for s, allocation, q in [(a, allocations["records"][0], "30"), (b, allocations["records"][1], "20")]:
        event(
            clients,
            "FEED",
            s["cycle_id"],
            "2026-10-15T09:00:00+08:00",
            feeds=[
                {
                    "issue_line_id": issued["line_ids"][0],
                    "source_binding_revision_id": issued["revision_id"],
                    "allocation_id": allocation["record_id"],
                    "allocation_revision_id": allocation["revision_id"],
                    "lot_id": lot,
                    "quantity_kg": q,
                }
            ],
        )
    post(
        farmer,
        "/inventory/documents",
        command(
            document_type="RETURN",
            occurred_at="2026-10-15T10:00:00+08:00",
            lines=[
                {
                    "lot_id": lot,
                    "quantity_kg": "5",
                    "to_warehouse_id": I["base_warehouse_id"],
                    "return_issue_line_id": issued["line_ids"][0],
                    "return_issue_revision_id": issued["revision_id"],
                    "return_allocation_id": allocations["records"][1]["record_id"],
                    "return_allocation_revision_id": allocations["records"][1]["revision_id"],
                }
            ],
        ),
    )
    summary = farmer.get(
        ORG_PATH + "/material-destination-summary", params={"issue_line_id": issued["line_ids"][0]}
    ).json()["data"]["items"][0]
    assert (
        summary["issued_kg"] == "100.000"
        and summary["unused_kg"] == "45.000"
        and summary["unallocated_kg"] == "10.000"
    )
    unit_b = next(u for u in summary["units"] if u["unit_id"] == cb["unit_id"])
    assert unit_b["unused_kg"] == "5.000"
    ledger = farmer.get(ORG_PATH + "/inventory/ledger", params={"revision_id": issued["revision_id"]}).json()[
        "data"
    ]["items"]
    effects = [x for x in ledger if x["line_id"] == issued["line_ids"][0]]
    assert len(effects) == 1 and effects[0]["quantity_delta_kg"] == "-100.000"
    assert (
        farmer.get(ORG_PATH + "/inventory/balances", params={"lot_id": lot}).json()["data"]["items"][0][
            "quantity_kg"
        ]
        == "-95.000"
    )


def serializable_records(rows):
    return rows


def upload(client, data, content_type="image/png"):
    ticket = post(
        client,
        "/media/upload-tickets",
        {"client_asset_id": str(uuid4()), "content_type": content_type, "byte_size": len(data)},
    )
    r = client.put(ticket["upload_url"], content=data, headers={"Content-Type": content_type})
    assert r.status_code == 200, r.text
    post(
        client, f"/media/{ticket['asset_id']}/complete", command(sha256=hashlib.sha256(data).hexdigest()), 200
    )
    return ticket["asset_id"]


def test_photo_content_versions_privacy_void_and_pdf_merge(clients):
    image = Image.new("RGB", (20, 10), "green")
    out = io.BytesIO()
    image.save(out, format="PNG")
    asset = upload(clients["farmer"], out.getvalue())
    photo = post(
        clients["farmer"],
        "/photos",
        command(asset_id=asset, capture_kind="CAMERA", category_code="FEED", note="初稿"),
    )
    assert photo["assignment_state"] == "UNASSIGNED"
    corrected = post(
        clients["farmer"],
        f"/photos/{photo['photo_id']}/corrections",
        command(expected_version=1, reason="补充说明", category_code="OTHER", note="新版"),
        200,
    )
    assert corrected["review_status"] == "PENDING"
    detail = clients["farmer"].get(ORG_PATH + f"/photos/{photo['photo_id']}").json()["data"]
    assert detail["note"] == "新版" and detail["method"] == "AUTO"
    access = post(clients["farmer"], f"/media/{asset}/access-url", {}, 200)
    assert download_media(clients["farmer"], access).status_code == 200
    pdfjob = post(
        clients["farmer"],
        "/document-jobs",
        {"client_job_id": str(uuid4()), "name": "图片整理", "asset_ids": [asset]},
        202,
    )
    job = clients["farmer"].get(ORG_PATH + f"/document-jobs/{pdfjob['job_id']}").json()["data"]
    assert job["state"] == "SUCCEEDED", job
    merged = post(
        clients["farmer"],
        "/document-jobs",
        {
            "client_job_id": str(uuid4()),
            "name": "PDF与图片合并",
            "asset_ids": [job["result_asset_id"], asset],
        },
        202,
    )
    merged = clients["farmer"].get(ORG_PATH + f"/document-jobs/{merged['job_id']}").json()["data"]
    assert merged["state"] == "SUCCEEDED", merged
    from pypdf import PdfReader

    link = post(clients["farmer"], f"/media/{merged['result_asset_id']}/access-url", {}, 200)
    assert len(PdfReader(io.BytesIO(download_media(clients["farmer"], link).content)).pages) == 2
    post(
        clients["farmer"],
        f"/photos/{photo['photo_id']}/voids",
        command(expected_version=2, reason="撤销测试照片"),
        200,
    )
    assert clients["farmer"].post(ORG_PATH + f"/media/{asset}/access-url", json={}).status_code == 404
    assert download_media(clients["farmer"], access).status_code == 404


def test_template_required_attachment_and_ai_fail_closed(clients):
    t = post(
        clients["admin"],
        "/templates",
        command(name="测试模板", category="AQUACULTURE", species_id=I["species_id"]),
    )
    v = post(
        clients["admin"],
        f"/templates/{t['template_id']}/versions",
        command(
            expected_version=0,
            fields=[{"key": "waterColor", "label": "水色", "value_type": "STRING", "required": True}],
            required_attachments=1,
        ),
    )
    s, _ = stock(clients)
    response = clients["farmer"].post(
        ORG_PATH + "/production/events",
        json=command(
            event_type="OBSERVATION",
            cycle_id=s["cycle_id"],
            occurred_at="2026-10-15T09:00:00+08:00",
            template_ref={"template_id": t["template_id"], "version": v["version"]},
            extra_values={"waterColor": "清"},
        ),
    )
    assert response.status_code == 409 and response.json()["error"]["reason_code"] == "DEPENDENCY_NOT_READY"
    assert (
        clients["farmer"]
        .post(ORG_PATH + "/counting-jobs", json={"client_job_id": str(uuid4()), "asset_id": str(uuid4())})
        .status_code
        == 503
    )


def test_runtime_rls_has_no_owner_or_bypass(database):
    with database() as c:
        role = c.execute("SELECT rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user").fetchone()
        assert role == (False, False)
        assert c.execute("SELECT count(*) FROM farm.production_units").fetchone()[0] == 0
        c.execute(
            "SELECT set_config('farm.organization_id',%s,true),set_config('farm.actor_id',%s,true)",
            (I["organization_id"], LOCAL_PROFILES["farmer"]),
        )
        assert c.execute("SELECT count(*) FROM farm.production_units").fetchone()[0] > 0
        assert (
            c.execute(
                "SELECT count(*) FROM pg_tables WHERE schemaname='farm' AND tableowner=current_user"
            ).fetchone()[0]
            == 0
        )


def test_verified_wechat_identity_join_and_scoped_approval(database, tmp_path):
    app = create_farm_app(
        database,
        private_storage_root=tmp_path,
        local_test_mode=True,
        wechat_code_exchange=lambda code: {"appid": "local-approved-app", "openid": "new-user-" + code},
    )
    newcomer = TestClient(app)
    code = str(uuid4())
    response = newcomer.post(PREFIX + "/auth/wechat", json={"code": code})
    assert response.status_code == 200, response.text
    user = response.json()["data"]["user"]
    newcomer.headers["Authorization"] = "Bearer " + response.json()["data"]["access_token"]
    repeated = TestClient(app).post(PREFIX + "/auth/wechat", json={"code": code}).json()["data"]
    assert repeated["user"]["user_id"] == user["user_id"]
    assert newcomer.get(PREFIX + "/me/companies").json()["data"]["items"] == []
    public = newcomer.get(PREFIX + "/companies/public-search", params={"q": "本地农事"})
    assert public.status_code == 200, public.text
    assert all(
        set(r) <= {"organization_id", "name", "public_summary"} for r in public.json()["data"]["items"]
    )
    assert (
        newcomer.post(
            PREFIX + "/auth/company-context", json={"organization_id": I["organization_id"]}
        ).status_code
        == 403
    )
    join = newcomer.post(
        PREFIX + "/companies/" + I["organization_id"] + "/join-requests", json=command(note="申请本地演练")
    )
    assert join.status_code == 201, join.text
    request = join.json()["data"]
    admin = TestClient(app)
    token = admin.post(PREFIX + "/auth/local-session", json={"profile": "admin"}).json()["data"][
        "access_token"
    ]
    admin.headers["Authorization"] = "Bearer " + token
    admin.headers["Authorization"] = (
        "Bearer "
        + admin.post(PREFIX + "/auth/company-context", json={"organization_id": I["organization_id"]}).json()[
            "data"
        ]["access_token"]
    )
    decided = post(
        admin,
        f"/join-requests/{request['request_id']}/decision",
        command(expected_version=1, reason="已核对身份", decision="APPROVED"),
        200,
    )
    assert decided["status"] == "APPROVED"
    newcontext = newcomer.post(
        PREFIX + "/auth/company-context", json={"organization_id": I["organization_id"]}
    )
    assert newcontext.status_code == 200, newcontext.text
    newcomer.headers["Authorization"] = "Bearer " + newcontext.json()["data"]["access_token"]
    bootstrap = newcomer.get(ORG_PATH + "/bootstrap").json()["data"]
    assert bootstrap["units"] == [] and bootstrap["member"]["scope_mode"] == "SCOPED"
    assert newcomer.get(ORG_PATH + "/units/" + I["unit_a_id"] + "/workspace").status_code == 404


def test_company_photo_read_sharing_and_auto_assignment(database, tmp_path):
    outsider = str(uuid4())
    owner_path = ROOT / ".local/farm-dev/owner-dsn"
    with psycopg.connect(owner_path.read_text()) as c:
        c.execute(
            "INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,%s)", (outsider, "仅B塘成员")
        )
        member = c.execute(
            """INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode)
VALUES(%s,%s,'FARMER','SCOPED') RETURNING membership_id""",
            (I["organization_id"], outsider),
        ).fetchone()[0]
        c.execute(
            """INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by)
VALUES(%s,%s,%s,%s)""",
            (I["organization_id"], member, I["unit_b_id"], LOCAL_PROFILES["admin"]),
        )
    app = create_farm_app(
        database,
        private_storage_root=tmp_path,
        local_test_mode=True,
        local_profiles={**LOCAL_PROFILES, "outsider": outsider},
    )
    clients = {}
    for profile in ["farmer", "admin", "reviewer", "outsider"]:
        c = TestClient(app)
        c.headers["Authorization"] = (
            "Bearer "
            + c.post(PREFIX + "/auth/local-session", json={"profile": profile}).json()["data"]["access_token"]
        )
        c.headers["Authorization"] = (
            "Bearer "
            + c.post(PREFIX + "/auth/company-context", json={"organization_id": I["organization_id"]}).json()[
                "data"
            ]["access_token"]
        )
        clients[profile] = c
    image = Image.new("RGB", (20, 10), "red")
    out = io.BytesIO()
    image.save(out, format="PNG")
    asset = upload(clients["farmer"], out.getvalue())
    unassigned = post(
        clients["farmer"],
        "/photos",
        command(asset_id=asset, capture_kind="CAMERA", capture_at="2026-10-15T09:00:00+08:00"),
    )
    assert clients["outsider"].get(ORG_PATH + f"/photos/{unassigned['photo_id']}").status_code == 200
    assert any(
        row["photo_id"] == unassigned["photo_id"]
        for row in clients["outsider"]
        .get(ORG_PATH + "/photos", params={"limit": 200})
        .json()["data"]["items"]
    )
    assert clients["reviewer"].get(ORG_PATH + f"/photos/{unassigned['photo_id']}").status_code == 200
    u = unit(clients)
    s, _ = stock(clients, u)
    lon = 130 + int(uuid4().hex[:8], 16) / 2**32
    polygon = [[lon, 30.0], [lon + 0.001, 30.0], [lon + 0.001, 30.001], [lon, 30.001], [lon, 30.0]]
    post(
        clients["admin"],
        f"/units/{u}/geometry-versions",
        command(
            expected_version=1,
            coordinate_system="WGS84",
            polygon=polygon,
            source="本地测试坐标，不代表现场",
            valid_from="2026-10-15T00:00:00+08:00",
            accuracy_m="1",
        ),
        200,
    )
    automatic = post(
        clients["farmer"],
        "/photos",
        command(
            asset_id=asset,
            capture_kind="CAMERA",
            capture_at="2026-10-15T09:00:00+08:00",
            time_source="DEVICE",
            latitude=30.0005,
            longitude=lon + 0.0005,
            coordinate_system="WGS84",
            accuracy_m="2",
        ),
    )
    assert automatic["assignment_state"] == "UNIT_CYCLE"
    detail = clients["farmer"].get(ORG_PATH + f"/photos/{automatic['photo_id']}").json()["data"]
    assert detail["cycle_id"] == s["cycle_id"]
    assert len(detail["batch_contexts"]) == 1
    post(
        clients["farmer"],
        f"/photos/{automatic['photo_id']}/corrections",
        command(
            expected_version=1, expected_assignment_version=1, reason="人工撤回归属", clear_assignment=True
        ),
        200,
    )
    detail = clients["farmer"].get(ORG_PATH + f"/photos/{automatic['photo_id']}").json()["data"]
    assert detail["method"] == "MANUAL" and detail["assignment_state"] == "UNASSIGNED"


def test_attachment_only_does_not_duplicate_quantity_and_stock_correction(clients):
    s, original = stock(clients)
    original["count"] = "90"
    corrected = post(
        clients["farmer"],
        f"/records/{s['record_id']}/corrections",
        command(expected_version=1, reason="放苗数修正", production=original),
        200,
    )
    assert corrected["revision"] == 2
    image = Image.new("RGB", (10, 10), "blue")
    out = io.BytesIO()
    image.save(out, format="PNG")
    asset = upload(clients["farmer"], out.getvalue())
    post(
        clients["farmer"],
        f"/records/{s['record_id']}/corrections",
        command(expected_version=2, reason="后补附件", mode="ATTACHMENTS_ONLY", append_asset_ids=[asset]),
        200,
    )
    trace = clients["farmer"].get(ORG_PATH + f"/batches/{s['batch_id']}").json()["data"]
    u = trace["cycles"][0]["unit_id"]
    assert (
        clients["farmer"].get(ORG_PATH + f"/units/{u}/workspace").json()["data"]["quantity"]["count"]
        == "90.000"
    )
    history = clients["farmer"].get(ORG_PATH + f"/records/{s['record_id']}/revisions").json()["data"]["items"]
    assert len(history) == 3


def test_inventory_purchase_transfer_and_wrong_return_reference(clients):
    admin = clients["admin"]
    purchase = post(
        admin,
        "/inventory/documents",
        command(
            document_type="PURCHASE",
            occurred_at="2026-10-15T07:00:00+08:00",
            lines=[
                {"lot_id": I["lot_id"], "quantity_kg": "200", "to_warehouse_id": I["company_warehouse_id"]}
            ],
        ),
    )
    transfer = post(
        admin,
        "/inventory/documents",
        command(
            document_type="TRANSFER",
            occurred_at="2026-10-15T07:30:00+08:00",
            lines=[
                {
                    "lot_id": I["lot_id"],
                    "quantity_kg": "100",
                    "from_warehouse_id": I["company_warehouse_id"],
                    "to_warehouse_id": I["base_warehouse_id"],
                }
            ],
        ),
    )
    ledger = admin.get(
        ORG_PATH + "/inventory/ledger", params={"revision_id": transfer["revision_id"]}
    ).json()["data"]["items"]
    entries = [e for e in ledger if e["revision_id"] == transfer["revision_id"]]
    assert len(entries) == 2 and sum(Decimal(e["quantity_delta_kg"]) for e in entries) == 0
    invalid = admin.post(
        ORG_PATH + "/inventory/documents",
        json=command(
            document_type="RETURN",
            occurred_at="2026-10-15T09:30:00+08:00",
            lines=[
                {
                    "lot_id": I["lot_id"],
                    "quantity_kg": "2",
                    "to_warehouse_id": I["company_warehouse_id"],
                    "return_issue_line_id": purchase["line_ids"][0],
                    "return_issue_revision_id": purchase["revision_id"],
                }
            ],
        ),
    )
    assert invalid.status_code == 422


def test_keyset_paging_bound_to_actor_and_filters(clients):
    s, _ = stock(clients)
    trace = clients["farmer"].get(ORG_PATH + f"/batches/{s['batch_id']}").json()["data"]
    u = trace["cycles"][0]["unit_id"]
    for count in ["1", "2", "3"]:
        event(clients, "MORTALITY", s["cycle_id"], count=count)
    first = clients["farmer"].get(ORG_PATH + "/production/events", params={"unit_id": u, "limit": 2})
    assert first.status_code == 200, first.text
    page = first.json()["data"]
    assert len(page["items"]) == 2 and page["has_more"] and page["next_cursor"]
    second = clients["farmer"].get(
        ORG_PATH + "/production/events", params={"unit_id": u, "limit": 2, "cursor": page["next_cursor"]}
    )
    assert second.status_code == 200, second.text
    page2 = second.json()["data"]
    assert len(page2["items"]) == 2 and not page2["has_more"]
    assert not ({x["record_id"] for x in page["items"]} & {x["record_id"] for x in page2["items"]})
    assert (
        clients["reviewer"]
        .get(
            ORG_PATH + "/production/events", params={"unit_id": u, "limit": 2, "cursor": page["next_cursor"]}
        )
        .status_code
        == 409
    )
    assert (
        clients["farmer"]
        .get(
            ORG_PATH + "/production/events",
            params={"event_type": "MORTALITY", "limit": 2, "cursor": page["next_cursor"]},
        )
        .status_code
        == 409
    )


def test_append_attachment_to_closed_cycle_keeps_lifecycle(clients):
    s, _ = stock(clients)
    closed = event(clients, "CLOSE_CYCLE", s["cycle_id"])
    image = Image.new("RGB", (10, 10), "blue")
    out = io.BytesIO()
    image.save(out, format="PNG")
    asset = upload(clients["farmer"], out.getvalue())
    post(
        clients["farmer"],
        f"/records/{closed['record_id']}/corrections",
        command(
            expected_version=1, reason="结束现场照片后补", mode="ATTACHMENTS_ONLY", append_asset_ids=[asset]
        ),
        200,
    )
    detail = clients["farmer"].get(ORG_PATH + f"/batches/{s['batch_id']}").json()["data"]
    assert detail["batch"]["status"] == "COMPLETED" and detail["cycles"][0]["state"] == "CLOSED"


def test_action_override_enforced_and_only_company_head_can_manage(clients):
    admin = clients["admin"]
    farmer = clients["farmer"]
    members = admin.get(ORG_PATH + "/members", params={"limit": 200}).json()["data"]["items"]
    member = next(r for r in members if r["user_id"] == LOCAL_PROFILES["farmer"])
    permission = admin.get(ORG_PATH + f"/members/{member['membership_id']}/permissions").json()["data"]
    data = post_permission(
        admin,
        member["membership_id"],
        permission["version"],
        [
            {"permission_code": "production.stock", "allowed": False},
            {"permission_code": "inventory.purchase", "allowed": True},
        ],
    )
    try:
        denied = farmer.post(
            ORG_PATH + "/production/events",
            json=command(
                event_type="STOCK",
                unit_id=I["unit_b_id"],
                species_id=I["species_id"],
                count="1",
                occurred_at="2026-10-15T08:00:00+08:00",
            ),
        )
        assert denied.status_code == 403
        granted = post(
            farmer,
            "/inventory/documents",
            command(
                document_type="PURCHASE",
                occurred_at="2026-10-15T08:00:00+08:00",
                lines=[
                    {"lot_id": I["lot_id"], "quantity_kg": "1", "to_warehouse_id": I["base_warehouse_id"]}
                ],
            ),
        )
        assert granted["effect_status"] == "POSTED"
        assert farmer.get(ORG_PATH + "/permissions").status_code == 403
        escalated = admin.put(
            ORG_PATH + f"/members/{member['membership_id']}/permissions",
            json=command(
                expected_version=data["version"],
                grants=[{"permission_code": "members.permission_manage", "allowed": True}],
            ),
        )
        assert escalated.status_code == 422
        stale = admin.put(
            ORG_PATH + f"/members/{member['membership_id']}/permissions",
            json=command(expected_version=permission["version"], grants=[]),
        )
        assert stale.status_code == 409
    finally:
        current = admin.get(ORG_PATH + f"/members/{member['membership_id']}/permissions").json()["data"]
        post_permission(admin, member["membership_id"], current["version"], permission["grants"])


def post_permission(client, membership_id, version, grants):
    response = client.put(
        ORG_PATH + f"/members/{membership_id}/permissions",
        json=command(expected_version=version, grants=grants),
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_review_attachment_access_and_close_content_correction(clients):
    s, _ = stock(clients)
    closed = event(clients, "CLOSE_CYCLE", s["cycle_id"])
    original = clients["farmer"].get(ORG_PATH + f"/records/{closed['record_id']}").json()["data"]["payload"]
    original["note"] = "更正结束说明"
    corrected = post(
        clients["farmer"],
        f"/records/{closed['record_id']}/corrections",
        command(expected_version=1, reason="修正说明", production=original),
        200,
    )
    assert corrected["revision"] == 2
    image = Image.new("RGB", (10, 10), "blue")
    out = io.BytesIO()
    image.save(out, format="PNG")
    asset = upload(clients["farmer"], out.getvalue())
    post(
        clients["farmer"],
        f"/records/{closed['record_id']}/corrections",
        command(expected_version=2, reason="现场照片后补", mode="ATTACHMENTS_ONLY", append_asset_ids=[asset]),
        200,
    )
    access = post(clients["reviewer"], f"/media/{asset}/access-url", {}, 200)
    assert download_media(clients["reviewer"], access).status_code == 200


def test_void_issue_preserves_downstream_usage_and_reports_difference(clients):
    s, _ = stock(clients)
    trace = clients["farmer"].get(ORG_PATH + f"/batches/{s['batch_id']}").json()["data"]
    u = trace["cycles"][0]["unit_id"]
    issued = post(
        clients["farmer"],
        "/inventory/documents",
        command(
            document_type="ISSUE",
            occurred_at="2026-10-15T08:00:00+08:00",
            lines=[
                {
                    "lot_id": I["lot_id"],
                    "quantity_kg": "100",
                    "from_warehouse_id": I["base_warehouse_id"],
                    "recipient_unit_id": u,
                }
            ],
        ),
    )
    event(
        clients,
        "FEED",
        s["cycle_id"],
        feeds=[
            {
                "issue_line_id": issued["line_ids"][0],
                "source_binding_revision_id": issued["revision_id"],
                "lot_id": I["lot_id"],
                "quantity_kg": "60",
            }
        ],
    )
    voided = post(
        clients["farmer"],
        f"/records/{issued['record_id']}/voids",
        command(expected_version=1, reason="误领料单撤销"),
        200,
    )
    assert any(d["reason_code"] == "MATERIAL_USE_EXCEEDS_ISSUE" for d in voided["discrepancies"])
    summary = (
        clients["farmer"]
        .get(ORG_PATH + "/material-destination-summary", params={"issue_line_id": issued["line_ids"][0]})
        .json()["data"]["items"][0]
    )
    assert (
        summary["issued_kg"] == "0" and summary["used_kg"] == "60.000" and summary["unused_kg"] == "-60.000"
    )


def test_reversed_transfer_checks_old_cycle_and_preserves_unresolved_source(clients):
    a, _ = stock(clients, count="500")
    b = unit(clients)
    c = unit(clients)
    d = unit(clients)
    first = post(
        clients["farmer"],
        "/production/events",
        command(
            event_type="TRANSFER",
            occurred_at="2026-10-15T09:00:00+08:00",
            source={"cycle_id": a["cycle_id"], "count": "100"},
            destinations=[{"unit_id": b, "count": "100"}],
        ),
    )
    bc = clients["farmer"].get(ORG_PATH + f"/units/{b}/workspace").json()["data"]["current_cycle"]["cycle_id"]
    post(
        clients["farmer"],
        "/production/events",
        command(
            event_type="TRANSFER",
            occurred_at="2026-10-15T10:00:00+08:00",
            source={"cycle_id": bc, "count": "80"},
            destinations=[{"unit_id": c, "count": "80"}],
        ),
    )
    original = clients["farmer"].get(ORG_PATH + f"/records/{first['record_id']}").json()["data"]["payload"]
    original["destinations"] = [{"unit_id": d, "count": "100"}]
    correction = post(
        clients["farmer"],
        f"/records/{first['record_id']}/corrections",
        command(expected_version=1, reason="第一笔实际转入D塘", production=original),
        200,
    )
    reasons = {x["reason_code"] for x in correction["discrepancies"]}
    assert "REVERSED_SOURCE_BALANCE_NEGATIVE" in reasons and "DOWNSTREAM_LINEAGE_SOURCE_CHANGED" in reasons
    cstate = clients["farmer"].get(ORG_PATH + f"/units/{c}/workspace").json()["data"]
    assert cstate["quantity"]["count"] == "80.000" and len(cstate["source_batches"]) == 1


def test_iam_station_scope_intersects_company_wide_farm_membership(database, tmp_path):
    from huahai_iot_farm import FarmService, PostgresFarmRepository

    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as c:
        station = str(uuid4())
        group = str(uuid4())
        u = str(uuid4())
        c.execute(
            """INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type)
VALUES(%s,%s,%s,'不能泄露的B基地','AQUACULTURE')""",
            (station, I["organization_id"], "S-" + station),
        )
        c.execute(
            """UPDATE iot.stations SET status='ACTIVE',source_type='TEST_GENERATOR',data_truth='TEST_ONLY'
WHERE station_id=%s""",
            (station,),
        )
        c.execute(
            """INSERT INTO farm.management_groups(group_id,organization_id,station_id,name)
VALUES(%s,%s,%s,'B组')""",
            (group, I["organization_id"], station),
        )
        c.execute(
            """INSERT INTO
farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name)
VALUES(%s,%s,%s,%s,'POND','B塘')""",
            (u, I["organization_id"], station, group),
        )
    service = FarmService(PostgresFarmRepository(database), private_storage_root=tmp_path)
    bootstrap = service.run(
        {"user_id": LOCAL_PROFILES["admin"], "iam_stations": [I["station_id"]]},
        I["organization_id"],
        service.bootstrap,
    )
    assert all(row["station_id"] == I["station_id"] for row in bootstrap["stations"])
    assert all(row["station_id"] == I["station_id"] for row in bootstrap["groups"])
    assert all(row["station_id"] == I["station_id"] for row in bootstrap["units"])


def test_iam_company_switch_does_not_mint_farmer_credentials(database, tmp_path):
    user_id = str(uuid4())
    admin_id = str(uuid4())
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as c:
        c.execute(
            """INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash)
VALUES(%s,%s,'独立IAM范围测试','$argon2id$unusable-test-hash')""",
            (admin_id, "farm-scope-" + admin_id),
        )
        c.execute(
            """INSERT INTO farm.business_users(user_id,display_name,linked_admin_user_id)
VALUES(%s,'IAM关联操作者',%s)""",
            (user_id, admin_id),
        )
        for org in [I["organization_id"], I["other_organization_id"]]:
            c.execute(
                """INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode)
VALUES(%s,%s,'COMPANY_ADMIN','ALL_COMPANY')""",
                (org, user_id),
            )
    app = create_farm_app(
        database,
        private_storage_root=tmp_path,
        iam_authenticator=lambda request, write: {
            "admin_user_id": admin_id,
            "organization_ids": [I["organization_id"]],
            "station_ids": [I["station_id"]],
        },
    )
    client = TestClient(app)
    denied = client.post(
        PREFIX + "/auth/company-context", json={"organization_id": I["other_organization_id"]}
    )
    assert denied.status_code == 403
    accepted = client.post(PREFIX + "/auth/company-context", json={"organization_id": I["organization_id"]})
    assert accepted.status_code == 200, accepted.text
    assert (
        accepted.json()["data"]["token_type"] == "IAM_COOKIE"
        and "access_token" not in accepted.json()["data"]
    )
    bootstrap = client.get(ORG_PATH + "/bootstrap")
    assert bootstrap.status_code == 200, bootstrap.text
    assert all(row["station_id"] == I["station_id"] for row in bootstrap.json()["data"]["units"])


def test_retracted_photo_cannot_be_accessed_through_active_attachment(clients):
    image = Image.new("RGB", (10, 10), "blue")
    out = io.BytesIO()
    image.save(out, format="PNG")
    asset = upload(clients["farmer"], out.getvalue())
    photo = post(clients["farmer"], "/photos", command(asset_id=asset, capture_kind="CAMERA"))
    s, _ = stock(clients)
    event(clients, "MORTALITY", s["cycle_id"], count="1", attachments=[asset])
    post(
        clients["farmer"],
        f"/photos/{photo['photo_id']}/voids",
        command(expected_version=1, reason="撤销该原件"),
        200,
    )
    assert clients["farmer"].post(ORG_PATH + f"/media/{asset}/access-url", json={}).status_code == 404
    assert clients["reviewer"].post(ORG_PATH + f"/media/{asset}/access-url", json={}).status_code == 404


def test_close_time_can_be_corrected_later_without_new_round(clients):
    s, _ = stock(clients)
    closed = event(clients, "CLOSE_CYCLE", s["cycle_id"])
    original = clients["farmer"].get(ORG_PATH + f"/records/{closed['record_id']}").json()["data"]["payload"]
    original["occurred_at"] = "2026-10-15T11:00:00+08:00"
    corrected = post(
        clients["farmer"],
        f"/records/{closed['record_id']}/corrections",
        command(expected_version=1, reason="实际结束晚一小时", production=original),
        200,
    )
    assert corrected["revision"] == 2
    trace = clients["farmer"].get(ORG_PATH + f"/batches/{s['batch_id']}").json()["data"]
    assert trace["batch"]["status"] == "COMPLETED"
    assert trace["cycles"][0]["closed_at"].startswith("2026-10-15T03:00:00")


def test_trusted_platform_can_manage_permissions_without_company_membership(database, tmp_path):
    admin_id = str(uuid4())
    business_id = str(uuid4())
    member_id = str(uuid4())
    target_id = str(uuid4())
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as c:
        c.execute(
            """INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash)
VALUES(%s,%s,'平台权限测试','$argon2id$unusable-test-hash')""",
            (admin_id, "farm-super-" + admin_id),
        )
        c.execute(
            """INSERT INTO farm.business_users(user_id,display_name,linked_admin_user_id)
VALUES(%s,'平台业务操作者',%s)""",
            (business_id, admin_id),
        )
        c.execute(
            "INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'另一公司成员')", (target_id,)
        )
        c.execute(
            """INSERT INTO
farm.company_memberships(membership_id,organization_id,user_id,role_code,scope_mode)
VALUES(%s,%s,%s,'FARMER','SCOPED')""",
            (member_id, I["other_organization_id"], target_id),
        )
    app = create_farm_app(
        database,
        private_storage_root=tmp_path,
        iam_authenticator=lambda request, write: {
            "admin_user_id": admin_id,
            "organization_ids": None,
            "station_ids": None,
            "platform_super_admin": True,
        },
    )
    client = TestClient(app)
    other = PREFIX + "/organizations/" + I["other_organization_id"]
    bootstrap = client.get(other + "/bootstrap")
    assert bootstrap.status_code == 200, bootstrap.text
    management = bootstrap.json()["data"]["member"]
    assert management["role_code"] == "PERMISSION_OWNER" and management["scope_mode"] == "SCOPED"
    assert "members.permission_manage" in management["permissions"]
    assert not (
        {
            "production.stock",
            "inventory.purchase",
            "templates.create",
            "templates.publish",
            "formulas.configure",
        }
        & set(management["permissions"])
    )
    assert bootstrap.json()["data"]["units"] == []
    assert client.get(other + "/permission-resources").status_code == 200
    assert (
        client.post(
            PREFIX + "/auth/company-context", json={"organization_id": I["other_organization_id"]}
        ).status_code
        == 200
    )
    members = client.get(other + "/members")
    assert members.status_code == 200, members.text
    state = client.get(other + f"/members/{member_id}/permissions")
    assert state.status_code == 200, state.text
    update = client.put(
        other + f"/members/{member_id}/permissions",
        json=command(
            expected_version=state.json()["data"]["version"],
            grants=[{"permission_code": "production.stock", "allowed": False}],
        ),
    )
    assert update.status_code == 200, update.text
    # 可信平台例外仅限人员/权限管理，不变成普通农事操作豁免。
    assert client.get(other + "/production/events").status_code == 403
    assert client.get(other + "/inventory/documents").status_code == 403
    assert client.get(PREFIX + "/me/companies").status_code == 200
    # 平台账号已有明确业务成员时，bootstrap保留真实role/scope/version而非管理上下文伪授。
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as c:
        real_member = c.execute(
            "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) VALUES(%s,%s,'FARMER','SCOPED') RETURNING membership_id",
            (I["organization_id"], business_id),
        ).fetchone()[0]
        c.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) VALUES(%s,%s,%s,%s)",
            (I["organization_id"], real_member, I["unit_a_id"], business_id),
        )
    real = client.get(ORG_PATH + "/bootstrap")
    assert real.status_code == 200, real.text
    real = real.json()["data"]
    assert real["member"]["role_code"] == "FARMER" and real["member"]["scope_mode"] == "SCOPED"
    assert "production.stock" in real["member"]["permissions"]
    assert {row["unit_id"] for row in real["units"]} == {I["unit_a_id"]}
    assert client.get(ORG_PATH + f"/units/{I['unit_a_id']}/workspace").status_code == 200
    assert client.get(ORG_PATH + f"/units/{I['unit_b_id']}/workspace").status_code == 404


def test_unknown_count_is_not_reported_as_precise_balance(clients):
    s, _ = stock(clients, count="100")
    event(clients, "HARVEST", s["cycle_id"], weight_kg="10")
    trace = clients["farmer"].get(ORG_PATH + f"/batches/{s['batch_id']}").json()["data"]
    u = trace["cycles"][0]["unit_id"]
    quantity = clients["farmer"].get(ORG_PATH + f"/units/{u}/workspace").json()["data"]["quantity"]
    assert (
        quantity["count"] is None
        and not quantity["count_is_complete"]
        and quantity["known_count_delta"] == "100.000"
    )


def test_additive_structure_preview_apply_atomic_and_replayed(clients):
    g = str(uuid4())
    u = str(uuid4())
    draft = post(
        clients["admin"],
        "/structure/preview",
        command(
            groups=[{"group_id": g, "station_id": I["station_id"], "name": "批量预览新组"}],
            units=[{"unit_id": u, "group_id": g, "name": "批量预览新塘", "unit_type": "POND"}],
        ),
        200,
    )
    assert draft["deletions"] == [] and draft["version"] == 1
    assert clients["admin"].get(ORG_PATH + f"/units/{u}/workspace").status_code == 404
    body = command(preview_id=draft["preview_id"], expected_version=1)
    applied = post(clients["admin"], "/structure/apply", body, 200)
    assert applied["state"] == "APPLIED"
    assert clients["admin"].get(ORG_PATH + f"/units/{u}/workspace").status_code == 200
    assert post(clients["admin"], "/structure/apply", body, 200)["replayed"]
    assert (
        clients["admin"]
        .post(ORG_PATH + "/structure/apply", json=command(preview_id=draft["preview_id"], expected_version=1))
        .status_code
        == 409
    )
    invalid = clients["admin"].post(
        ORG_PATH + "/structure/preview",
        json=command(
            groups=[{"group_id": str(uuid4()), "station_id": I["other_station_id"], "name": "拒绝跨公司新增"}]
        ),
    )
    assert invalid.status_code == 404


def test_site_timezone_change_freezes_existing_business_dates(clients):
    station = str(uuid4())
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as c:
        c.execute(
            """INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type)
VALUES(%s,%s,%s,'时区演练基地','AQUACULTURE')""",
            (station, I["organization_id"], "TZ-" + station),
        )
        c.execute(
            """UPDATE iot.stations SET status='ACTIVE',source_type='TEST_GENERATOR',data_truth='TEST_ONLY'
WHERE station_id=%s""",
            (station,),
        )
    endpoint = ORG_PATH + f"/stations/{station}/settings"
    setting = clients["admin"].put(endpoint, json=command(expected_version=0, business_timezone="UTC"))
    assert setting.status_code == 200, setting.text
    group = post(clients["admin"], "/groups", command(station_id=station, name="时区组"))["group_id"]
    u = post(clients["admin"], "/units", command(group_id=group, name="时区塘", unit_type="POND"))["unit_id"]
    s = post(
        clients["admin"],
        "/production/events",
        command(
            event_type="STOCK",
            unit_id=u,
            species_id=I["species_id"],
            count="10",
            occurred_at="2026-10-15T23:00:00+00:00",
        ),
    )
    updated = clients["admin"].put(
        endpoint, json=command(expected_version=1, business_timezone="Asia/Shanghai")
    )
    assert updated.status_code == 200, updated.text
    old = clients["admin"].get(ORG_PATH + f"/records/{s['record_id']}").json()["data"]
    assert old["current_revision"]["business_date"] == "2026-10-15"
    mortality = post(
        clients["admin"],
        "/production/events",
        command(
            event_type="MORTALITY", cycle_id=s["cycle_id"], count="1", occurred_at="2026-10-15T23:30:00+00:00"
        ),
    )
    new = clients["admin"].get(ORG_PATH + f"/records/{mortality['record_id']}").json()["data"]
    assert new["current_revision"]["business_date"] == "2026-10-16"
    assert (
        clients["admin"]
        .put(endpoint, json=command(expected_version=2, business_timezone="MadeUp/NoTimezone"))
        .status_code
        == 422
    )


def test_void_initial_stock_with_no_downstream_restores_empty_and_preserves_photo(clients):
    s, original = stock(clients)
    trace = clients["farmer"].get(ORG_PATH + f"/batches/{s['batch_id']}").json()["data"]
    u = trace["cycles"][0]["unit_id"]
    image = Image.new("RGB", (10, 10), "yellow")
    out = io.BytesIO()
    image.save(out, format="PNG")
    asset = upload(clients["farmer"], out.getvalue())
    photo = post(
        clients["farmer"],
        "/photos",
        command(asset_id=asset, capture_kind="CAMERA", capture_at="2026-10-15T09:00:00+08:00"),
    )
    post(
        clients["farmer"],
        f"/photos/{photo['photo_id']}/corrections",
        command(
            expected_version=1,
            expected_assignment_version=1,
            reason="关联该轮现场",
            unit_id=u,
            cycle_id=s["cycle_id"],
        ),
        200,
    )
    body = command(expected_version=1, reason="首次放苗完全误填")
    result = post(clients["farmer"], f"/records/{s['record_id']}/voids", body, 200)
    assert result["effect_status"] == "VOIDED"
    assert post(clients["farmer"], f"/records/{s['record_id']}/voids", body, 200)["replayed"]
    workspace = clients["farmer"].get(ORG_PATH + f"/units/{u}/workspace").json()["data"]
    assert workspace["current_cycle"] is None
    trace = clients["farmer"].get(ORG_PATH + f"/batches/{s['batch_id']}").json()["data"]
    assert trace["batch"]["status"] == "CANCELLED" and trace["cycles"][0]["state"] == "VOIDED"
    assert any(e["action"] == "AUTO_CANCEL" for e in trace["lifecycle_events"])
    archived = clients["farmer"].get(ORG_PATH + f"/photos/{photo['photo_id']}").json()["data"]
    assert archived["cycle_id"] == s["cycle_id"] and archived["batch_contexts"]
    late = clients["farmer"].post(
        ORG_PATH + "/production/events",
        json=command(
            event_type="MORTALITY", cycle_id=s["cycle_id"], count="1", occurred_at="2026-10-15T09:00:00+08:00"
        ),
    )
    assert late.status_code == 409 and late.json()["error"]["reason_code"] == "DEPENDENCY_VOIDED"
    reattempt = post(clients["farmer"], "/production/events", original)
    assert reattempt["record_id"] == s["record_id"] and reattempt["replayed"]
    new, _ = stock(clients, u, "2026-10-15T11:00:00+08:00")
    assert new["cycle_id"] != s["cycle_id"]


def test_void_initial_stock_with_downstream_retains_facts_and_discrepancy(clients):
    s, _ = stock(clients)
    event(clients, "MORTALITY", s["cycle_id"], count="1")
    result = post(
        clients["farmer"],
        f"/records/{s['record_id']}/voids",
        command(expected_version=1, reason="放苗误填但已有现场后续事实"),
        200,
    )
    assert any(
        d["reason_code"] == "INITIAL_SOURCE_VOIDED_WITH_DOWNSTREAM_FACTS" for d in result["discrepancies"]
    )
    trace = clients["farmer"].get(ORG_PATH + f"/batches/{s['batch_id']}").json()["data"]
    assert trace["batch"]["status"] == "ACTIVE" and trace["cycles"][0]["state"] == "OPEN"


def test_upload_ticket_expires_and_can_renew_same_asset(clients):
    image = Image.new("RGB", (10, 10), "purple")
    out = io.BytesIO()
    image.save(out, format="PNG")
    content = out.getvalue()
    body = {"client_asset_id": str(uuid4()), "content_type": "image/png", "byte_size": len(content)}
    ticket = post(clients["farmer"], "/media/upload-tickets", body)
    owner = Path(os.environ.get("HUAI_FARM_REHEARSAL_OWNER_DSN_FILE", ROOT / ".local/farm-dev/owner-dsn"))
    with psycopg.connect(owner.read_text()) as c:
        c.execute(
            "UPDATE farm.media_assets SET upload_expires_at=now()-interval '1 minute' WHERE asset_id=%s",
            (ticket["asset_id"],),
        )
    assert (
        clients["farmer"]
        .put(ticket["upload_url"], content=content, headers={"Content-Type": "image/png"})
        .status_code
        == 409
    )
    renewed = post(clients["farmer"], "/media/upload-tickets", body)
    assert renewed["asset_id"] == ticket["asset_id"]
    assert (
        clients["farmer"]
        .put(renewed["upload_url"], content=content, headers={"Content-Type": "image/png"})
        .status_code
        == 200
    )
    completed = post(
        clients["farmer"],
        f"/media/{ticket['asset_id']}/complete",
        command(sha256=hashlib.sha256(content).hexdigest()),
        200,
    )
    assert completed["upload_state"] == "VERIFIED"


def test_multiple_feeds_same_day_are_distinct_and_retry_is_single_fact(clients):
    s, _ = stock(clients)
    trace = clients["farmer"].get(ORG_PATH + f"/batches/{s['batch_id']}").json()["data"]
    u = trace["cycles"][0]["unit_id"]
    issued = post(
        clients["farmer"],
        "/inventory/documents",
        command(
            document_type="ISSUE",
            occurred_at="2026-10-15T08:00:00+08:00",
            lines=[
                {
                    "lot_id": I["lot_id"],
                    "quantity_kg": "100",
                    "from_warehouse_id": I["base_warehouse_id"],
                    "recipient_unit_id": u,
                }
            ],
        ),
    )
    bodies = []
    for hour, amount in [(9, "20"), (10, "30")]:
        body = command(
            event_type="FEED",
            cycle_id=s["cycle_id"],
            occurred_at=f"2026-10-15T{hour:02d}:00:00+08:00",
            feeds=[
                {
                    "issue_line_id": issued["line_ids"][0],
                    "source_binding_revision_id": issued["revision_id"],
                    "lot_id": I["lot_id"],
                    "quantity_kg": amount,
                }
            ],
        )
        post(clients["farmer"], "/production/events", body)
        bodies.append(body)
    assert post(clients["farmer"], "/production/events", bodies[0])["replayed"]
    rows = clients["farmer"].get(ORG_PATH + f"/units/{u}/daily-totals").json()["data"]["items"]
    feeding = next(row for row in rows if row["event_type"] == "FEED")
    assert feeding["event_count"] == 2 and feeding["feed_kg"] == "50.000"
    assert all(row["feed_kg"] is None for row in rows if row["event_type"] != "FEED")


def test_photo_metadata_revision_enables_auto_archive_without_overwriting_original(clients):
    u = unit(clients)
    s, _ = stock(clients, u)
    lon = 140 + int(uuid4().hex[:8], 16) / 2**32
    polygon = [[lon, 31], [lon + 0.001, 31], [lon + 0.001, 31.001], [lon, 31.001], [lon, 31]]
    post(
        clients["admin"],
        f"/units/{u}/geometry-versions",
        command(
            expected_version=1,
            coordinate_system="WGS84",
            polygon=polygon,
            source="独立修订测试范围",
            valid_from="2026-10-15T00:00:00+08:00",
            accuracy_m="1",
        ),
        200,
    )
    image = Image.new("RGB", (10, 10), "orange")
    out = io.BytesIO()
    image.save(out, format="PNG")
    asset = upload(clients["farmer"], out.getvalue())
    p = post(clients["farmer"], "/photos", command(asset_id=asset, capture_kind="CAMERA"))
    assert p["assignment_state"] == "UNASSIGNED"
    post(
        clients["farmer"],
        f"/photos/{p['photo_id']}/corrections",
        command(
            expected_version=1,
            reason="补足现场时间与定位",
            capture_at="2026-10-15T09:00:00+08:00",
            time_source="USER_REPORTED",
            latitude=31.0005,
            longitude=lon + 0.0005,
            coordinate_system="WGS84",
            accuracy_m="2",
        ),
        200,
    )
    detail = clients["farmer"].get(ORG_PATH + f"/photos/{p['photo_id']}").json()["data"]
    assert (
        detail["assignment_state"] == "UNIT_CYCLE"
        and detail["method"] == "AUTO"
        and detail["cycle_id"] == s["cycle_id"]
    )
    assert (
        detail["original_capture_metadata"]["capture_at"] is None
        and detail["original_capture_metadata"]["latitude"] is None
    )
    assert detail["capture_at"].startswith("2026-10-15T01:00:00")
    history = (
        clients["farmer"].get(ORG_PATH + f"/photos/{p['photo_id']}/content-history").json()["data"]["items"]
    )
    assert (
        len(history) == 2
        and history[0]["effective_capture_at"] is None
        and history[1]["location_override"]["latitude"] == 31.0005
    )


def test_photo_is_retried_when_late_stock_supplies_missing_cycle(clients):
    u = unit(clients)
    lon = 150 + int(uuid4().hex[:8], 16) / 2**32
    polygon = [[lon, 32], [lon + 0.001, 32], [lon + 0.001, 32.001], [lon, 32.001], [lon, 32]]
    post(
        clients["admin"],
        f"/units/{u}/geometry-versions",
        command(
            expected_version=1,
            coordinate_system="WGS84",
            polygon=polygon,
            source="后补轮次自动重试测试",
            valid_from="2026-10-15T00:00:00+08:00",
            accuracy_m="1",
        ),
        200,
    )
    image = Image.new("RGB", (10, 10), "orange")
    out = io.BytesIO()
    image.save(out, format="PNG")
    asset = upload(clients["farmer"], out.getvalue())
    p = post(
        clients["farmer"],
        "/photos",
        command(
            asset_id=asset,
            capture_kind="CAMERA",
            capture_at="2026-10-15T09:00:00+08:00",
            time_source="DEVICE",
            latitude=32.0005,
            longitude=lon + 0.0005,
            coordinate_system="WGS84",
            accuracy_m="2",
        ),
    )
    assert p["assignment_state"] == "UNASSIGNED"
    s, _ = stock(clients, u)
    detail = clients["farmer"].get(ORG_PATH + f"/photos/{p['photo_id']}").json()["data"]
    assert (
        detail["assignment_state"] == "UNIT_CYCLE"
        and detail["cycle_id"] == s["cycle_id"]
        and detail["method"] == "AUTO"
    )
    post(
        clients["farmer"],
        f"/photos/{p['photo_id']}/corrections",
        command(
            expected_version=1,
            expected_assignment_version=detail["assignment_version"],
            reason="人工解除关联",
            clear_assignment=True,
        ),
        200,
    )
    event(clients, "SUPPLEMENT", s["cycle_id"], count="1", batch_id=s["batch_id"])
    detail = clients["farmer"].get(ORG_PATH + f"/photos/{p['photo_id']}").json()["data"]
    assert detail["assignment_state"] == "UNASSIGNED" and detail["method"] == "MANUAL"


def test_company_business_admin_role_does_not_confer_central_owner(database, tmp_path):
    user_id = str(uuid4())
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as c:
        c.execute(
            "INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'普通业务管理员')", (user_id,)
        )
        member = c.execute(
            "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) VALUES(%s,%s,'COMPANY_ADMIN','ALL_COMPANY') RETURNING membership_id",
            (I["organization_id"], user_id),
        ).fetchone()[0]
        # 即使有旧覆盖数据也不能将功能grant变成最高权限资格。
        c.execute(
            "INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,allowed,updated_by) VALUES(%s,%s,'members.permission_manage',true,%s)",
            (I["organization_id"], member, LOCAL_PROFILES["admin"]),
        )
    app = create_farm_app(
        database,
        private_storage_root=tmp_path,
        local_test_mode=True,
        local_profiles={"businessAdmin": user_id},
    )
    client = TestClient(app)
    client.headers["Authorization"] = (
        "Bearer "
        + client.post(PREFIX + "/auth/local-session", json={"profile": "businessAdmin"}).json()["data"][
            "access_token"
        ]
    )
    client.headers["Authorization"] = (
        "Bearer "
        + client.post(
            PREFIX + "/auth/company-context", json={"organization_id": I["organization_id"]}
        ).json()["data"]["access_token"]
    )
    data = client.get(ORG_PATH + "/bootstrap").json()["data"]
    assert not data["member"]["is_company_permission_owner"]
    # 第四期：没有有效任命的 COMPANY_ADMIN 职责按场长算，带上场长管本基地的人的码（members.scope_manage /
    # members.update，“本基地”由 member_authority 闸门另查）；其余只给最高负责人的码照旧没有。
    for code in ["members.permission_manage", "members.reviewer_manage"]:
        assert code not in data["member"]["permissions"]
    assert client.get(ORG_PATH + f"/members/{member}/permissions").status_code == 403
    assert client.put(ORG_PATH + "/reviewers", json=command(user_ids=[])).status_code == 403


def test_rejoin_does_not_restore_previous_member_scopes(database, tmp_path, clients):
    user_id = str(uuid4())
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as c:
        c.execute(
            "INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'重新加入测试成员')", (user_id,)
        )
        member = c.execute(
            "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode,status) VALUES(%s,%s,'FARMER','SCOPED','LEFT') RETURNING membership_id",
            (I["organization_id"], user_id),
        ).fetchone()[0]
        c.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,station_id,granted_by) VALUES(%s,%s,%s,%s)",
            (I["organization_id"], member, I["station_id"], LOCAL_PROFILES["admin"]),
        )
    app = create_farm_app(
        database, private_storage_root=tmp_path, local_test_mode=True, local_profiles={"former": user_id}
    )
    former = TestClient(app)
    former.headers["Authorization"] = (
        "Bearer "
        + former.post(PREFIX + "/auth/local-session", json={"profile": "former"}).json()["data"][
            "access_token"
        ]
    )
    joined = former.post(
        PREFIX + "/companies/" + I["organization_id"] + "/join-requests", json=command(note="重新申请")
    )
    assert joined.status_code == 201, joined.text
    request = joined.json()["data"]
    post(
        clients["admin"],
        f"/join-requests/{request['request_id']}/decision",
        command(expected_version=1, reason="重新确认身份后另授范围", decision="APPROVED"),
        200,
    )
    context = former.post(PREFIX + "/auth/company-context", json={"organization_id": I["organization_id"]})
    assert context.status_code == 200, context.text
    former.headers["Authorization"] = "Bearer " + context.json()["data"]["access_token"]
    assert former.get(ORG_PATH + "/bootstrap").json()["data"]["units"] == []


def scoped_client(database, tmp_path, unit_id):
    user_id = str(uuid4())
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as c:
        c.execute(
            "INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'仅单塘授权成员')", (user_id,)
        )
        membership = c.execute(
            "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) VALUES(%s,%s,'FARMER','SCOPED') RETURNING membership_id",
            (I["organization_id"], user_id),
        ).fetchone()[0]
        c.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) VALUES(%s,%s,%s,%s)",
            (I["organization_id"], membership, unit_id, LOCAL_PROFILES["admin"]),
        )
        # 第三期起养殖员默认不能补苗；这里按个人调整多给，用例仍只核验单塘范围
        c.execute(
            "INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,"
            "allowed,updated_by) VALUES(%s,%s,'production.supplement',true,%s)",
            (I["organization_id"], membership, LOCAL_PROFILES["admin"]),
        )
    app = create_farm_app(
        database, private_storage_root=tmp_path, local_test_mode=True, local_profiles={"scoped": user_id}
    )
    client = TestClient(app)
    client.headers["Authorization"] = (
        "Bearer "
        + client.post(PREFIX + "/auth/local-session", json={"profile": "scoped"}).json()["data"][
            "access_token"
        ]
    )
    client.headers["Authorization"] = (
        "Bearer "
        + client.post(
            PREFIX + "/auth/company-context", json={"organization_id": I["organization_id"]}
        ).json()["data"]["access_token"]
    )
    return client, str(membership)


def test_unit_only_member_can_feed_own_group_allocation_without_group_scope(database, tmp_path, clients):
    s, _ = stock(clients)
    trace = clients["admin"].get(ORG_PATH + f"/batches/{s['batch_id']}").json()["data"]
    u = trace["cycles"][0]["unit_id"]
    client, _ = scoped_client(database, tmp_path, u)
    issue = post(
        clients["admin"],
        "/inventory/documents",
        command(
            document_type="ISSUE",
            occurred_at="2026-10-15T08:00:00+08:00",
            lines=[
                {
                    "lot_id": I["lot_id"],
                    "quantity_kg": "100",
                    "from_warehouse_id": I["base_warehouse_id"],
                    "recipient_group_id": I["group_id"],
                }
            ],
        ),
    )
    allocation = post(
        clients["admin"],
        "/material-allocations",
        command(
            issue_line_id=issue["line_ids"][0],
            source_binding_revision_id=issue["revision_id"],
            occurred_at="2026-10-15T08:30:00+08:00",
            allocations=[{"unit_id": u, "quantity_kg": "20"}],
        ),
    )["records"][0]
    record = post(
        client,
        "/production/events",
        command(
            event_type="FEED",
            cycle_id=s["cycle_id"],
            occurred_at="2026-10-15T09:00:00+08:00",
            feeds=[
                {
                    "issue_line_id": issue["line_ids"][0],
                    "source_binding_revision_id": issue["revision_id"],
                    "allocation_id": allocation["record_id"],
                    "allocation_revision_id": allocation["revision_id"],
                    "lot_id": I["lot_id"],
                    "quantity_kg": "10",
                }
            ],
        ),
    )
    assert record["effect_status"] == "POSTED"
    assert client.get(ORG_PATH + "/groups").json()["data"]["items"] == []
    assert client.get(ORG_PATH + f"/units/{u}/workspace").status_code == 200


def test_success_receipt_replay_rechecks_current_action_and_scope(database, tmp_path, clients):
    u = unit(clients)
    client, membership = scoped_client(database, tmp_path, u)
    original = command(
        event_type="STOCK",
        unit_id=u,
        species_id=I["species_id"],
        count="10",
        occurred_at="2026-10-15T08:00:00+08:00",
    )
    post(client, "/production/events", original)
    state = clients["admin"].get(ORG_PATH + f"/members/{membership}/permissions").json()["data"]
    updated = post_permission(
        clients["admin"],
        membership,
        state["version"],
        [{"permission_code": "production.stock", "allowed": False}],
    )
    assert client.post(ORG_PATH + "/production/events", json=original).status_code == 403
    post_permission(clients["admin"], membership, updated["version"], [])
    assert post(client, "/production/events", original)["replayed"]
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as c:
        c.execute(
            "UPDATE farm.member_scopes SET valid_until=now() WHERE membership_id=%s AND valid_until IS NULL",
            (membership,),
        )
    assert client.post(ORG_PATH + "/production/events", json=original).status_code == 404
    assert client.get(ORG_PATH + "/sync/receipts/" + original["client_command_id"]).status_code == 404


def test_if_match_disagreement_rejected_without_new_revision(clients):
    s, _ = stock(clients)
    body = command(expected_version=1, reason="核对请求版本")
    wrong = clients["farmer"].post(
        ORG_PATH + f"/records/{s['record_id']}/voids", json=body, headers={"If-Match": '"2"'}
    )
    assert wrong.status_code == 422 and wrong.json()["error"]["reason_code"] == "VALIDATION_FAILED"
    assert clients["farmer"].get(ORG_PATH + f"/records/{s['record_id']}").json()["data"]["revision"] == 1
    correct = clients["farmer"].post(
        ORG_PATH + f"/records/{s['record_id']}/voids", json=body, headers={"If-Match": '"1"'}
    )
    assert correct.status_code == 200 and correct.json()["data"]["revision"] == 2


def test_auto_archive_ambiguity_does_not_shrink_to_triggering_actor_scope(database, tmp_path, clients):
    a, _ = stock(clients)
    b, _ = stock(clients)
    a_unit = (
        clients["admin"].get(ORG_PATH + f"/batches/{a['batch_id']}").json()["data"]["cycles"][0]["unit_id"]
    )
    b_unit = (
        clients["admin"].get(ORG_PATH + f"/batches/{b['batch_id']}").json()["data"]["cycles"][0]["unit_id"]
    )
    lon = 160 + int(uuid4().hex[:8], 16) / 2**32
    polygon = [[lon, 33], [lon + 0.001, 33], [lon + 0.001, 33.001], [lon, 33.001], [lon, 33]]
    for u in [a_unit, b_unit]:
        post(
            clients["admin"],
            f"/units/{u}/geometry-versions",
            command(
                expected_version=1,
                coordinate_system="WGS84",
                polygon=polygon,
                source="故意重叠范围核查权限缩减",
                valid_from="2026-10-15T00:00:00+08:00",
                accuracy_m="1",
            ),
            200,
        )
    image = Image.new("RGB", (10, 10), "orange")
    out = io.BytesIO()
    image.save(out, format="PNG")
    asset = upload(clients["admin"], out.getvalue())
    photo = post(
        clients["admin"],
        "/photos",
        command(
            asset_id=asset,
            capture_kind="CAMERA",
            capture_at="2026-10-15T09:00:00+08:00",
            time_source="DEVICE",
            latitude=33.0005,
            longitude=lon + 0.0005,
            coordinate_system="WGS84",
            accuracy_m="2",
        ),
    )
    assert photo["assignment_state"] == "UNASSIGNED"
    client, _ = scoped_client(database, tmp_path, a_unit)
    post(
        client,
        "/production/events",
        command(
            event_type="SUPPLEMENT",
            cycle_id=a["cycle_id"],
            batch_id=a["batch_id"],
            count="1",
            occurred_at="2026-10-15T10:00:00+08:00",
        ),
    )
    detail = clients["admin"].get(ORG_PATH + f"/photos/{photo['photo_id']}").json()["data"]
    assert detail["assignment_state"] == "UNASSIGNED"
    assert client.get(ORG_PATH + f"/photos/{photo['photo_id']}").status_code == 200
    own_asset = upload(client, out.getvalue())
    own = post(
        client,
        "/photos",
        command(
            asset_id=own_asset,
            capture_kind="CAMERA",
            capture_at="2026-10-15T09:00:00+08:00",
            time_source="DEVICE",
            latitude=33.0005,
            longitude=lon + 0.0005,
            coordinate_system="WGS84",
            accuracy_m="2",
        ),
    )
    assert own["assignment_state"] == "UNASSIGNED"
    half = client.post(
        ORG_PATH + f"/photos/{own['photo_id']}/corrections",
        json=command(expected_version=1, reason="拒绝半空经纬度", latitude=None, longitude=1),
    )
    assert half.status_code == 422


def test_own_photo_auto_archives_to_unique_same_company_unit_outside_actor_scope(database, tmp_path, clients):
    a, _ = stock(clients)
    b, _ = stock(clients)
    a_unit = (
        clients["admin"].get(ORG_PATH + f"/batches/{a['batch_id']}").json()["data"]["cycles"][0]["unit_id"]
    )
    b_unit = (
        clients["admin"].get(ORG_PATH + f"/batches/{b['batch_id']}").json()["data"]["cycles"][0]["unit_id"]
    )
    lon = 170 + int(uuid4().hex[:8], 16) / 2**32
    polygon = [[lon, 34], [lon + 0.001, 34], [lon + 0.001, 34.001], [lon, 34.001], [lon, 34]]
    post(
        clients["admin"],
        f"/units/{b_unit}/geometry-versions",
        command(
            expected_version=1,
            coordinate_system="WGS84",
            polygon=polygon,
            source="同公司唯一B塘定位测试",
            valid_from="2026-10-15T00:00:00+08:00",
            accuracy_m="1",
        ),
        200,
    )
    image = Image.new("RGB", (10, 10), "green")
    out = io.BytesIO()
    image.save(out, format="PNG")
    locator = {
        "capture_kind": "CAMERA",
        "capture_at": "2026-10-15T09:00:00+08:00",
        "time_source": "DEVICE",
        "latitude": 34.0005,
        "longitude": lon + 0.0005,
        "coordinate_system": "WGS84",
        "accuracy_m": "2",
    }
    others_asset = upload(clients["admin"], out.getvalue())
    others = post(clients["admin"], "/photos", command(asset_id=others_asset, **locator))
    client, _ = scoped_client(database, tmp_path, a_unit)
    own_asset = upload(client, out.getvalue())
    own = post(client, "/photos", command(asset_id=own_asset, **locator))
    assert own["assignment_state"] == "UNIT_CYCLE"
    detail = client.get(ORG_PATH + f"/photos/{own['photo_id']}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["data"]["unit_id"] == b_unit
    visible = client.get(ORG_PATH + "/photos", params={"unit_id": b_unit, "limit": 200}).json()["data"][
        "items"
    ]
    assert any(p["photo_id"] == own["photo_id"] for p in visible)
    assert any(p["photo_id"] == others["photo_id"] for p in visible)
    assert client.get(ORG_PATH + f"/photos/{others['photo_id']}").status_code == 200
    clone = client.post(ORG_PATH + "/photos", json=command(asset_id=others_asset, capture_kind="ALBUM"))
    assert clone.status_code == 403
    for history in ["content-history", "assignment-history"]:
        assert client.get(ORG_PATH + f"/photos/{others['photo_id']}/{history}").status_code == 200
    forbidden_edit = client.post(
        ORG_PATH + f"/photos/{others['photo_id']}/corrections",
        json=command(expected_version=1, reason="只读共享不产生他人更正权", note="不应写入"),
    )
    assert forbidden_edit.status_code == 403
    forbidden_void = client.post(
        ORG_PATH + f"/photos/{others['photo_id']}/voids",
        json=command(expected_version=1, reason="只读共享不产生他人撤销权"),
    )
    assert forbidden_void.status_code == 403
    assert client.get(ORG_PATH + f"/units/{b_unit}/workspace").status_code == 404
    assert client.get(ORG_PATH + f"/batches/{b['batch_id']}").status_code == 404
    access = post(client, f"/media/{own_asset}/access-url", {}, 200)
    assert download_media(client, access).status_code == 200
    shared_access = post(client, f"/media/{others_asset}/access-url", {}, 200)
    assert download_media(client, shared_access).status_code == 200
    assert (
        client.get(
            PREFIX + f"/organizations/{I['other_organization_id']}/photos/{own['photo_id']}"
        ).status_code
        == 403
    )


def test_scope_editor_preserves_future_schedule_and_cancels_without_early_grant(database, tmp_path, clients):
    from datetime import UTC, datetime, timedelta

    u = unit(clients)
    client, membership = scoped_client(database, tmp_path, u)
    start = datetime.now(UTC) + timedelta(days=1)
    end = start + timedelta(days=1)

    def put_scopes(version, scopes):
        response = clients["admin"].put(
            ORG_PATH + f"/members/{membership}/scopes", json=command(expected_version=version, scopes=scopes)
        )
        assert response.status_code == 200, response.text
        return response.json()["data"]

    first = put_scopes(1, [{"unit_id": u, "valid_from": start.isoformat(), "valid_until": end.isoformat()}])
    assert client.get(ORG_PATH + f"/units/{u}/workspace").status_code == 404
    old_scope = first["scopes"][0]
    saved = put_scopes(first["version"], [{"unit_id": u}])
    assert saved["scopes"][0]["scope_id"] == old_scope["scope_id"]
    assert saved["scopes"][0]["valid_from"] == old_scope["valid_from"]
    assert saved["scopes"][0]["valid_until"] == old_scope["valid_until"]
    explicit_saved = put_scopes(
        saved["version"],
        [{"unit_id": u, "valid_from": old_scope["valid_from"], "valid_until": old_scope["valid_until"]}],
    )
    assert explicit_saved["scopes"][0]["scope_id"] == old_scope["scope_id"]
    assert client.get(ORG_PATH + f"/units/{u}/workspace").status_code == 404
    cleared = put_scopes(explicit_saved["version"], [])
    assert cleared["scopes"] == []
    assert clients["admin"].get(ORG_PATH + f"/members/{membership}/scopes").json()["data"]["items"] == []
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as c:
        row = c.execute(
            "SELECT valid_from,valid_until FROM farm.member_scopes WHERE scope_id=%s",
            (old_scope["scope_id"],),
        ).fetchone()
        assert row[0] == row[1]


def test_permission_resources_are_company_metadata_and_do_not_grant_production_access(
    database, tmp_path, clients
):
    station = str(uuid4())
    group = str(uuid4())
    b_unit = str(uuid4())
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as c:
        c.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) VALUES(%s,%s,%s,'资源授权目录B基地','AQUACULTURE')",
            (station, I["organization_id"], "PR-" + station),
        )
        c.execute(
            "UPDATE iot.stations SET status='ACTIVE',source_type='TEST_GENERATOR',data_truth='TEST_ONLY' WHERE station_id=%s",
            (station,),
        )
        c.execute(
            "INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) VALUES(%s,%s,%s,'授权目录B组')",
            (group, I["organization_id"], station),
        )
        c.execute(
            "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name) VALUES(%s,%s,%s,%s,'POND','授权目录B塘')",
            (b_unit, I["organization_id"], station, group),
        )
    app = create_farm_app(
        database,
        private_storage_root=tmp_path,
        iam_authenticator=lambda request, write: {
            "admin_user_id": "91000000-0000-4000-8000-000000000002",
            "organization_ids": [I["organization_id"]],
            "station_ids": [I["station_id"]],
        },
    )
    owner = TestClient(app)
    directory = owner.get(ORG_PATH + "/permission-resources")
    assert directory.status_code == 200, directory.text
    row = next(row for row in directory.json()["data"]["units"] if row["unit_id"] == b_unit)
    assert set(row) == {"unit_id", "group_id", "station_id", "unit_type", "name", "status"}
    assert owner.get(ORG_PATH + f"/units/{b_unit}/workspace").status_code == 404
    _, target = scoped_client(database, tmp_path / "target", I["unit_a_id"])
    scopes = owner.put(
        ORG_PATH + f"/members/{target}/scopes", json=command(expected_version=1, scopes=[{"unit_id": b_unit}])
    )
    assert scopes.status_code == 200, scopes.text
    assert owner.get(ORG_PATH + f"/units/{b_unit}/workspace").status_code == 404


def test_photo_category_date_filters_and_company_photo_unit_options(clients):
    s, _ = stock(clients)
    u = clients["admin"].get(ORG_PATH + f"/batches/{s['batch_id']}").json()["data"]["cycles"][0]["unit_id"]
    image = Image.new("RGB", (10, 10), "white")
    out = io.BytesIO()
    image.save(out, format="PNG")
    asset = upload(clients["farmer"], out.getvalue())
    created = []
    for category, hour in [("NORMAL", 9), ("ABNORMAL", 11)]:
        photo = post(
            clients["farmer"],
            "/photos",
            command(
                asset_id=asset,
                capture_kind="CAMERA",
                capture_at=f"2026-10-15T{hour:02d}:00:00+08:00",
                time_source="DEVICE",
                category_code=category,
            ),
        )
        post(
            clients["farmer"],
            f"/photos/{photo['photo_id']}/corrections",
            command(
                expected_version=1,
                expected_assignment_version=1,
                reason="指定该轮照片",
                unit_id=u,
                cycle_id=s["cycle_id"],
            ),
            200,
        )
        created.append(photo)
    response = clients["farmer"].get(
        ORG_PATH + "/photos",
        params={
            "unit_id": u,
            "category_code": "NORMAL",
            "capture_from": "2026-10-15T00:30:00Z",
            "capture_to": "2026-10-15T01:30:00Z",
        },
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert [p["photo_id"] for p in data["items"]] == [created[0]["photo_id"]]
    assert any(option["unit_id"] == u for option in data["unit_options"])
    assert (
        clients["farmer"].get(ORG_PATH + "/photos", params={"category_code": "UNDEFINED"}).status_code == 422
    )


def test_compound_inventory_pagination_keeps_same_document_lines_and_same_lot_warehouses(clients):
    recipient = unit(clients)
    product = post(clients["admin"], "/feed-products", command(name="分页独立饲料", brand="本地分页验证"))
    lots = [
        post(
            clients["admin"],
            "/feed-lots",
            command(product_id=product["product_id"], lot_number="PAGE-" + str(uuid4())),
        )
        for _ in range(2)
    ]
    document = post(
        clients["admin"],
        "/inventory/documents",
        command(
            document_type="ISSUE",
            occurred_at="2026-10-15T08:00:00+08:00",
            lines=[
                {
                    "lot_id": lot["lot_id"],
                    "quantity_kg": "1",
                    "from_warehouse_id": I["base_warehouse_id"],
                    "recipient_unit_id": recipient,
                }
                for lot in lots
            ],
        ),
    )
    seen = set()
    cursor = None
    # 按唯一来源行key翻页，不能因同record_id省掉第二行。
    for _ in range(1000):
        params = {"limit": 1, "unit_id": recipient}
        if cursor:
            params["cursor"] = cursor
        response = clients["admin"].get(ORG_PATH + "/material-issues", params=params)
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        seen.update(r["line_id"] for r in data["items"])
        if not data["has_more"]:
            break
        cursor = data["next_cursor"]
    assert set(document["line_ids"]) <= seen
    lot = lots[0]
    for wh in [I["company_warehouse_id"], I["base_warehouse_id"]]:
        post(
            clients["admin"],
            "/inventory/documents",
            command(
                document_type="PURCHASE",
                occurred_at="2026-10-15T07:00:00+08:00",
                lines=[{"lot_id": lot["lot_id"], "quantity_kg": "10", "to_warehouse_id": wh}],
            ),
        )
    first = (
        clients["admin"]
        .get(ORG_PATH + "/inventory/balances", params={"lot_id": lot["lot_id"], "limit": 1})
        .json()["data"]
    )
    assert first["has_more"]
    second = (
        clients["admin"]
        .get(
            ORG_PATH + "/inventory/balances",
            params={"lot_id": lot["lot_id"], "limit": 1, "cursor": first["next_cursor"]},
        )
        .json()["data"]
    )
    assert (
        len(second["items"]) == 1 and first["items"][0]["warehouse_id"] != second["items"][0]["warehouse_id"]
    )


@pytest.mark.parametrize("geometry_system,photo_system", [("WGS84", "GCJ02"), ("GCJ02", "WGS84")])
def test_photo_coordinate_conversion_matches_both_directions_and_holds_uncertainty(
    clients, geometry_system, photo_system
):
    from huahai_iot_farm.coordinates import wgs_to_gcj

    u = unit(clients)
    s, _ = stock(clients, u)
    lon = 104 + int(uuid4().hex[:8], 16) / 2**32
    ring = [[lon, 26], [lon + 0.002, 26], [lon + 0.002, 26.002], [lon, 26.002], [lon, 26]]
    geometry = [list(wgs_to_gcj(p)) for p in ring] if geometry_system == "GCJ02" else ring
    post(
        clients["admin"],
        f"/units/{u}/geometry-versions",
        command(
            expected_version=1,
            coordinate_system=geometry_system,
            polygon=geometry,
            source="本地跨坐标系匹配验证，不代表现场",
            valid_from="2026-10-15T00:00:00+08:00",
            accuracy_m="1",
        ),
        200,
    )
    image = io.BytesIO()
    Image.new("RGB", (10, 10), "blue").save(image, format="PNG")
    asset = upload(clients["farmer"], image.getvalue())

    def create_photo(wgs_point):
        longitude, latitude = wgs_to_gcj(wgs_point) if photo_system == "GCJ02" else wgs_point
        return post(
            clients["farmer"],
            "/photos",
            command(
                asset_id=asset,
                capture_kind="CAMERA",
                capture_at="2026-10-15T09:00:00+08:00",
                time_source="DEVICE",
                latitude=latitude,
                longitude=longitude,
                coordinate_system=photo_system,
                accuracy_m="1",
            ),
        )

    center = [lon + 0.001, 26.001]
    photo = create_photo(center)
    assert photo["assignment_state"] == "UNIT_CYCLE"
    detail = clients["farmer"].get(ORG_PATH + f"/photos/{photo['photo_id']}").json()["data"]
    assert detail["cycle_id"] == s["cycle_id"]
    assert detail["original_capture_metadata"]["coordinate_system"] == photo_system
    # 距边约三米，照片/边界各一米加两米转换余量后不能归档。
    edge = create_photo([lon + 0.00003, 26.001])
    assert edge["assignment_state"] == "UNASSIGNED"
    other = unit(clients)
    stock(clients, other)
    alternate_system = "GCJ02" if geometry_system == "WGS84" else "WGS84"
    alternate_ring = [list(wgs_to_gcj(p)) for p in ring] if alternate_system == "GCJ02" else ring
    post(
        clients["admin"],
        f"/units/{other}/geometry-versions",
        command(
            expected_version=1,
            coordinate_system=alternate_system,
            polygon=alternate_ring,
            source="同一物理位置的另一坐标系候选必须保留歧义",
            valid_from="2026-10-15T00:00:00+08:00",
            accuracy_m="1",
        ),
        200,
    )
    assert create_photo(center)["assignment_state"] == "UNASSIGNED"


def test_unlinked_iam_owner_management_and_explicit_employee_onboarding(database, tmp_path, clients):
    actors = {
        name: str(uuid4()) for name in ["owner", "employee", "other", "disabled", "expired", "platform"]
    }
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as c:
        for name, identifier in actors.items():
            c.execute(
                "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status,mfa_status) VALUES(%s,%s,%s,'$argon2id$local-test-only',%s,%s)",
                (
                    identifier,
                    "farm-onboard-" + identifier,
                    "IAM独立测试-" + name,
                    "DISABLED" if name == "disabled" else "ACTIVE",
                    "ENROLLED" if name in {"owner", "platform"} else "NOT_ENROLLED",
                ),
            )
            if name in {"owner", "platform"}:
                c.execute(
                    "INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,enrolled_at,confirmed_at) VALUES(%s,%s,'local-test',now(),now())",
                    (identifier, b"x" * 32),
                )
            c.execute(
                "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles WHERE role_code=%s",
                (identifier, "PLATFORM_SUPER_ADMIN" if name == "platform" else "VIEWER"),
            )
            c.execute(
                "INSERT INTO iam.user_organization_scopes(user_id,organization_id,valid_from,valid_until) VALUES(%s,%s,now()-interval '2 days',CASE WHEN %s THEN now()-interval '1 day' ELSE NULL END)",
                (
                    identifier,
                    I["other_organization_id"] if name == "other" else I["organization_id"],
                    name == "expired",
                ),
            )
        c.execute(
            "INSERT INTO iam.company_permission_owners(organization_id,user_id,state,appointed_by) VALUES(%s,%s,'ACTIVE',%s)",
            (I["organization_id"], actors["owner"], "91000000-0000-4000-8000-000000000002"),
        )

    def iam(request, write):
        return {
            "admin_user_id": actors[request.headers["X-Test-Identity"]],
            "organization_ids": [I["organization_id"]],
            "station_ids": [I["station_id"]],
        }

    app = create_farm_app(database, private_storage_root=tmp_path, iam_authenticator=iam)
    owner = TestClient(app, headers={"X-Test-Identity": "owner"})
    employee = TestClient(app, headers={"X-Test-Identity": "employee"})
    assert employee.get(ORG_PATH + "/bootstrap").status_code == 403
    bootstrap = owner.get(ORG_PATH + "/bootstrap")
    assert bootstrap.status_code == 200, bootstrap.text
    member = bootstrap.json()["data"]["member"]
    assert member["role_code"] == "PERMISSION_OWNER" and member["is_company_permission_owner"]
    assert "members.update" in member["permissions"] and "production.stock" not in member["permissions"]
    assert "inventory.purchase" not in member["permissions"]
    assert owner.get(ORG_PATH + f"/units/{I['unit_a_id']}/workspace").status_code == 403
    companies = owner.get(PREFIX + "/me/companies")
    assert companies.status_code == 200, companies.text
    assert [row["organization_id"] for row in companies.json()["data"]["items"]] == [I["organization_id"]]
    switched = owner.post(PREFIX + "/auth/company-context", json={"organization_id": I["organization_id"]})
    assert switched.status_code == 200 and "access_token" not in switched.json()["data"]
    assert owner.get(ORG_PATH + "/join-requests").status_code == 200
    payload = command(admin_user_id=actors["employee"], role_code="FARMER", scope_mode="SCOPED")
    added_response = owner.post(ORG_PATH + "/members/from-admin", json=payload)
    assert added_response.status_code == 201, added_response.text
    added = added_response.json()["data"]
    assert added["identity_kind"] == "IAM_SEPARATE" and added["user_id"] != actors["employee"]
    replay = owner.post(ORG_PATH + "/members/from-admin", json=payload)
    assert replay.status_code == 201 and replay.json()["data"]["user_id"] == added["user_id"]
    assert replay.json()["data"]["replayed"]
    assert employee.get(ORG_PATH + "/bootstrap").status_code == 200
    assert employee.get(ORG_PATH + "/bootstrap").json()["data"]["units"] == []
    scoped = owner.put(
        ORG_PATH + f"/members/{added['membership_id']}/scopes",
        json=command(expected_version=1, scopes=[{"warehouse_id": I["base_warehouse_id"]}]),
    )
    assert scoped.status_code == 200, scoped.text
    catalog = bootstrap.json()["data"]["permission_catalog"]
    rights = owner.put(
        ORG_PATH + f"/members/{added['membership_id']}/permissions",
        json=command(
            expected_version=scoped.json()["data"]["version"],
            grants=[
                {
                    "permission_code": item["code"],
                    "allowed": item["code"] in {"inventory.read", "inventory.purchase"},
                }
                for item in catalog
                if item["delegable"]
            ],
        ),
    )
    assert rights.status_code == 200, rights.text
    final = employee.get(ORG_PATH + "/bootstrap").json()["data"]["member"]["permissions"]
    assert final == ["inventory.purchase", "inventory.read"]
    purchased = employee.post(
        ORG_PATH + "/inventory/documents",
        json=command(
            document_type="PURCHASE",
            occurred_at="2026-10-15T10:00:00+08:00",
            lines=[{"lot_id": I["lot_id"], "quantity_kg": "1", "to_warehouse_id": I["base_warehouse_id"]}],
        ),
    )
    assert purchased.status_code == 201, purchased.text
    assert employee.get(ORG_PATH + f"/units/{I['unit_a_id']}/workspace").status_code == 403
    for bad in ["other", "disabled", "expired", "platform"]:
        denied = owner.post(
            ORG_PATH + "/members/from-admin",
            json=command(admin_user_id=actors[bad], role_code="FARMER", scope_mode="ALL_COMPANY"),
        )
        assert denied.status_code in {403, 409}, denied.text
    assert (
        employee.post(
            ORG_PATH + "/members/from-admin",
            json=command(admin_user_id=actors["owner"], role_code="COMPANY_ADMIN", scope_mode="ALL_COMPANY"),
        ).status_code
        == 403
    )
    assert (
        owner.post(
            PREFIX + f"/organizations/{I['other_organization_id']}/members/from-admin", json=payload
        ).status_code
        == 403
    )
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as c:
        assert (
            c.execute(
                "SELECT count(*) FROM farm.business_users WHERE linked_admin_user_id=ANY(%s::uuid[])",
                ([actors[name] for name in ["other", "disabled", "expired", "platform"]],),
            ).fetchone()[0]
            == 0
        )
        assert (
            c.execute(
                "SELECT count(*) FROM farm.app_sessions WHERE user_id=%s", (member["user_id"],)
            ).fetchone()[0]
            == 0
        )
        c.execute(
            "UPDATE iam.company_permission_owners SET state='REVOKED',version=version+1 WHERE user_id=%s",
            (actors["owner"],),
        )
    assert owner.get(ORG_PATH + "/members").status_code == 403


def test_review_requires_original_business_action_and_queue_respects_domain_read(database, tmp_path, clients):
    u = unit(clients)
    stocked, _ = stock(clients, u)
    reviewer, member = scoped_client(database, tmp_path, u)
    bootstrap = reviewer.get(ORG_PATH + "/bootstrap").json()["data"]
    user_id = bootstrap["member"]["user_id"]
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as c:
        c.execute(
            "INSERT INTO farm.company_reviewers(organization_id,user_id,assigned_by) VALUES(%s,%s,%s)",
            (I["organization_id"], user_id, LOCAL_PROFILES["admin"]),
        )
    permissions = post_permission(
        clients["admin"], member, 1, [{"permission_code": "production.stock", "allowed": False}]
    )
    detail = reviewer.get(ORG_PATH + f"/records/{stocked['record_id']}")
    assert detail.status_code == 200 and "REVIEW" not in detail.json()["data"]["allowed_actions"]
    denied = reviewer.post(
        ORG_PATH + f"/records/{stocked['record_id']}/reviews", json=command(revision=1, decision="VERIFIED")
    )
    assert denied.status_code == 403
    post_permission(
        clients["admin"],
        member,
        permissions["version"],
        [{"permission_code": "production.read", "allowed": False}],
    )
    queue = reviewer.get(ORG_PATH + "/review-queue")
    assert queue.status_code == 200, queue.text
    assert not any(row["record_id"] == stocked["record_id"] for row in queue.json()["data"]["items"])


def test_iot_history_real_keyset_pages_filters_and_scope_rechecks(database, tmp_path, clients):
    from datetime import UTC, datetime

    from psycopg.types.json import Jsonb

    from huahai_iot_admin.farm_read import FarmIotReader

    u = unit(clients)
    when = datetime.now(UTC)
    alert_ids = [str(uuid4()) for _ in range(205)]
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as c:
        for identifier in alert_ids:
            c.execute(
                "INSERT INTO iot.alerts(alert_id,station_id,alert_type,severity,title,message,evidence,triggered_at) VALUES(%s,%s,'TEST','INFO','Local pagination fixture','Not field facts',%s,%s)",
                (identifier, I["station_id"], Jsonb({"unit_id": u}), when),
            )
        c.execute(
            "INSERT INTO iot.alerts(station_id,alert_type,severity,title,message,evidence,triggered_at) VALUES(%s,'TEST','INFO','Station scope only','Not field facts','{}',%s)",
            (I["station_id"], when),
        )
    app = create_farm_app(database, private_storage_root=tmp_path, iot_reader=FarmIotReader(database))
    client = TestClient(app, headers={"Authorization": clients["farmer"].headers["Authorization"]})
    params = {"time_from": when.isoformat(), "time_to": when.isoformat(), "limit": 200}
    first = client.get(ORG_PATH + f"/units/{u}/alerts", params=params)
    assert first.status_code == 200, first.text
    first = first.json()["data"]
    assert len(first["items"]) == 200 and first["has_more"] and first["next_cursor"]
    second = client.get(ORG_PATH + f"/units/{u}/alerts", params={**params, "cursor": first["next_cursor"]})
    assert second.status_code == 200, second.text
    second = second.json()["data"]
    assert len(second["items"]) == 5 and not second["has_more"]
    assert {row["alert_id"] for row in first["items"] + second["items"]} == set(alert_ids)
    assert (
        client.get(
            ORG_PATH + f"/units/{u}/alerts",
            params={**params, "status": "OPEN", "cursor": first["next_cursor"]},
        ).status_code
        == 409
    )
    assert (
        client.get(
            ORG_PATH + f"/units/{u}/advice", params={**params, "cursor": first["next_cursor"]}
        ).status_code
        == 409
    )
    assert (
        client.get(
            ORG_PATH + f"/units/{I['unit_a_id']}/alerts", params={**params, "cursor": first["next_cursor"]}
        ).status_code
        == 409
    )
    tampered = first["next_cursor"][:-1] + ("0" if first["next_cursor"][-1] != "0" else "1")
    assert (
        client.get(ORG_PATH + f"/units/{u}/alerts", params={**params, "cursor": tampered}).status_code == 409
    )
    station = client.get(
        ORG_PATH + f"/stations/{I['station_id']}/alerts",
        params={**params, "station_id": I["other_station_id"]},
    )
    assert station.status_code == 200, station.text
    station = station.json()["data"]
    assert len(station["items"]) == 200 and station["station_id"] == I["station_id"]
    station_more = client.get(
        ORG_PATH + f"/stations/{I['station_id']}/alerts", params={**params, "cursor": station["next_cursor"]}
    ).json()["data"]
    assert len(station_more["items"]) == 6
    scoped, member = scoped_client(database, tmp_path, u)
    scoped_api = TestClient(app, headers={"Authorization": scoped.headers["Authorization"]})
    scoped_first = scoped_api.get(ORG_PATH + f"/units/{u}/alerts", params=params).json()["data"]
    assert scoped_api.get(ORG_PATH + f"/stations/{I['station_id']}/alerts", params=params).status_code == 404
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as c:
        c.execute(
            "UPDATE farm.member_scopes SET valid_until=now() WHERE membership_id=%s AND valid_until IS NULL",
            (member,),
        )
    assert (
        scoped_api.get(
            ORG_PATH + f"/units/{u}/alerts", params={**params, "cursor": scoped_first["next_cursor"]}
        ).status_code
        == 404
    )


def test_private_iam_url_rechecks_cookie_session_account_and_station_scope(database, tmp_path, clients):
    import json
    import time

    from huahai_iot_admin.api import AdminSettings, create_admin_app
    from huahai_iot_admin.function_permissions import FunctionPermissionService
    from huahai_iot_admin.postgres_repository import PostgresAdminRepository, PostgresPgpTotpDecryptor
    from huahai_iot_admin.security import hash_admin_password
    from huahai_iot_farm import FarmService, PostgresFarmRepository

    admin_id, login, password = str(uuid4()), "farm-media-" + uuid4().hex, uuid4().hex
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as c:
        c.execute(
            "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status) VALUES(%s,%s,'私有下载本地测试',%s,'ACTIVE')",
            (admin_id, login, hash_admin_password(password)),
        )
        c.execute(
            "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles WHERE role_code='VIEWER'",
            (admin_id,),
        )
        c.execute(
            "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
            (admin_id, I["organization_id"]),
        )
        c.execute(
            "INSERT INTO iam.user_station_scopes(user_id,station_id) VALUES(%s,%s)",
            (admin_id, I["station_id"]),
        )
    post(
        clients["admin"],
        "/members/from-admin",
        command(admin_user_id=admin_id, role_code="FARMER", scope_mode="ALL_COMPANY"),
    )
    material = json.loads((ROOT / ".local/farm-dev/local-admin.json").read_text())

    def connect_admin():
        connection = psycopg.connect((ROOT / ".local/farm-dev/admin-dsn").read_text())
        assert connection.info.dbname == "huahai_farm_local_20261015"
        return connection

    repository = PostgresAdminRepository(
        connect_factory=connect_admin,
        totp_decryptor=PostgresPgpTotpDecryptor(connect_admin, {"farm-local": material["totp_key"]}),
    )
    farm = FarmService(PostgresFarmRepository(database), private_storage_root=tmp_path)
    app = create_admin_app(
        repository=repository,
        farm_service=farm,
        function_permission_service=FunctionPermissionService(repository),
        settings=AdminSettings(
            allowed_origins=frozenset({"http://127.0.0.1:4192"}),
            allow_insecure_loopback=True,
            cookie_secure=False,
            session_cookie_name="huahai_admin_session",
            mfa_cookie_name="huahai_admin_mfa",
            require_login_mfa=False,
        ),
    )
    client = TestClient(app, base_url="http://127.0.0.1:4192", headers={"Origin": "http://127.0.0.1:4192"})
    admin_prefix = "/api/iot/admin/v1"

    def login_now():
        response = client.post(admin_prefix + "/auth/login", json={"login_name": login, "password": password})
        assert response.status_code == 200, response.text
        client.headers["X-CSRF-Token"] = response.json()["data"]["csrf_token"]

    login_now()
    image = io.BytesIO()
    Image.new("RGB", (10, 10), "yellow").save(image, format="PNG")
    attachment = upload(clients["farmer"], image.getvalue())
    shared_photo = upload(clients["farmer"], image.getvalue())
    u = unit(clients)
    source_record = post(
        clients["farmer"],
        "/production/events",
        command(
            event_type="STOCK",
            unit_id=u,
            species_id=I["species_id"],
            count="1",
            occurred_at="2026-10-15T08:00:00+08:00",
            attachments=[attachment],
        ),
    )
    own_attachment = upload(client, image.getvalue())
    post(
        client,
        "/production/events",
        command(
            event_type="OBSERVATION",
            cycle_id=source_record["cycle_id"],
            occurred_at="2026-10-15T09:00:00+08:00",
            attachments=[own_attachment],
        ),
    )
    post(clients["farmer"], "/photos", command(asset_id=shared_photo, capture_kind="CAMERA"))
    first_url = post(client, f"/media/{attachment}/access-url", {}, 200)
    assert download_media(client, first_url).status_code == 200
    assert download_media(TestClient(app), first_url).status_code == 401
    assert client.post(admin_prefix + "/auth/logout").status_code == 200
    assert download_media(client, first_url).status_code == 401
    login_now()
    assert download_media(client, first_url).status_code == 403
    fresh_url = post(client, f"/media/{attachment}/access-url", {}, 200)
    own_attachment_url = post(client, f"/media/{own_attachment}/access-url", {}, 200)
    photo_url = post(client, f"/media/{shared_photo}/access-url", {}, 200)
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as c:
        c.execute(
            "UPDATE iam.user_station_scopes SET valid_until=now()+interval '100 milliseconds' WHERE user_id=%s AND station_id=%s AND valid_until IS NULL",
            (admin_id, I["station_id"]),
        )
    time.sleep(0.2)
    assert download_media(client, fresh_url).status_code in {403, 404}
    assert download_media(client, own_attachment_url).status_code in {403, 404}
    assert download_media(client, photo_url).status_code == 200
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as c:
        c.execute(
            "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
            (admin_id, I["other_organization_id"]),
        )
        c.execute(
            "INSERT INTO iam.function_permission_sets(user_id,organization_id,grants,updated_by) VALUES(%s,%s,%s,%s)",
            (
                admin_id,
                I["organization_id"],
                psycopg.types.json.Jsonb([{"permission_code": "surface.backend.access", "allowed": False}]),
                "91000000-0000-4000-8000-000000000002",
            ),
        )
    assert download_media(client, photo_url).status_code == 403
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as c:
        c.execute("UPDATE iam.admin_users SET status='DISABLED' WHERE user_id=%s", (admin_id,))
    assert download_media(client, photo_url).status_code in {401, 403}
    # 农户会话的原件也实时检查业务身份ACTIVE，而非仅检查成员/会话期限。
    scoped, scoped_membership = scoped_client(database, tmp_path, u)
    own = upload(scoped, image.getvalue())
    own_url = post(scoped, f"/media/{own}/access-url", {}, 200)
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as c:
        c.execute(
            "UPDATE farm.business_users SET status='DISABLED' WHERE user_id=(SELECT user_id FROM farm.company_memberships WHERE membership_id=%s)",
            (scoped_membership,),
        )
    assert download_media(scoped, own_url).status_code == 401


def test_iot_advice_reads_approved_exact_review_and_excludes_pending(database, tmp_path, clients):
    from datetime import UTC, datetime, timedelta

    from huahai_iot_admin.farm_read import FarmIotReader

    u = unit(clients)
    stocked, _ = stock(clients, u)
    when = datetime.now(UTC) - timedelta(seconds=2)
    identifiers = ["farm-advice-read-" + str(uuid4()) for _ in range(3)]
    maker, reviewer = "91000000-0000-4000-8000-000000000002", "91000000-0000-4000-8000-000000000001"
    comment = "Local-only exact-review read fixture"
    # 复用既有phase0 schema行为测试的确切审查流程；不禁用触发器，不直接插入APPROVED。
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as c:
        assert c.execute(
            "SELECT iam.function_action_eligible(%s,%s,%s,'advice:review',ARRAY['REVIEWER','PLATFORM_SUPER_ADMIN'])",
            (reviewer, I["organization_id"], I["station_id"]),
        ).fetchone()[0]
        for identifier in identifiers:
            c.execute(
                "INSERT INTO iot.decision_advice(advice_id,station_id,batch_id,advice_type,severity,title,content,snapshot_hash,generated_by,generated_by_user_id,valid_from,valid_until,generated_at) VALUES(%s,%s,%s,'DISEASE','INFO','Local advice read fixture','Not field/provider facts',%s,%s,%s,%s,now()+interval '1 day',%s)",
                (
                    identifier,
                    I["station_id"],
                    stocked["batch_id"],
                    "0" * 64,
                    maker,
                    maker,
                    when - timedelta(days=1),
                    when,
                ),
            )
        identifier = identifiers[0]
        inspection = c.execute(
            "INSERT INTO iot.inspection_records(batch_id,inspection_type,result_status,result,laboratory,sampled_at,reported_at,created_by,payload_hash,metadata) VALUES(%s,'VIRUS_BACTERIA','PENDING','LOCAL FIXTURE ONLY','LOCAL TEST - not a real laboratory',%s,%s,%s,%s,'{\"local_fixture\":true}') RETURNING inspection_id",
            (stocked["batch_id"], when - timedelta(hours=1), when, maker, "1" * 64),
        ).fetchone()[0]
        inspection_request = c.execute(
            "SELECT admin_rpc.phase4_open_review_request('inspection:finalize','inspection',%s,%s,%s,1,jsonb_build_object('payload_hash',%s::text,'target_status','PASS'),%s,%s,%s,now()+interval '1 hour')",
            (str(inspection), I["organization_id"], I["station_id"], "1" * 64, "2" * 64, maker, reviewer),
        ).fetchone()[0]
        c.execute(
            "SELECT admin_rpc.phase4_approve_review_request(%s,%s,now(),%s)",
            (inspection_request, reviewer, comment),
        )
        c.execute(
            "SELECT admin_rpc.phase4_mark_review_applied(%s,%s,now(),%s,%s)",
            (inspection_request, reviewer, "3" * 64, str(inspection)),
        )
        c.execute(
            "UPDATE iot.inspection_records SET result_status='PASS',finalized_by=%s,finalization_change_request_id=%s WHERE inspection_id=%s",
            (reviewer, inspection_request, inspection),
        )
        c.execute(
            "INSERT INTO iot.decision_evidence_items(advice_id,evidence_type,inspection_id,source_type,quality,observed_at,snapshot_hash,generated_by,created_by) VALUES(%s,'INSPECTION',%s,'LAB','GOOD',%s,%s,'LOCAL FIXTURE ONLY',%s)",
            (identifier, inspection, when, "4" * 64, maker),
        )
        evidence = c.execute("SELECT iot.compute_decision_evidence_set_hash(%s)", (identifier,)).fetchone()[0]
        payload_hash, scope_hash, result_hash = c.execute(
            "SELECT iot.compute_advice_review_payload_hash(%s,'APPROVED',%s,%s),iot.compute_advice_review_scope_hash(%s,%s),iot.compute_advice_review_result_hash(%s,'APPROVED',%s,%s)",
            (
                identifier,
                comment,
                reviewer,
                I["organization_id"],
                I["station_id"],
                identifier,
                evidence,
                reviewer,
            ),
        ).fetchone()
        request = c.execute(
            "INSERT INTO iam.change_requests(action,object_type,object_id,organization_id,station_id,payload,payload_hash,base_version,scope_hash,evidence_hash,approval_policy,expires_at,created_by,intended_applier_id) VALUES('advice:review','decision_advice',%s,%s,%s,'{}',%s,1,%s,%s,'{\"required_approvals\":1}',now()+interval '1 hour',%s,%s) RETURNING request_id",
            (
                identifier,
                I["organization_id"],
                I["station_id"],
                payload_hash,
                scope_hash,
                evidence,
                maker,
                reviewer,
            ),
        ).fetchone()[0]
        c.execute(
            "UPDATE iam.change_requests SET status='PENDING_REVIEW',submitted_by=%s,submitted_at=now() WHERE request_id=%s",
            (maker, request),
        )
        c.execute(
            "SELECT admin_rpc.phase4_approve_review_request(%s,%s,now(),%s)", (request, reviewer, comment)
        )
        c.execute(
            "INSERT INTO iot.advice_reviews(advice_id,reviewer,reviewer_user_id,decision,comment,reviewed_at,change_request_id) VALUES(%s,%s,%s,'APPROVED',%s,now(),%s)",
            (identifier, reviewer, reviewer, comment, request),
        )
        c.execute(
            "SELECT admin_rpc.phase4_mark_review_applied(%s,%s,now(),%s,%s)",
            (request, reviewer, result_hash, identifier),
        )
        c.execute(
            "UPDATE iot.decision_advice SET review_status='APPROVED',evidence_set_hash=%s WHERE advice_id=%s",
            (evidence, identifier),
        )
    app = create_farm_app(database, private_storage_root=tmp_path, iot_reader=FarmIotReader(database))
    client = TestClient(app, headers={"Authorization": clients["farmer"].headers["Authorization"]})
    response = client.get(
        ORG_PATH + f"/units/{u}/advice",
        params={"time_from": when.isoformat(), "time_to": when.isoformat(), "limit": 1},
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert [row["advice_id"] for row in data["items"]] == [identifiers[0]]
    assert data["items"][0]["review_status"] == "APPROVED" and not data["has_more"]


@pytest.mark.parametrize("kind", ["documents", "counting"])
def test_task_file_read_rechecks_function_input_acl_and_preserves_real_photo_use(
    database, tmp_path, clients, kind
):
    actor, member = scoped_client(database, tmp_path, I["unit_a_id"])
    image = io.BytesIO()
    Image.new("RGB", (10, 10), "magenta").save(image, format="PNG")
    source = upload(actor, image.getvalue())
    photo_asset = upload(actor, image.getvalue())
    photo = post(actor, "/photos", command(asset_id=photo_asset, capture_kind="CAMERA"))
    assert photo["assignment_state"] == "UNASSIGNED"
    if kind == "documents":
        job = post(
            actor,
            "/document-jobs",
            {"client_job_id": str(uuid4()), "name": "权限撤销验证", "asset_ids": [source, photo_asset]},
            202,
        )
        result = actor.get(ORG_PATH + f"/document-jobs/{job['job_id']}").json()["data"]
        assert result["state"] == "SUCCEEDED", result
        output = result["result_asset_id"]
        path = f"/document-jobs/{job['job_id']}"
    else:
        # 仅持久化输出关联的ACL夹具；不冒称真实推理提供方已运行。
        output = upload(actor, image.getvalue())
        actor_id = actor.get(ORG_PATH + "/bootstrap").json()["data"]["member"]["user_id"]
        with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as c:
            job_id = c.execute(
                "INSERT INTO farm.counting_jobs(organization_id,created_by,client_job_id,input_asset_id,state,model_version,result,output_asset_id) VALUES(%s,%s,%s,%s,'SUCCEEDED','LOCAL_ACL_FIXTURE','{\"count\":3}',%s) RETURNING job_id",
                (I["organization_id"], actor_id, uuid4(), source, output),
            ).fetchone()[0]
        path = f"/counting-jobs/{job_id}"
    link = post(actor, f"/media/{output}/access-url", {}, 200)
    assert download_media(actor, link).status_code == 200
    post_permission(clients["admin"], member, 1, [{"permission_code": kind + ".read", "allowed": False}])
    assert actor.get(ORG_PATH + path).status_code == 403
    assert actor.post(ORG_PATH + f"/media/{output}/access-url", json={}).status_code == 403
    assert download_media(actor, link).status_code == 403
    assert actor.post(ORG_PATH + f"/media/{source}/access-url", json={}).status_code == 403
    # 合法公司照片读取用途不因该文件曾被某工具使用而撤销。
    shared = post(actor, f"/media/{photo_asset}/access-url", {}, 200)
    assert download_media(actor, shared).status_code == 200
    if kind == "documents":
        # create与read分别授权；服务端处理本任务输入不借给普通下载read权限。
        new_source = upload(actor, image.getvalue())
        command_body = {"client_job_id": str(uuid4()), "name": "仅创建权处理", "asset_ids": [new_source]}
        accepted = post(actor, "/document-jobs", command_body, 202)
        post(actor, "/document-jobs", command_body, 202)
        with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text()) as c:
            assert (
                c.execute(
                    "SELECT state FROM farm.document_jobs WHERE job_id=%s", (accepted["job_id"],)
                ).fetchone()[0]
                == "SUCCEEDED"
            )
