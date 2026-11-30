"""保险公司的大屏幕账号读保险接口（第 5 期 Task 3），以及保险电脑会话的写请求核 CSRF。

- 大屏幕账号用 077 的 admin_rpc.insurer_display_create 真实建出（提交进库），再给它的电脑账号插一条后台会话；
- 电脑会话用自建的 iam_authenticator（请求头 X-Test-Pc 选身份），直接构造带 insurer_display: True 的 principal
  （Task 2 在 farm_iam_authenticator 里加这个标记），做法同 test_insurer_preview_postgres；
- 假 authenticator 照真的那样：会话已作废 / 电脑账号停用 → 返回 None（401）；write=True 时核 X-CSRF-Token（403）。
  另有一个 "stale" 身份不核会话，用来证明即使入口放过，库里也读不到任何东西。
前提：本地专用测试库（已执行 070–077）。"""

import json

from fastapi.testclient import TestClient
from insurer_scene import ALL, as_platform, grant, ins, scene  # noqa: F401
from people_scene import RUNTIME_DSN, command, data, error, owner
from test_insurer_preview_postgres import _admin_user, _claims, _photo
from test_insurers_070_postgres import _cmd

INS = "/api/iot/farm/v1/insurer"
CSRF = "csrf-ok"
DISPLAY_NAME = "东区大屏"


def _display_account(ins):  # noqa: F811
    """在 ins 的保险公司下建一个大屏幕账号，并给它的电脑账号开一条后台会话。"""
    from uuid import uuid4

    with owner() as c:  # 线上结构测试库只有表结构：补系统角色 VIEWER（同 test_screen_accounts_postgres）
        c.execute("INSERT INTO iam.roles(role_code,name) VALUES('VIEWER','只读用户') ON CONFLICT (role_code) DO NOTHING")
    account = as_platform(
        ins,
        "SELECT admin_rpc.insurer_display_create(%s,%s,%s,%s,%s::jsonb)",
        (ins.insurer["insurer_id"], DISPLAY_NAME, "insd_" + uuid4().hex[:12], "$argon2id$test", _cmd()),
    )
    with owner() as c:
        admin = c.execute(
            "SELECT admin_user_id FROM iam.insurer_display_accounts WHERE display_account_id=%s",
            (account["display_account_id"],),
        ).fetchone()["admin_user_id"]
        session = c.execute(
            "INSERT INTO iam.admin_sessions(session_family_id,user_id,user_version,token_hash,csrf_hash,"
            "idle_expires_at,absolute_expires_at,auth_time,mfa_assurance) SELECT %s,user_id,version,%s,%s,"
            "now()+interval '1 hour',now()+interval '2 hours',now(),'TOTP' "
            "FROM iam.admin_users WHERE user_id=%s RETURNING session_id",
            (uuid4(), uuid4().hex * 2, "f" * 64, admin),
        ).fetchone()["session_id"]
    return account, str(admin), str(session)


def _live(admin, session):
    with owner() as c:
        return c.execute(
            "SELECT EXISTS(SELECT 1 FROM iam.admin_sessions s JOIN iam.admin_users u ON u.user_id=s.user_id "
            "WHERE s.session_id=%s AND s.user_id=%s AND s.revoked_at IS NULL AND u.status='ACTIVE') AS ok",
            (session, admin),
        ).fetchone()["ok"]


