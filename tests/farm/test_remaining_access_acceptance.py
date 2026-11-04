"""剩余身份/照片/IAM路由验收。只在显式一次性审计库，无旧凭据或canonical seed。

微信exchange为合成提供方；IAM密码登录走真实ASGI/RPC，不代表真实微信或MFA验收。
"""

import hashlib
import io
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from psycopg.types.json import Jsonb
from test_photo_capture_dates import scene as isolated_scene  # noqa: F401
from test_stock_summary_rehearsal_postgres import rehearsal_dsns

from huahai_iot_admin.api import AdminSettings, create_admin_app
from huahai_iot_admin.function_permissions import FunctionPermissionService
from huahai_iot_admin.postgres_repository import PostgresAdminRepository
from huahai_iot_admin.security import hash_admin_password

FARM = "/api/iot/farm/v1"
ADMIN = "/api/iot/admin/v1"
ORIGIN = "http://127.0.0.1:4192"


def command(**values):
    return {"client_command_id": str(uuid4()), **values}


def expect(response, status=200):
    assert response.status_code == status, response.text
    return response.json()["data"]


def download_media(client, lease):
    return client.get(lease["url"], headers=lease["headers"])


def select(client, organization):
    selected = expect(client.post(FARM + "/auth/company-context", json={"organization_id": organization}))
    if selected.get("access_token"):
        client.headers["Authorization"] = "Bearer " + selected["access_token"]
    return selected


def upload(client, base, purpose="PHOTO"):
    image = io.BytesIO()
    Image.new("RGB", (4, 4), "green").save(image, format="PNG")
    raw = image.getvalue()
    ticket = expect(
        client.post(
            base + "/media/upload-tickets",
            json={
                "client_asset_id": str(uuid4()),
                "purpose": purpose,
                "content_type": "image/png",
                "byte_size": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
            },
        ),
        201,
    )
    assert (
        client.put(ticket["upload_url"], content=raw, headers={"Content-Type": "image/png"}).status_code
        == 200
    )
    expect(
        client.post(
            base + "/media/" + ticket["asset_id"] + "/complete",
            json=command(sha256=hashlib.sha256(raw).hexdigest()),
        )
    )
    return ticket["asset_id"]


def photo(client, base, **metadata):
    asset = upload(client, base)
    created = expect(
        client.post(base + "/photos", json=command(asset_id=asset, capture_kind="CAMERA", **metadata)), 201
    )
    return created, asset


def geometry(client, base, unit, longitude=120):
    expect(
        client.post(
            base + f"/units/{unit}/geometry-versions",
            json=command(
                expected_version=1,
                coordinate_system="WGS84",
                accuracy_m="1",
                source="独立权限验收合成位置",
                valid_from="2026-01-01T00:00:00Z",
                polygon=[
                    [longitude, 30],
                    [longitude + 0.01, 30],
                    [longitude + 0.01, 30.01],
                    [longitude, 30.01],
                    [longitude, 30],
                ],
            ),
        )
    )


