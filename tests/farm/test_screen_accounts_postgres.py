"""办公室大屏幕账号（第六期 Task 2，迁移 022）。只测主流程与安全：
超管建账号 → 账号密码登录电脑 → 只能进大屏、只看到所选基地、后台与农事接口都被拒、
不在人员名单里；场长越界被拒、看不到全公司的账号；重设密码 / 改范围 / 停用后旧会话失效；
重复登录名 409；迁移 022 来回执行一次。
农事侧用小程序公司会话（huahai_farm_runtime），电脑侧用真实 /auth/login（huahai_admin_login），
连本机任务专用测试库。"""

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from people_scene import _session, data, error, new_phone, owner, scene, standard_people  # noqa: F401
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

ROOT = Path(__file__).resolve().parents[2]
ADMIN, FARM = "/api/iot/admin/v1", "/api/iot/farm/v1"
ORIGIN = "https://screen-accounts.test"
PASSWORD = "Screen-pass-2026"


def dsn_as(user):
    parsed = conninfo_to_dict((ROOT / ".local/farm-dev/owner-dsn").read_text().strip())
    parsed["user"] = user
    return make_conninfo(**parsed)


@pytest.fixture(scope="module")
def admin_app(tmp_path_factory):
    if not (ROOT / ".local/farm-dev/owner-dsn").exists():
        pytest.skip("未起本机专用测试库（scripts/dev/live_test_db.sh up）")
    from huahai_iot_admin.api import AdminSettings, create_admin_app
    from huahai_iot_admin.function_permissions import (
        PERMISSION_CATALOG,
        ROLE_DEFAULTS,
        FunctionPermissionService,
    )
    from huahai_iot_admin.postgres_repository import PostgresAdminRepository
    from huahai_iot_farm.repository import PostgresFarmRepository
    from huahai_iot_farm.service import FarmService

    with owner() as c:
        # 线上结构测试库只有表结构：补 VIEWER 等系统角色、权限目录与 VIEWER 基线
        # （同 test_login_records_postgres）
        c.execute(
            "INSERT INTO iam.roles(role_code,name) VALUES('PLATFORM_SUPER_ADMIN','平台超级管理员'),"
            "('ORG_ADMIN','组织管理员'),('VIEWER','只读用户') ON CONFLICT (role_code) DO NOTHING"
        )
        for item in PERMISSION_CATALOG:
            resource, _, action = item["code"].partition(":")
            c.execute(
                "INSERT INTO iam.permissions(permission_code,resource,action,risk_level,"
                "maker_checker_required) VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                (item["code"], resource, action or "access", item["risk_level"],
                 item["maker_checker_required"]),
            )
            c.execute(
                "INSERT INTO iam.function_permission_catalog(permission_code,label,group_code,platform_only) "
                "VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                (item["code"], item["label"], item["group"], item["platform_only"]),
            )
        c.execute(
            "INSERT INTO iam.role_permissions(role_id,permission_id) SELECT r.role_id,p.permission_id "
            "FROM iam.roles r,iam.permissions p WHERE r.role_code='VIEWER' AND p.permission_code=ANY(%s) "
            "ON CONFLICT DO NOTHING",
            (list(ROLE_DEFAULTS["VIEWER"]),),
        )

    def clock():
        return datetime.now(UTC)

    repo = PostgresAdminRepository(connect_factory=lambda: psycopg.connect(dsn_as("huahai_admin_login")))
    storage = tmp_path_factory.mktemp("farm")
    farm_service = FarmService(
        PostgresFarmRepository(
            lambda: psycopg.connect((ROOT / ".local/farm-dev/runtime-dsn").read_text().strip())
        ),
        private_storage_root=storage,
        local_test_mode=True,
    )
    app = create_admin_app(
        repository=repo,
        now=clock,
        farm_service=farm_service,
        settings=AdminSettings(
            allowed_origins=frozenset({ORIGIN}), require_login_mfa=False, screens_enabled=True
        ),
        function_permission_service=FunctionPermissionService(repo, clock=clock, require_mfa=False),
    )
    app.state.farm_storage = storage
    app.state.farm_service = farm_service
    return app