def _computers(ins, tmp_path):  # noqa: F811
    """display（大屏幕账号）、stale（同一个大屏幕账号但入口不核会话）、person（保险人员的电脑会话）。"""
    import psycopg

    from huahai_iot_farm import create_farm_app
    from huahai_iot_farm.repository import fail

    account, display_admin, display_session = _display_account(ins)
    person_admin, person_session = _admin_user(ins.person)
    display = {"admin_user_id": display_admin, "admin_session_id": display_session,
               "insurer_display": True, "insurer_display_name": DISPLAY_NAME}
    principals = {
        "display": display,
        "stale": display,
        "person": {"admin_user_id": person_admin, "admin_session_id": person_session},
    }

    def iam(request, write):
        name = request.headers.get("X-Test-Pc")
        found = principals.get(name)
        if not found:
            return None
        if name != "stale" and not _live(found["admin_user_id"], found["admin_session_id"]):
            return None
        if write and request.headers.get("X-CSRF-Token") != CSRF:
            fail("CSRF_INVALID", "请刷新页面后重试", 403)
        return {"platform_super_admin": False, "organization_ids": None, "station_ids": None, **found}

    app = create_farm_app(
        lambda: psycopg.connect(RUNTIME_DSN.read_text().strip()),
        private_storage_root=tmp_path, local_test_mode=True, iam_authenticator=iam,
    )
    clients = {name: TestClient(app, headers={"X-Test-Pc": name, "X-CSRF-Token": CSRF}) for name in principals}
    clients["account"] = account
    clients["display_admin"] = display_admin
    return clients


def _unit_ids(body):
    return [u["unit_id"] for g in body["groups"] for u in g["units"]]


def test_display_account_sees_exactly_the_insurers_grants(ins, tmp_path):  # noqa: F811
    pcs = _computers(ins, tmp_path)
    pc = pcs["display"]
    grant(ins, [ins.pond_a], ALL)
    home = data(pc.get(f"{INS}/home"))
    assert _unit_ids(home) == [ins.pond_a]
    assert home == data(ins.client.get(f"{INS}/home"))
    assert data(pc.get(f"{INS}/units")) == data(ins.client.get(f"{INS}/units"))
    assert data(pc.get(f"{INS}/units/{ins.pond_a}"))["unit_id"] == ins.pond_a
    assert error(pc.get(f"{INS}/units/{ins.pond_b}"), 404) == "RESOURCE_NOT_FOUND"
    # 带 as_insurer（预览只给平台超管）→ 404，哪怕就是自己的保险公司
    me = f"as_insurer={ins.insurer['insurer_id']}"
    for path in ("/home", f"/units/{ins.pond_a}", "/me", "/units"):
        assert error(pc.get(f"{INS}{path}?{me}"), 404) == "RESOURCE_NOT_FOUND", path


def test_display_account_never_gets_a_business_user(ins, tmp_path):  # noqa: F811
    pcs = _computers(ins, tmp_path)
    pc = pcs["display"]
    asset, raw = _photo(ins, ins.pond_a)
    grant(ins, [ins.pond_a], ALL)
    with owner() as c:
        before = c.execute("SELECT count(*) AS n FROM farm.business_users").fetchone()["n"]

    data(pc.get(f"{INS}/me"))
    data(pc.get(f"{INS}/home"))
    data(pc.get(f"{INS}/units/{ins.pond_a}"))
    data(pc.get(f"{INS}/units/{ins.pond_a}/photos"))
    lease = data(pc.post(f"{INS}/units/{ins.pond_a}/media/{asset}/access"))
    assert _claims(lease)["actor"] is None
    got = pc.get(lease["url"], headers=lease["headers"])
    assert got.status_code == 200 and got.content == raw
    # 公司接口：不能借机建业务人员
    assert error(pc.get(ins.s.path("/bootstrap")), 403) == "INSURER_SCREEN_ONLY"

    with owner() as c:
        assert c.execute("SELECT count(*) AS n FROM farm.business_users").fetchone()["n"] == before
        assert c.execute(
            "SELECT count(*) AS n FROM farm.business_users WHERE linked_admin_user_id=%s",
            (pcs["display_admin"],),
        ).fetchone()["n"] == 0