@pytest.fixture
def access_scene(request, tmp_path):
    owner_dsn, _ = rehearsal_dsns()  # 两种文件、loopback端口、audit前缀先核验；无env直接skip。
    ids, _, _, clients, base, post, _ = request.getfixturevalue("isolated_scene")
    service = clients[0].app.state.farm_service

    def owner():
        return psycopg.connect(owner_dsn)

    def admin_connection():
        connection = owner()
        connection.execute("SET SESSION AUTHORIZATION huahai_admin_login")
        connection.commit()
        assert connection.execute("SELECT session_user,current_user").fetchone() == (
            "huahai_admin_login",
            "huahai_admin_login",
        )
        connection.rollback()
        return connection

    def grant_unit(user, unit):
        with owner() as c:
            c.execute(
                "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
                "SELECT organization_id,membership_id,%s,%s FROM farm.company_memberships "
                "WHERE organization_id=%s AND user_id=%s",
                (unit, ids["user"], ids["org"], user),
            )

    def iam():
        account, login, password = str(uuid4()), "access-" + uuid4().hex, uuid4().hex
        with owner() as c:
            c.execute(
                "INSERT INTO "
                "iam.admin_users(user_id,login_name,display_name,password_hash,status) "
                "VALUES(%s,%s,'独立A塘查看者',%s,'ACTIVE')",
                (account, login, hash_admin_password(password)),
            )
            c.execute(
                "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM "
                "iam.roles WHERE role_code='VIEWER'",
                (account,),
            )
            c.execute(
                "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
                (account, ids["org"]),
            )
            c.execute(
                "INSERT INTO iam.user_station_scopes(user_id,station_id) VALUES(%s,%s)", (account, ids["a"])
            )
            c.execute(
                "UPDATE farm.business_users SET linked_admin_user_id=%s WHERE user_id=%s",
                (account, ids["peer"]),
            )
        grant_unit(ids["peer"], ids["ua"])
        repository = PostgresAdminRepository(connect_factory=admin_connection)
        app = create_admin_app(
            repository=repository,
            farm_service=service,
            function_permission_service=FunctionPermissionService(repository),
            settings=AdminSettings(
                allowed_origins=frozenset({ORIGIN}),
                allow_insecure_loopback=True,
                cookie_secure=False,
                session_cookie_name="huahai_admin_session",
                mfa_cookie_name="huahai_admin_mfa",
                require_login_mfa=False,
                screens_enabled=True,
            ),
        )
        client = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})

        def login_now():
            result = expect(
                client.post(ADMIN + "/auth/login", json={"login_name": login, "password": password})
            )
            client.headers["X-CSRF-Token"] = result["csrf_token"]

        login_now()
        return SimpleNamespace(account=account, client=client, app=app, login=login_now)

    return SimpleNamespace(
        ids=ids,
        owner=owner,
        clients=clients,
        base=base,
        post=post,
        service=service,
        grant_unit=grant_unit,
        iam=iam,
    )