def computer(admin_app):
    return TestClient(admin_app, base_url=ORIGIN, headers={"Origin": ORIGIN})


def login(pc, login_name, password=PASSWORD):
    response = pc.post(ADMIN + "/auth/login", json={"login_name": login_name, "password": password})
    if response.status_code == 200:
        body = response.json()["data"]
        assert body["status"] == "AUTHENTICATED", body
        pc.headers["X-CSRF-Token"] = body["csrf_token"]
    return response.status_code


def publish(*stations):
    """直接写已发布的大屏状态（只看大屏的账号只在目录里看到已发布的大屏）。"""
    with owner() as c:
        for station in stations:
            c.execute(
                "INSERT INTO iot.screen_configuration_state(kind,target_id,station_id,version,state) "
                "VALUES('station',%s,%s,1,%s) ON CONFLICT DO NOTHING",
                (station, station, Jsonb({"screen": {
                    "station_id": station, "slug": "s-" + station[:8], "status": "ACTIVE",
                    "published_revision_id": str(uuid4())}})),
            )


def new_login():
    return "screen_" + uuid4().hex[:12]


def create(client, s, login_name, scope, name="东平大厅屏", password=PASSWORD):
    return client.post(s.path("/screen-accounts"), json={
        "name": name, "login_name": login_name, "password": password, "scope": scope})


def other_company_boss(s):
    """另一家公司的公司超级管理员（小程序公司会话）。"""
    org, user = uuid4(), uuid4()
    with owner() as c:
        c.execute("INSERT INTO iot.organizations(organization_id,name) VALUES(%s,%s)",
                  (org, "别家" + org.hex[:6]))
        c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (org,))
        c.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'别家超管')", (user,))
        c.execute(
            "INSERT INTO farm.wechat_identities(user_id,appid,openid) VALUES(%s,'wx-p6-screen',%s)",
            (user, "openid-" + user.hex),
        )
        member = c.execute(
            "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
            "VALUES(%s,%s,'COMPANY_ADMIN','ALL_COMPANY') RETURNING membership_id",
            (org, user),
        ).fetchone()["membership_id"]
        c.execute(
            "INSERT INTO farm.company_permission_owners(organization_id,user_id,membership_id,state,version,"
            "appointed_by) VALUES(%s,%s,%s,'ACTIVE',1,%s)",
            (org, user, member, user),
        )
    return org, TestClient(s.app, headers={"Authorization": "Bearer " + _session(user, org)})


def test_super_admin_creates_screen_account_that_only_sees_chosen_station(scene, admin_app):  # noqa: F811
    s = scene
    standard_people(s)
    boss = s.client("超管")
    publish(s.ids.east, s.ids.west)
    login_name = new_login()

    assert error(create(boss, s, "sms_abcd", {"mode": "STATIONS", "station_ids": [s.ids.east]}), 422) == (
        "LOGIN_NAME_INVALID")
    assert error(create(boss, s, login_name, {"mode": "STATIONS", "station_ids": [s.ids.east]},
                        password="short"), 422) == "PASSWORD_TOO_SHORT"
    item = data(create(boss, s, login_name, {"mode": "STATIONS", "station_ids": [s.ids.east]}), 201)
    assert item["name"] == "东平大厅屏" and item["login_name"] == login_name
    assert item["scope"] == {"mode": "STATIONS", "station_ids": [s.ids.east], "label": "东平基地"}
    assert (item["status"], item["last_login_at"], item["can_manage"]) == ("ACTIVE", None, True)
    assert error(create(boss, s, login_name, {"mode": "ALL_COMPANY"}), 409) == "LOGIN_NAME_TAKEN"

    with computer(admin_app) as pc:
        assert login(pc, login_name) == 200
        me = pc.get(ADMIN + "/me").json()["data"]
        assert me["function_access"]["surface_mode"] == "SCREEN_ONLY"
        assert "surface.backend.access" not in me["function_access"]["effective_permissions"]
        screens = pc.get(ADMIN + "/screens")
        assert screens.status_code == 200, screens.text
        assert [row["station_id"] for row in screens.json()["data"]["items"]] == [s.ids.east]
        # 后台与农事（人员、自己的大屏幕账号）接口一律拒绝
        assert pc.get(ADMIN + "/stations").status_code == 403
        assert pc.get(FARM + f"/organizations/{s.ids.org}/members").status_code == 403
        assert pc.get(FARM + f"/organizations/{s.ids.org}/screen-accounts").status_code == 403
        assert create(pc, s, new_login(), {"mode": "ALL_COMPANY"}).status_code == 403
        station = {"organization_id": str(s.ids.org), "name": "越权基地", "station_type": "AQUACULTURE"}
        assert pc.post(ADMIN + "/stations", json=station).status_code == 403

    items = data(boss.get(s.path("/screen-accounts")))["items"]
    assert [i["login_name"] for i in items] == [login_name] and items[0]["last_login_at"]
    members = data(boss.get(s.path("/members")))
    rows = members["items"] if isinstance(members, dict) else members
    names = {row["display_name"] for row in rows}
    assert "东平大厅屏" not in names and "超管" in names


