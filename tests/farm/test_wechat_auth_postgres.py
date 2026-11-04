"""真实微信adapter→路由→PG身份链；仅显式一次性audit库，官方HTTP边界用合成替身。"""

from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from test_photo_capture_dates import scene as isolated_scene  # noqa: F401
from test_stock_summary_rehearsal_postgres import rehearsal_dsns

from huahai_iot_farm.api import PREFIX
from huahai_iot_farm.wechat_auth import WechatCodeExchange


@pytest.fixture
def wechat_scene(request):
    # 必须先验证双DSN/loopback/audit前缀；无env直接skip，绝不触发scene的日常库fallback。
    owner_dsn, _ = rehearsal_dsns()
    ids, _, _, clients, base, _, _ = request.getfixturevalue("isolated_scene")

    def owner():
        return psycopg.connect(owner_dsn)

    # pytest可能展示fixture参数repr；连接串仅留闭包，不作为参数/namespace/默认值返回。
    return ids, owner, clients[0].app, base


def test_real_adapter_reuses_openid_identity_but_expired_code_cannot_issue_another_pg_session(wechat_scene):
    ids, owner, app, base = wechat_scene
    appid = "wx3532523752fe7543"
    secret = "synthetic-pg-wechat-secret-never-used-on-network"
    openid = "synthetic-audit-openid-" + uuid4().hex
    codes = ["synthetic-audit-code-" + uuid4().hex for _ in range(2)]
    used, calls = set(), []

    def exchange(url, *, timeout):
        address = urlsplit(url)
        assert (address.scheme, address.netloc, address.path) == (
            "https",
            "api.weixin.qq.com",
            "/sns/jscode2session",
        )
        query = parse_qs(address.query)
        assert query["appid"] == [appid] and query["secret"] == [secret] and timeout == 8
        assert query["grant_type"] == ["authorization_code"]
        code = query["js_code"][0]
        assert code in codes
        calls.append(code)
        if code in used:
            return {"errcode": 40163, "errmsg": "synthetic code already used"}
        used.add(code)
        return {"openid": openid, "session_key": "synthetic-provider-session-key"}

    app.state.farm_service.wechat_code_exchange = WechatCodeExchange(
        appid=appid, app_secret=secret, transport=exchange
    )
    with owner() as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM farm.wechat_identities WHERE appid=%s AND openid=%s", (appid, openid)
            ).fetchone()[0]
            == 0
        )

    def counts(user):
        # 固定本例随机openid/user；不读全库计数，不打印token或连接串。
        with owner() as connection:
            return (
                connection.execute(
                    "SELECT count(*) FROM farm.wechat_identities WHERE appid=%s AND openid=%s AND user_id=%s",
                    (appid, openid, user),
                ).fetchone()[0],
                connection.execute(
                    "SELECT count(*) FROM farm.business_users WHERE user_id=%s", (user,)
                ).fetchone()[0],
                connection.execute(
                    "SELECT count(*) FROM farm.app_sessions WHERE user_id=%s", (user,)
                ).fetchone()[0],
                connection.execute(
                    "SELECT count(*) FROM farm.company_memberships WHERE user_id=%s", (user,)
                ).fetchone()[0],
                connection.execute(
                    "SELECT bool_and(scope_kind='IDENTITY' AND organization_id IS NULL) "
                    "FROM farm.app_sessions WHERE user_id=%s",
                    (user,),
                ).fetchone()[0],
            )

    users = []
    clients = [TestClient(app), TestClient(app)]
    for index, (client, code) in enumerate(zip(clients, codes, strict=True), 1):
        response = client.post(PREFIX + "/auth/wechat", json={"code": code})
        assert response.status_code == 200
        data = response.json()["data"]
        assert data["scope_kind"] == "IDENTITY" and data["organization_id"] is None
        assert data["token_type"] == "Bearer" and data["access_token"]
        assert "session_key" not in data and "openid" not in data
        user = data["user"]["user_id"]
        assert user not in {ids["peer"], ids["user"]}, "真实微信身份不能自动绑定本地演练账号"
        users.append(user)
        client.headers["Authorization"] = "Bearer " + data["access_token"]
        companies = client.get(PREFIX + "/me/companies")
        assert companies.status_code == 200 and companies.json()["data"]["items"] == []
        assert client.get(base + "/bootstrap").status_code == 403
        assert counts(user) == (1, 1, index, 0, True)
    assert users[0] == users[1], "两个新code对应同appid/openid应复用同一业务身份"
    before = counts(users[0])
    expired = clients[0].post(PREFIX + "/auth/wechat", json={"code": codes[0]})
    assert expired.status_code == 401 and expired.json()["error"]["reason_code"] == "AUTH_REQUIRED"
    assert counts(users[0]) == before, "失效code不得新增微信身份、业务用户或内部会话"
    assert calls == [codes[0], codes[1], codes[0]], "每次真实交换一次，不缓存或自动重试"