def test_fake_wechat_join_two_public_companies_and_rejoin_never_restores_old_scope(access_scene):
    e, token = access_scene, "synthetic-code-" + uuid4().hex
    ids, admin, first = e.ids, e.clients[0], e.ids["org"]
    second, hidden = str(uuid4()), str(uuid4())
    prefix = "独立申请-" + uuid4().hex
    with e.owner() as c:
        c.execute("UPDATE iot.organizations SET name=%s WHERE organization_id=%s", (prefix + "甲", first))
        for organization, visible in [(first, True), (second, True), (hidden, False)]:
            if organization != first:
                c.execute(
                    "INSERT INTO iot.organizations(organization_id,name) VALUES(%s,%s)",
                    (organization, prefix + organization[:4]),
                )
                c.execute(
                    "UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (organization,)
                )
                c.execute(
                    "INSERT INTO "
                    "farm.company_memberships(organization_id,user_id,role_code,scope_mode)"
                    " VALUES(%s,%s,'COMPANY_ADMIN','ALL_COMPANY')",
                    (organization, ids["user"]),
                )
            c.execute(
                "INSERT INTO "
                "farm.company_directory_settings(organization_id,public_join_enabled,public_summary,updated_by)"
                " VALUES(%s,%s,'仅公开申请简介',%s)",
                (organization, visible, ids["user"]),
            )
    calls = []

    def exchange(code):
        calls.append(code)
        return {"appid": "synthetic-acceptance-app", "openid": token} if code == token else None

    e.service.wechat_code_exchange = exchange
    newcomer = TestClient(admin.app)
    identity = expect(newcomer.post(FARM + "/auth/wechat", json={"code": token}))
    newcomer.headers["Authorization"] = "Bearer " + identity["access_token"]
    repeated = expect(TestClient(admin.app).post(FARM + "/auth/wechat", json={"code": token}))
    assert repeated["user"]["user_id"] == identity["user"]["user_id"]
    assert newcomer.post(FARM + "/auth/wechat", json={"code": token, "openid": "forged"}).status_code == 422
    assert calls == [token, token]
    public = expect(newcomer.get(FARM + "/companies/public-search", params={"q": prefix}))["items"]
    assert {row["organization_id"] for row in public} == {first, second}
    assert all(set(row) <= {"organization_id", "name", "public_summary"} for row in public)
    requests = {}
    for organization in [first, second]:
        assert (
            newcomer.post(FARM + "/auth/company-context", json={"organization_id": organization}).status_code
            == 403
        )
        request_body = command(note="合成身份申请，不是真实微信验收")
        requested = expect(
            newcomer.post(FARM + f"/companies/{organization}/join-requests", json=request_body), 201
        )
        assert (
            expect(newcomer.post(FARM + f"/companies/{organization}/join-requests", json=request_body), 201)[
                "request_id"
            ]
            == requested["request_id"]
        )
        requests[organization] = requested
    for organization, joined in requests.items():
        select(admin, organization)
        expect(
            admin.post(
                FARM + f"/organizations/{organization}/join-requests/{joined['request_id']}/decision",
                json=command(expected_version=1, decision="APPROVED", reason="独立身份确认"),
            )
        )
    for organization in [first, second]:
        select(newcomer, organization)
        bootstrap = expect(newcomer.get(FARM + f"/organizations/{organization}/bootstrap"))
        assert bootstrap["member"]["scope_mode"] == "SCOPED" and bootstrap["units"] == []
    assert newcomer.get(e.base + "/bootstrap").status_code == 403, "当前乙公司令牌不能借URL读甲公司"
    select(newcomer, first)
    user = identity["user"]["user_id"]
    e.grant_unit(user, ids["ua"])
    assert newcomer.get(e.base + f"/units/{ids['ua']}/workspace").status_code == 200
    with e.owner() as c:
        c.execute(
            "UPDATE farm.company_memberships SET status='LEFT' WHERE organization_id=%s AND user_id=%s",
            (first, user),
        )
    assert newcomer.get(e.base + f"/units/{ids['ua']}/workspace").status_code == 403
    fresh = expect(newcomer.post(FARM + "/auth/wechat", json={"code": token}))
    newcomer.headers["Authorization"] = "Bearer " + fresh["access_token"]
    rejoin = expect(
        newcomer.post(FARM + f"/companies/{first}/join-requests", json=command(note="重新申请")), 201
    )
    select(admin, first)
    expect(
        admin.post(
            e.base + f"/join-requests/{rejoin['request_id']}/decision",
            json=command(expected_version=1, decision="APPROVED", reason="仅重新入司，不恢复旧范围"),
        )
    )
    select(newcomer, first)
    assert expect(newcomer.get(e.base + "/bootstrap"))["units"] == []
    assert newcomer.get(e.base + f"/units/{ids['ua']}/workspace").status_code == 404