def test_station_manager_only_manages_own_station_accounts(scene):  # noqa: F811
    s = scene
    standard_people(s)
    boss, east_manager = s.client("超管"), s.client("东平场长")

    company_wide = data(create(boss, s, new_login(), {"mode": "ALL_COMPANY"}, name="总部大厅屏"), 201)
    assert company_wide["scope"]["label"] == "全公司"
    west = {"mode": "STATIONS", "station_ids": [s.ids.west]}
    assert error(create(east_manager, s, new_login(), west), 403) == "SCOPE_OUTSIDE_STATION"
    everywhere = {"mode": "ALL_COMPANY"}
    assert error(create(east_manager, s, new_login(), everywhere), 403) == "SCOPE_OUTSIDE_STATION"
    own = data(create(east_manager, s, new_login(), {"mode": "STATIONS", "station_ids": [s.ids.east]}), 201)

    seen = [i["screen_account_id"] for i in data(east_manager.get(s.path("/screen-accounts")))["items"]]
    assert seen == [own["screen_account_id"]]  # 看不到全公司的账号
    path = s.path(f"/screen-accounts/{company_wide['screen_account_id']}")
    assert error(east_manager.patch(path, json={"status": "SUSPENDED"}), 404) == "RESOURCE_NOT_FOUND"
    own_path = s.path(f"/screen-accounts/{own['screen_account_id']}")
    assert error(east_manager.patch(own_path, json={"scope": west}), 403) == "SCOPE_OUTSIDE_STATION"
    assert error(east_manager.patch(own_path, json={"scope": everywhere}), 403) == "SCOPE_OUTSIDE_STATION"
    # 别家公司的超管：看不到、改不了本公司的账号
    other_org, other_boss = other_company_boss(s)
    assert other_boss.get(s.path("/screen-accounts")).status_code in {403, 404}
    assert other_boss.patch(path, json={"status": "SUSPENDED"}).status_code in {403, 404}
    foreign = f"{FARM}/organizations/{other_org}/screen-accounts/{company_wide['screen_account_id']}"
    assert error(other_boss.patch(foreign, json={"status": "SUSPENDED"}), 404) == "RESOURCE_NOT_FOUND"
    assert data(other_boss.get(f"{FARM}/organizations/{other_org}/screen-accounts"))["items"] == []
    assert error(s.client("东平养殖员").get(s.path("/screen-accounts")), 403) == "SCOPE_FORBIDDEN"

    # 全公司的账号：本公司之后新建的基地自动能看
    station = uuid4()
    with owner() as c:
        c.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
            "VALUES(%s,%s,%s,'南平基地','AQUACULTURE')",
            (station, s.ids.org, "P6S-" + station.hex[:12]),
        )
        covered = c.execute(
            "SELECT count(*) AS n FROM iam.user_station_scopes ss JOIN iam.screen_accounts a "
            "ON a.admin_user_id=ss.user_id WHERE a.screen_account_id=%s AND ss.station_id=%s "
            "AND ss.valid_until IS NULL",
            (company_wide["screen_account_id"], station),
        ).fetchone()["n"]
    assert covered == 1