def test_display_account_personal_routes_are_404(ins, tmp_path):  # noqa: F811
    pc = _computers(ins, tmp_path)["display"]
    grant(ins, [ins.pond_a], ["PROFILE"])
    me = data(pc.get(f"{INS}/me"))
    assert me == {
        "insurer": {"insurer_id": ins.insurer["insurer_id"], "name": ins.insurer["name"]},
        "display_name": DISPLAY_NAME,
        "alert_push": False,
    }
    for response in (
        pc.get(f"{INS}/me/alert-channels"),
        pc.patch(f"{INS}/me", json={"alert_push": True}),
        pc.post(f"{INS}/me/alert-channels/wechat-oa/bind-token"),
        pc.delete(f"{INS}/me/alert-channels/wechat-oa"),
        pc.post(f"{INS}/me/alert-subscriptions", json=command(template_results={"tpl": "accept"})),
    ):
        assert error(response, 404) == "RESOURCE_NOT_FOUND", response.request.url


def test_display_account_media_grant_is_bound_to_its_session(ins, tmp_path):  # noqa: F811
    pcs = _computers(ins, tmp_path)
    asset, raw = _photo(ins, ins.pond_a)
    grant(ins, [ins.pond_a], ["PROFILE", "PHOTOS"])
    lease = data(pcs["display"].post(f"{INS}/units/{ins.pond_a}/media/{asset}/access"))
    claims = _claims(lease)
    assert claims["admin_user_id"] == pcs["display_admin"] and claims["session"] is None
    got = pcs["display"].get(lease["url"], headers=lease["headers"])
    assert got.status_code == 200 and got.content == raw
    # 同一家保险公司的人（小程序会话、电脑会话）拿这份凭据 → 404
    for other in (ins.client, pcs["person"]):
        assert error(other.get(lease["url"], headers=lease["headers"]), 404) == "RESOURCE_NOT_FOUND"
    # 反过来，保险人员的凭据大屏幕账号也用不了
    own = data(ins.client.post(f"{INS}/units/{ins.pond_a}/media/{asset}/access"))
    assert error(pcs["display"].get(own["url"], headers=own["headers"]), 404) == "RESOURCE_NOT_FOUND"


def test_cookie_writes_need_csrf(ins, tmp_path):  # noqa: F811
    pcs = _computers(ins, tmp_path)
    asset, _raw = _photo(ins, ins.pond_a)
    grant(ins, [ins.pond_a], ["PROFILE", "PHOTOS"])
    path = f"{INS}/units/{ins.pond_a}/media/{asset}/access"
    for name in ("person", "display"):
        assert error(pcs[name].post(path, headers={"X-CSRF-Token": ""}), 403) == "CSRF_INVALID", name
        assert pcs[name].post(path).status_code == 200, name
    assert error(pcs["person"].patch(f"{INS}/me", json={"alert_push": False},
                                     headers={"X-CSRF-Token": ""}), 403) == "CSRF_INVALID"
    # 读请求不核；小程序会话照旧
    assert pcs["person"].get(f"{INS}/units/{ins.pond_a}/photos", headers={"X-CSRF-Token": ""}).status_code == 200
    assert ins.client.post(path).status_code == 200


def test_suspended_display_account_reads_nothing(ins, tmp_path):  # noqa: F811
    pcs = _computers(ins, tmp_path)
    grant(ins, [ins.pond_a], ALL)
    assert _unit_ids(data(pcs["display"].get(f"{INS}/home"))) == [ins.pond_a]
    account = pcs["account"]
    as_platform(
        ins,
        "SELECT admin_rpc.insurer_display_update(%s,%s::jsonb,%s,%s::jsonb)",
        (account["display_account_id"], json.dumps({"status": "SUSPENDED"}), account["version"], _cmd()),
    )
    assert error(pcs["display"].get(f"{INS}/home"), 401) == "AUTH_REQUIRED"
    # 入口即使放过（会话判断失效），库里也认不出它：什么都读不到
    stale = pcs["stale"]
    for path in ("/home", "/me", f"/units/{ins.pond_a}"):
        assert error(stale.get(INS + path), 404) == "RESOURCE_NOT_FOUND", path
    assert data(stale.get(f"{INS}/units")) == {"groups": []}