def test_company_photos_read_all_and_unique_archive_outside_unit_scope_does_not_grant_production(
    access_scene,
):
    e, now = access_scene, datetime.now(UTC).isoformat()
    admin, peer, ids = e.clients[0], e.clients[1], e.ids
    e.grant_unit(ids["peer"], ids["ua"])
    geometry(admin, e.base, ids["ub"])
    unassigned, _ = photo(admin, e.base, note="同公司未归档也共享")
    locator = {
        "capture_at": now,
        "time_source": "DEVICE",
        "latitude": 30.005,
        "longitude": 120.005,
        "coordinate_system": "WGS84",
        "accuracy_m": "1",
    }
    other, other_asset = photo(admin, e.base, **locator)
    own, own_asset = photo(peer, e.base, **locator)
    assert own["assignment_state"] == "UNIT_CYCLE"
    own_detail = expect(peer.get(e.base + "/photos/" + own["photo_id"]))
    assert own_detail["unit_id"] == ids["ub"]
    assert expect(peer.get(e.base + "/photos/" + other["photo_id"]))["allowed_actions"] == []
    assert peer.get(e.base + "/photos/" + unassigned["photo_id"]).status_code == 200
    visible = expect(peer.get(e.base + "/photos", params={"limit": 200}))["items"]
    assert {own["photo_id"], other["photo_id"], unassigned["photo_id"]} <= {
        row["photo_id"] for row in visible
    }
    for asset in [own_asset, other_asset]:
        signed = expect(peer.post(e.base + f"/media/{asset}/access-url", json={"purpose": "VIEW"}))
        assert download_media(peer, signed).status_code == 200
    for suffix in ["assignment-history", "content-history", "capture-date-history"]:
        assert peer.get(e.base + f"/photos/{other['photo_id']}/{suffix}").status_code == 200
    assert (
        peer.post(
            e.base + f"/photos/{other['photo_id']}/corrections",
            json=command(expected_version=1, note="不允许改别人", reason="共享不授权写"),
        ).status_code
        == 403
    )
    assert (
        peer.post(
            e.base + f"/photos/{other['photo_id']}/voids",
            json=command(expected_version=1, reason="共享不授权撤销"),
        ).status_code
        == 403
    )
    assert (
        peer.post(e.base + "/photos", json=command(asset_id=other_asset, capture_kind="ALBUM")).status_code
        == 403
    )
    assert peer.get(e.base + f"/units/{ids['ub']}/workspace").status_code == 404
    assert peer.get(FARM + f"/organizations/{uuid4()}/photos/{own['photo_id']}").status_code == 403


def test_ambiguous_company_geometry_is_not_made_unique_by_employee_scope(access_scene):
    e, ids = access_scene, access_scene.ids
    e.grant_unit(ids["peer"], ids["ua"])
    for unit in [ids["ua"], ids["ub"]]:
        geometry(e.clients[0], e.base, unit)
    captured, _ = photo(
        e.clients[1],
        e.base,
        capture_at=datetime.now(UTC).isoformat(),
        time_source="DEVICE",
        latitude=30.005,
        longitude=120.005,
        coordinate_system="WGS84",
        accuracy_m="1",
    )
    detail = expect(e.clients[1].get(e.base + "/photos/" + captured["photo_id"]))
    assert detail["assignment_state"] == "UNASSIGNED" and detail["unit_id"] is None
    assert detail["batch_contexts"] == []


def test_original_iot_batches_and_inspections_recheck_farm_unit_scope(access_scene):
    e, ids = access_scene, access_scene.ids
    b = e.post("/units", {"group_id": ids["ga"], "unit_type": "POND", "name": "同基地未授权B塘"})["unit_id"]
    stock_b = e.post(
        "/production/events",
        {
            "event_type": "STOCK",
            "unit_id": b,
            "species_id": ids["species"],
            "count": "10",
            "occurred_at": datetime.now(UTC).isoformat(),
        },
    )
    stock_a = expect(e.clients[0].get(e.base + f"/units/{ids['ua']}/workspace"))["source_batches"][0]
    iam = e.iam()
    inspections = []
    with e.owner() as c:
        for batch in [stock_a["batch_id"], stock_b["batch_id"]]:
            identifier = str(uuid4())
            c.execute(
                "INSERT INTO "
                "iot.inspection_records(inspection_id,batch_id,inspection_type,result_status,laboratory,sampled_at)"
                " VALUES(%s,%s,'OTHER','PENDING','TEST_GENERATOR',now())",
                (identifier, batch),
            )
            inspections.append(identifier)
    visible = expect(iam.client.get(ADMIN + "/batches"))
    assert stock_a["batch_id"] in {row["batch_id"] for row in visible}
    assert stock_b["batch_id"] not in {row["batch_id"] for row in visible}
    assert iam.client.get(ADMIN + "/batches/FARM-" + stock_a["batch_id"]).status_code == 200
    assert iam.client.get(ADMIN + "/batches/FARM-" + stock_b["batch_id"]).status_code == 404
    shown = expect(iam.client.get(ADMIN + "/inspections"))
    assert inspections[0] in {row["inspection_id"] for row in shown} and inspections[1] not in {
        row["inspection_id"] for row in shown
    }
    assert iam.client.get(ADMIN + "/inspections/" + inspections[1]).status_code == 404
    with e.owner() as c:
        c.execute(
            "UPDATE farm.member_scopes SET valid_until=greatest(now(),valid_from) WHERE "
            "organization_id=%s AND membership_id=(SELECT membership_id FROM "
            "farm.company_memberships WHERE organization_id=%s AND user_id=%s)",
            (ids["org"], ids["org"], ids["peer"]),
        )
    assert iam.client.get(ADMIN + "/batches/FARM-" + stock_a["batch_id"]).status_code == 404
    assert iam.client.get(ADMIN + "/inspections/" + inspections[0]).status_code == 404
    assert iam.client.get(ADMIN + "/stations").status_code == 200