def test_reset_password_scope_change_and_suspend_sign_the_screen_out(scene, admin_app):  # noqa: F811
    s = scene
    standard_people(s)
    boss = s.client("超管")
    login_name = new_login()
    item = data(create(boss, s, login_name, {"mode": "STATIONS", "station_ids": [s.ids.east]}), 201)
    path = s.path(f"/screen-accounts/{item['screen_account_id']}")

    with computer(admin_app) as pc1, computer(admin_app) as pc2, computer(admin_app) as pc3:
        assert login(pc1, login_name) == 200
        data(boss.post(path + "/password", json={"password": "Another-pass-2026"}))
        assert pc1.get(ADMIN + "/me").status_code == 401
        assert login(pc2, login_name) == 401  # 旧密码不能再登录
        assert login(pc2, login_name, "Another-pass-2026") == 200

        changed = data(boss.patch(path, json={"scope": {"mode": "STATIONS", "station_ids": [s.ids.west]}}))
        assert changed["scope"]["station_ids"] == [s.ids.west]
        assert pc2.get(ADMIN + "/me").status_code == 401

        assert login(pc3, login_name, "Another-pass-2026") == 200
        with owner() as c:  # 空修改不动版本；改名称时把漂移的“只看大屏”拉回来
            version = c.execute("SELECT version FROM iam.screen_accounts WHERE screen_account_id=%s",
                                (item["screen_account_id"],)).fetchone()["version"]
            data(boss.patch(path, json={}))
            assert c.execute("SELECT version FROM iam.screen_accounts WHERE screen_account_id=%s",
                             (item["screen_account_id"],)).fetchone()["version"] == version
            c.execute("UPDATE iam.function_permission_sets SET surface_mode='BACKEND_AND_SCREEN' "
                      "WHERE user_id=(SELECT admin_user_id FROM iam.screen_accounts "
                      "WHERE screen_account_id=%s)",
                      (item["screen_account_id"],))
        renamed = data(boss.patch(path, json={"name": "西平大厅屏"}))
        assert renamed["name"] == "西平大厅屏"
        assert pc3.get(ADMIN + "/me").status_code == 200  # 改名称不让屏幕掉线
        assert pc3.get(ADMIN + "/me").json()["data"]["function_access"]["surface_mode"] == "SCREEN_ONLY"
        assert data(boss.patch(path, json={"status": "SUSPENDED"}))["status"] == "SUSPENDED"
        assert pc3.get(ADMIN + "/me").status_code == 401
        assert login(pc3, login_name, "Another-pass-2026") == 401
        data(boss.patch(path, json={"status": "ACTIVE"}))
        assert login(pc3, login_name, "Another-pass-2026") == 200


def publish_revision(*stations):
    """写一张已发布、带发布版本的大屏（塘口接口要读发布版本的配置）。"""
    from huahai_iot_admin.screens import ScreenConfig

    with owner() as c:
        for station in stations:
            revision = str(uuid4())
            state = {
                "storage_version": 1,
                "screen": {"station_id": station, "slug": station, "status": "ACTIVE", "version": 1,
                           "published_revision_id": revision},
                "draft": {"version": 1, "config": ScreenConfig(title="大屏").model_dump()},
                "revisions": [{"revision_id": revision, "revision_no": 1,
                               "config": ScreenConfig(title="大屏").model_dump(),
                               "published_by": None, "published_at": datetime.now(UTC).isoformat(),
                               "hash": "0" * 64}],
                "idempotency": {},
            }
            c.execute(
                "INSERT INTO iot.screen_configuration_state(kind,target_id,station_id,version,state) "
                "VALUES('station',%s,%s,1,%s)",
                (station, station, Jsonb(state)),
            )


def test_screen_account_reads_ponds_of_its_own_station_only(scene, admin_app):  # noqa: F811
    s = scene
    standard_people(s)
    boss = s.client("超管")
    publish_revision(s.ids.east, s.ids.west)
    east_unit, west_unit = s.ids.units["east"][0], s.ids.units["west"][0]
    login_name, plain_viewer = new_login(), new_login()
    data(create(boss, s, login_name, {"mode": "STATIONS", "station_ids": [s.ids.east]}), 201)
    # 对照：一模一样的电脑账号（VIEWER、只看大屏、东平基地），但不是大屏幕账号
    data(create(boss, s, plain_viewer, {"mode": "STATIONS", "station_ids": [s.ids.east]}, name="对照"), 201)
    with owner() as c:
        c.execute("DELETE FROM iam.screen_accounts WHERE admin_user_id="
                  "(SELECT user_id FROM iam.admin_users WHERE login_name=%s)", (plain_viewer,))

    with computer(admin_app) as pc:
        assert login(pc, login_name) == 200
        ponds = pc.get(ADMIN + f"/screens/{s.ids.east}/ponds")
        assert ponds.status_code == 200, ponds.text
        body = ponds.json()["data"]
        assert {row["unit_id"] for row in body["items"]} == set(s.ids.units["east"])
        assert body["read_only"] is True
        detail = pc.get(ADMIN + f"/screens/{s.ids.east}/ponds/{east_unit}/snapshot",
                        params={"include_history": "false"})  # 本机库没有历史索引
        assert detail.status_code == 200, detail.text
        assert detail.json()["data"]["unit"]["unit_id"] == east_unit
        alerts = pc.get(ADMIN + f"/screens/{s.ids.east}/pond-critical-alerts")
        assert alerts.status_code == 200, alerts.text
        # 别的基地：大屏本身不可见；本基地大屏里点别的基地的塘也不存在
        assert pc.get(ADMIN + f"/screens/{s.ids.west}/ponds").status_code == 404
        assert pc.get(ADMIN + f"/screens/{s.ids.east}/ponds/{west_unit}/snapshot").status_code == 404

    with computer(admin_app) as pc:
        assert login(pc, plain_viewer) == 200
        refused = pc.get(ADMIN + f"/screens/{s.ids.east}/ponds")
        assert refused.status_code == 403, refused.text


def lab_document(admin_app, s, unit):
    """一份挂在这口塘上的化验单（PDF 原件写进本机私有存储）。返回 document_id。"""
    import hashlib

    content = b"%PDF-1.4 screen lab report"
    asset, document, author = uuid4(), uuid4(), s.ids.people["超管"]
    (admin_app.state.farm_storage / str(asset)).write_bytes(content)
    with owner() as c:
        c.execute(
            "INSERT INTO farm.media_assets(asset_id,organization_id,uploaded_by,client_asset_id,sha256,content_type,"
            "byte_size,upload_state,upload_purpose) VALUES(%s,%s,%s,%s,%s,'application/pdf',%s,'VERIFIED','LAB_REPORT')",
            (asset, s.ids.org, author, uuid4(), hashlib.sha256(content).hexdigest(), len(content)),
        )
        c.execute(
            "INSERT INTO farm.lab_documents(organization_id,document_id,unit_ids,title,current_version,status,created_by,"
            "model_version) VALUES(%s,%s,%s,'塘口化验单',1,'ACTIVE',%s,2)",
            (s.ids.org, document, [unit], author),
        )
        c.execute(
            "INSERT INTO farm.lab_document_versions(organization_id,document_id,version,asset_id,payload,created_by) "
            "VALUES(%s,%s,1,%s,%s,%s)",
            (s.ids.org, document, asset, Jsonb({"schema_version": 2, "unit_ids": [unit], "filename": "化验单.pdf",
                                                "title": "塘口化验单"}), author),
        )
    return str(document)