def test_iam_private_urls_check_login_station_surface_and_account_without_hiding_company_photos(access_scene):
    e, ids = access_scene, access_scene.ids
    attachment = upload(e.clients[0], e.base, "ATTACHMENT")
    e.post(
        "/production/events",
        {
            "event_type": "OBSERVATION",
            "unit_id": ids["ua"],
            "occurred_at": datetime.now(UTC).isoformat(),
            "attachments": [attachment],
        },
    )
    _, shared = photo(e.clients[0], e.base)
    iam = e.iam()

    def signed(asset):
        return expect(iam.client.post(e.base + f"/media/{asset}/access-url", json={"purpose": "VIEW"}))

    original = signed(attachment)
    assert download_media(iam.client, original).status_code == 200
    assert download_media(TestClient(iam.app), original).status_code == 401
    expect(iam.client.post(ADMIN + "/auth/logout"))
    assert download_media(iam.client, original).status_code == 401
    iam.login()
    assert download_media(iam.client, original).status_code == 403
    fresh, shared_url = signed(attachment), signed(shared)
    own = upload(iam.client, e.base, "ATTACHMENT")
    expect(
        iam.client.post(
            e.base + "/production/events",
            json=command(
                event_type="OBSERVATION",
                unit_id=ids["ua"],
                occurred_at=datetime.now(UTC).isoformat(),
                attachments=[own],
            ),
        ),
        201,
    )
    own_url = signed(own)
    with e.owner() as c:
        c.execute(
            "UPDATE iam.user_station_scopes SET valid_until=clock_timestamp()+interval '250 milliseconds'"
            " WHERE user_id=%s",
            (iam.account,),
        )
    # 保留授权历史，合法安排未来失效后再验收旧链接的实时撤权。
    time.sleep(0.3)
    with e.owner() as c:
        assert c.execute(
            "SELECT bool_and(valid_until <= clock_timestamp()) FROM iam.user_station_scopes WHERE user_id=%s",
            (iam.account,),
        ).fetchone()[0]
    for url in [fresh, own_url]:
        assert download_media(iam.client, url).status_code in {403, 404}
    assert download_media(iam.client, shared_url).status_code == 200
    with e.owner() as c:
        another = str(uuid4())
        c.execute("INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'另一独立公司')", (another,))
        c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (another,))
        c.execute(
            "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
            (iam.account, another),
        )
        c.execute(
            "INSERT INTO "
            "iam.function_permission_sets(user_id,organization_id,grants,updated_by) "
            "VALUES(%s,%s,%s,%s)",
            (
                iam.account,
                ids["org"],
                Jsonb([{"permission_code": "surface.backend.access", "allowed": False}]),
                iam.account,
            ),
        )
    assert download_media(iam.client, shared_url).status_code == 403, (
        "另一公司可后台访问不替代照片所属公司的deny"
    )
    with e.owner() as c:
        c.execute(
            "UPDATE iam.function_permission_sets SET grants='[]'::jsonb,version=version+1"
            " WHERE user_id=%s AND organization_id=%s",
            (iam.account, ids["org"]),
        )
    assert download_media(iam.client, shared_url).status_code == 200
    with e.owner() as c:
        c.execute("UPDATE iam.admin_users SET status='DISABLED' WHERE user_id=%s", (iam.account,))
    assert download_media(iam.client, shared_url).status_code in {401, 403}
    own_pending = upload(e.clients[1], e.base)
    farm_url = expect(
        e.clients[1].post(e.base + f"/media/{own_pending}/access-url", json={"purpose": "VIEW"})
    )
    assert download_media(e.clients[1], farm_url).status_code == 200
    with e.owner() as c:
        c.execute("UPDATE farm.business_users SET status='DISABLED' WHERE user_id=%s", (ids["peer"],))
    assert download_media(e.clients[1], farm_url).status_code == 401