def sms_computer(admin_app, phone):
    """只看大屏的人用短信登录电脑：开户走真实的 admin_rpc.ensure_member_shadow_account（huahai_admin_login），
    会话按短信登录发的会话直接写入（本机没有短信服务）。返回带会话的电脑。"""
    import hashlib
    import secrets

    from huahai_iot_admin.api import SESSION_COOKIE
    from huahai_iot_admin.security import hash_admin_password, token_hash

    hashed = hashlib.sha256(phone.encode()).hexdigest()
    with psycopg.connect(dsn_as("huahai_admin_login"), autocommit=True) as c:
        account = c.execute("SELECT admin_rpc.ensure_member_shadow_account(%s,%s,%s)",
                            (phone, hashed, hash_admin_password(PASSWORD))).fetchone()[0]
    assert account
    raw, csrf, sid = secrets.token_urlsafe(32), secrets.token_urlsafe(32), uuid4()
    with owner() as c:
        c.execute(
            "INSERT INTO iam.admin_sessions(session_id,session_family_id,user_id,user_version,token_hash,"
            "csrf_hash,issued_at,last_seen_at,idle_expires_at,absolute_expires_at,auth_time,mfa_assurance) "
            "SELECT %s,%s,user_id,version,%s,%s,now(),now(),now()+interval '1 hour',"
            "now()+interval '2 hours',now(),'TOTP' FROM iam.admin_users WHERE user_id=%s",
            (sid, uuid4(), token_hash(raw), token_hash(csrf), account),
        )
        c.execute("INSERT INTO iam.admin_session_tokens(token_hash,session_id,csrf_hash,issued_at) "
                  "VALUES(%s,%s,%s,now())", (token_hash(raw), sid, token_hash(csrf)))
    pc = computer(admin_app)
    pc.cookies.set(SESSION_COOKIE, raw)
    pc.headers["X-CSRF-Token"] = csrf
    return pc


def test_screen_viewers_see_readings_devices_and_alerts_of_own_station_read_only(scene, admin_app):  # noqa: F811
    """用户决定（2026-11-24）：只看大屏的人和大屏幕账号在大屏上能看读数、趋势、设备、预警；只读、只限自己的基地。"""
    s = scene
    standard_people(s)
    boss = s.client("超管")
    publish_revision(s.ids.east, s.ids.west)
    east_unit, west_unit = s.ids.units["east"][0], s.ids.units["west"][0]
    screen_login, phone = new_login(), new_phone()
    data(create(boss, s, screen_login, {"mode": "STATIONS", "station_ids": [s.ids.east]}), 201)
    s.person("东平看屏人", "SCREEN_VIEWER", phone=phone, scopes=[("station", s.ids.east)])
    screen_pc = computer(admin_app)
    assert login(screen_pc, screen_login) == 200
    east_doc, west_doc = lab_document(admin_app, s, east_unit), lab_document(admin_app, s, west_unit)

    for pc in (screen_pc, sms_computer(admin_app, phone)):
        with pc:
            granted = pc.get(ADMIN + "/me").json()["data"]["function_access"]["effective_permissions"]
            assert set(granted) == {"screen:read", "surface.screen.access"}  # 进不了后台
            # 本机库没有历史索引（TDengine），快照不带历史目录；趋势模块照样按权限出状态
            snap = pc.get(ADMIN + f"/screens/{s.ids.east}/ponds/{east_unit}/snapshot",
                          params={"include_history": "false"})
            assert snap.status_code == 200, snap.text
            body = snap.json()["data"]
            assert body["unit"]["unit_id"] == east_unit and body["read_only"] is True
            for module in ("metrics", "trends", "devices", "alerts"):
                assert body["module_status"][module] not in {"FORBIDDEN", "DISABLED"}, (module, body)
            assert isinstance(body["observations"], list) and isinstance(body["alerts"], list)
            critical = pc.get(ADMIN + f"/screens/{s.ids.east}/pond-critical-alerts")
            assert critical.status_code == 200, critical.text
            assert critical.json()["data"]["module_status"] in {"OK", "NO_DATA"}
            center = pc.get(ADMIN + "/screen-overview/pond-alerts", params={"station_id": s.ids.east})
            assert center.status_code == 200, center.text
            assert isinstance(center.json()["data"]["items"], list)
            assert "label" not in center.json()["data"]["health"]
            # 大屏上挂在本塘的化验单：只读可看、可下载原件
            docs = pc.get(ADMIN + f"/screens/{s.ids.east}/ponds/{east_unit}/documents")
            assert docs.status_code == 200, docs.text
            assert [row["document_id"] for row in docs.json()["data"]["items"]] == [east_doc]
            original = pc.get(ADMIN + f"/screens/{s.ids.east}/ponds/{east_unit}/documents/{east_doc}/versions/1/original")
            assert original.status_code == 200, original.text
            assert original.content.startswith(b"%PDF")
            assert pc.get(ADMIN + f"/screens/{s.ids.west}/ponds/{west_unit}/documents").status_code == 404
            assert pc.get(ADMIN + f"/screens/{s.ids.east}/ponds/{west_unit}/documents/{west_doc}"
                                  "/versions/1/original").status_code == 404
            # 别的基地：看不到
            assert pc.get(ADMIN + f"/screens/{s.ids.west}/ponds/{west_unit}/snapshot").status_code == 404
            assert pc.get(ADMIN + f"/screens/{s.ids.east}/ponds/{west_unit}/snapshot").status_code == 404
            assert pc.get(ADMIN + "/screen-overview/pond-alerts",
                          params={"station_id": s.ids.west}).status_code == 404
            # 写：处理预警一律拒绝（电脑会话进不了农事写接口）
            claim = pc.post(FARM + f"/organizations/{s.ids.org}/alerts/{uuid4()}/claim",
                            json={"client_command_id": str(uuid4()), "revision": 1})
            assert claim.status_code == 403, claim.text

    # 只在大屏里放开：同一个人在小程序 / 农事接口仍看不到预警、不能处理预警
    mini = s.client("东平看屏人")
    assert mini.get(s.path("/alerts")).status_code == 403
    claim = mini.post(s.path(f"/alerts/{uuid4()}/claim"), json={"client_command_id": str(uuid4()), "revision": 1})
    assert claim.status_code == 403, claim.text
    granted = set(data(mini.get(s.path("/bootstrap")))["member"]["permissions"])
    assert not granted & {"iot.telemetry.read", "iot.alerts.read", "collection.read", "lab.read"}
    assert mini.get(s.path("/lab-documents")).status_code == 403


def test_migration_022_round_trip():
    owner_dsn = (ROOT / ".local/farm-dev/owner-dsn").read_text().strip()
    info = conninfo_to_dict(owner_dsn)
    assert info["host"] == "127.0.0.1" and info["port"] != "55801"
    up = ROOT / "sql/baseline/next/022_screen_accounts.sql"
    down = ROOT / "sql/baseline/next/rollback/022_screen_accounts_down.sql"

    def run(path):
        with psycopg.connect(owner_dsn, autocommit=True) as c:
            c.execute(path.read_text())  # 文件自带 BEGIN / COMMIT

    def present(c):
        return c.execute(
            "SELECT to_regclass('iam.screen_accounts') IS NOT NULL AS t, "
            "to_regprocedure('farm.screen_account_create(text,text,text,text,uuid[])') IS NOT NULL AS f, "
            "EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='screen_accounts_new_station') AS g"
        ).fetchone()

    with owner() as c:
        accounts = [r["admin_user_id"] for r in c.execute("SELECT admin_user_id FROM iam.screen_accounts")]
    run(down)
    run(down)
    with owner() as c:
        assert present(c) == {"t": False, "f": False, "g": False}
        if accounts:  # 回退后已建的大屏幕电脑账号停用、不能再登录
            statuses = {r["status"] for r in c.execute(
                "SELECT status FROM iam.admin_users WHERE user_id=ANY(%s)", (accounts,))}
            assert statuses == {"DISABLED"}
    run(up)
    run(up)
    with owner() as c:
        assert present(c) == {"t": True, "f": True, "g": True}