def test_farm_inventory_permission_is_independent_and_screen_only_still_cannot_write_backend(access_scene):
    e, ids = access_scene, access_scene.ids
    warehouse = e.post(
        "/warehouses", {"warehouse_type": "BASE", "station_id": ids["a"], "name": "独立权限测试仓"}
    )["warehouse_id"]
    product = e.post("/feed-products", {"name": "独立权限测试料", "brand": "合成"})["product_id"]
    lot = e.post("/feed-lots", {"product_id": product, "lot_number": str(uuid4())})["lot_id"]
    iam = e.iam()
    with e.owner() as c:
        c.execute(
            "INSERT INTO "
            "farm.member_scopes(organization_id,membership_id,warehouse_id,granted_by) "
            "SELECT organization_id,membership_id,%s,%s FROM farm.company_memberships "
            "WHERE organization_id=%s AND user_id=%s",
            (warehouse, ids["user"], ids["org"], ids["peer"]),
        )
    purchased = expect(
        iam.client.post(
            e.base + "/inventory/documents",
            json=command(
                document_type="PURCHASE",
                occurred_at=datetime.now(UTC).isoformat(),
                lines=[{"lot_id": lot, "quantity_kg": "10", "to_warehouse_id": warehouse}],
            ),
        ),
        201,
    )
    assert purchased["effect_status"] == "POSTED"
    assert iam.client.get(ADMIN + "/sensors").status_code == 200
    denied = iam.client.patch(
        ADMIN + "/gateways/nonexistent-acceptance", json={"version": 1, "firmware_version": "no-write"}
    )
    assert denied.status_code == 403
    with e.owner() as c:
        c.execute(
            "INSERT INTO "
            "iam.function_permission_sets(user_id,organization_id,surface_mode,grants,updated_by)"
            " VALUES(%s,%s,'SCREEN_ONLY','[]'::jsonb,%s)",
            (iam.account, ids["org"], iam.account),
        )
    assert expect(iam.client.get(ADMIN + "/me"))["function_access"]["surface_mode"] == "SCREEN_ONLY"
    assert iam.client.get(ADMIN + "/screens").status_code == 200
    assert iam.client.get(ADMIN + "/stations").status_code == 403
    assert iam.client.get(e.base + "/bootstrap").status_code == 403
    assert (
        iam.client.post(
            e.base + "/inventory/documents",
            json=command(
                document_type="PURCHASE",
                occurred_at=datetime.now(UTC).isoformat(),
                lines=[{"lot_id": lot, "quantity_kg": "1", "to_warehouse_id": warehouse}],
            ),
        ).status_code
        == 403
    )
