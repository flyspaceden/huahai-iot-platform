"""服务号绑定（默认关闭）：一次性签名令牌 → 微信网页授权 → 回调写本公司绑定；微信接口全部用替身，不连外网。"""

import html
import re
import uuid
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from test_alert_delivery_postgres import Fake, member_client, run
from test_alert_settings_postgres import new_member, owner  # noqa: F401
from test_alert_settings_postgres import configurer  # noqa: F401
from test_farm_postgres import ORG_PATH, PREFIX, I, clients, command, database  # noqa: F401

from huahai_iot_farm import alert_channels as ch
from huahai_iot_farm.oa_binding import OaBinding, OaExchangeError, OaTokenError

APP = "wx00112233445566aa"
ORIGIN = "https://iot.example.test"


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


class Wechat:
    """替身：网页授权 code → openid；user/info → 关注状态；stable_token → 令牌。"""

    def __init__(self):
        self.openids, self.subscribe, self.calls = {}, {}, []

    def get(self, url, *, timeout):
        self.calls.append(url)
        query = parse_qs(urlsplit(url).query)
        if "/sns/oauth2/access_token" in url:
            assert query["appid"] == [APP] and query["grant_type"] == ["authorization_code"]
            openid = self.openids.get(query["code"][0])
            return {"openid": openid, "access_token": "web-token"} if openid else {"errcode": 40029}
        if "/cgi-bin/user/info" in url:
            assert query["access_token"] == ["oa-token"]
            flag = self.subscribe.get(query["openid"][0])
            return {"errcode": 40013} if flag is None else {"subscribe": flag, "openid": query["openid"][0]}
        raise AssertionError(url)

    def post(self, url, payload):
        assert url.endswith("/stable_token") and payload["appid"] == APP
        return {"access_token": "oa-token", "expires_in": 7200}


def binding(wechat, clock, **kw):
    return OaBinding(
        enabled=True,
        app_id=APP,
        app_secret="synthetic-oa-secret",
        public_origin=ORIGIN,
        get_json=wechat.get,
        post_json=wechat.post,
        clock=clock,
        **kw,
    )


def test_disabled_unless_flag_and_credentials(monkeypatch):
    for name in ("WECHAT_OA_ENABLED", "WECHAT_OA_APP_ID", "WECHAT_OA_APP_SECRET", "WECHAT_OA_PUBLIC_ORIGIN"):
        monkeypatch.delenv(name, raising=False)
    assert OaBinding.from_environment().enabled is False  # 默认关闭
    monkeypatch.setenv("WECHAT_OA_APP_ID", APP)
    monkeypatch.setenv("WECHAT_OA_APP_SECRET", "synthetic")
    assert OaBinding.from_environment().enabled is False  # 有凭据没开关
    monkeypatch.setenv("WECHAT_OA_ENABLED", "true")
    assert OaBinding.from_environment().enabled is False  # M2：开了但没配对外地址
    monkeypatch.setenv("WECHAT_OA_PUBLIC_ORIGIN", "http://plain.example.test")
    assert OaBinding.from_environment().enabled is False  # 必须 https
    monkeypatch.setenv("WECHAT_OA_PUBLIC_ORIGIN", ORIGIN)
    oa = OaBinding.from_environment()
    assert oa.enabled is True and oa.origin() == ORIGIN
    monkeypatch.delenv("WECHAT_OA_APP_SECRET")
    assert OaBinding.from_environment().enabled is False  # 开了但缺 secret
    assert OaBinding(enabled=True, app_id="bad", app_secret="x").enabled is False


def test_token_signed_bound_to_user_and_company_and_expires():
    wechat, clock = Wechat(), Clock()
    oa = binding(wechat, clock)
    user, org = str(uuid.uuid4()), str(uuid.uuid4())
    token, expires = oa.issue(user, org)
    assert len(token) <= 128 and int(expires.timestamp()) == int(clock.now) + 300
    assert token.isascii() and token.isalnum()  # 微信 state 只允许 a-zA-Z0-9
    got_user, got_org, use = oa.verify(token)
    assert (got_user, got_org) == (user, org) and isinstance(use, UUID)
    assert oa.verify(token)[2] == use  # 同一令牌派生同一个一次性编号
    flipped = token[:-1] + ("0" if token[-1] != "0" else "1")
    for bad in (flipped, "0" * 122, token[:-2], token.upper(), "garbage", ""):
        with pytest.raises(OaTokenError):
            oa.verify(bad)
    other = OaBinding(
        enabled=True,
        app_id=APP,
        app_secret="another-secret",
        get_json=wechat.get,
        post_json=wechat.post,
        clock=clock,
    )
    with pytest.raises(OaTokenError):
        other.verify(token)  # 换了密钥（AppSecret）签名不认
    clock.now += 301
    with pytest.raises(OaTokenError):
        oa.verify(token)
    url = urlsplit(oa.authorize_url(ORIGIN + "/cb", token))
    assert url.netloc == "open.weixin.qq.com" and url.fragment == "wechat_redirect"
    query = parse_qs(url.query)
    assert query == {
        "appid": [APP],
        "redirect_uri": [ORIGIN + "/cb"],
        "response_type": ["code"],
        "scope": ["snsapi_base"],
        "state": [token],
    }


def test_exchange_and_subscribe_lookups_fail_soft():
    wechat, clock = Wechat(), Clock()
    oa = binding(wechat, clock)
    wechat.openids["c1"] = "oa-openid-1"
    assert oa.exchange("c1") == "oa-openid-1"
    with pytest.raises(OaExchangeError):
        oa.exchange("unknown")
    with pytest.raises(OaExchangeError):
        oa.exchange("")
    wechat.subscribe["oa-openid-1"] = 1
    assert oa.subscribed("oa-openid-1") is True
    wechat.subscribe["oa-openid-1"] = 0
    assert oa.subscribed("oa-openid-1") is False
    assert oa.subscribed("never-seen") is None  # 查不到 → 空，不报错
    assert all("synthetic-oa-secret" not in c for c in wechat.calls if "/cgi-bin/" in c)


@pytest.fixture
def oa_app(database, tmp_path, monkeypatch):  # noqa: F811
    from huahai_iot_farm import create_farm_app
    from huahai_iot_farm.repository import PostgresFarmRepository

    wechat, clock = Wechat(), Clock()
    oa = binding(wechat, clock)

    def make_client(user):
        app = create_farm_app(
            database,
            private_storage_root=tmp_path,
            local_test_mode=True,
            load_alert_provider_from_environment=False,
            alert_channels={"MINIAPP": Fake("MINIAPP"), "WECHAT_OA": delivery_channel()},
            oa_binding=oa,
        )
        client = TestClient(app, base_url="https://testserver")  # 绑定页 Cookie 是 Secure 的
        if user is None:
            return client
        token = PostgresFarmRepository(database).session(UUID(user))["access_token"]
        client.headers["Authorization"] = "Bearer " + token
        switched = client.post(
            PREFIX + "/auth/company-context", json={"organization_id": I["organization_id"]}
        )
        assert switched.status_code == 200, switched.text
        client.headers["Authorization"] = "Bearer " + switched.json()["data"]["access_token"]
        return client

    return make_client, wechat, clock, oa


def delivery_channel(appid=APP):
    """预警发送用的服务号通道（I3：绑定只在它存在且 AppID 一致时开启）。"""
    return ch.OfficialAccountChannel(
        appid, "s", "tpl", {"title": "thing1", "location": "thing2"}, {"appid": "wx0123456789abcdef"},
        transport=lambda url, payload: {"errcode": 0},
    )


def confirm_href(page):
    found = re.search(r'href="([^"]+)"', page.text)
    assert found, page.text
    return html.unescape(found.group(1))


def bind(public, member, wechat, code, openid, subscribe):
    wechat.openids[code] = openid
    if subscribe is not None:
        wechat.subscribe[openid] = subscribe
    issued = member.post(ORG_PATH + "/me/alert-channels/wechat-oa/bind-token")
    assert issued.status_code == 200, issued.text
    url = urlsplit(issued.json()["data"]["url"])
    assert f"{url.scheme}://{url.netloc}" == ORIGIN and url.path == PREFIX + "/oa/bind"
    token = parse_qs(url.query)["token"][0]
    ask = public.get(PREFIX + "/oa/bind", params={"token": token}, follow_redirects=False)
    assert ask.status_code == 200 and "确认绑定" in ask.text  # 先确认绑到谁，不直接跳授权
    assert "default-src 'none'" in ask.headers["content-security-policy"]
    cookie = ask.headers["set-cookie"]
    # __Host- 前缀：Path=/、Secure、不带 Domain（兄弟子域写不进来）
    assert cookie.startswith("__Host-oa_bind_") and "HttpOnly" in cookie and "Secure" in cookie
    assert "SameSite=lax" in cookie.replace("Lax", "lax") and "Path=/;" in cookie + ";"
    assert "domain=" not in cookie.lower()
    assert "Max-Age=300" in cookie
    jump = public.get(confirm_href(ask), follow_redirects=False)
    assert jump.status_code == 302 and jump.headers["cache-control"] == "no-store"
    target = parse_qs(urlsplit(jump.headers["location"]).query)
    assert target["state"] == [token] and target["redirect_uri"] == [ORIGIN + PREFIX + "/oa/callback"]
    page = public.get(PREFIX + "/oa/callback", params={"code": code, "state": token})
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    assert "default-src 'none'" in page.headers["content-security-policy"]
    return token, page.text


def status(member):
    response = member.get(ORG_PATH + "/me/alert-channels")
    assert response.status_code == 200, response.text
    return response.json()["data"]["wechat_oa"]


def test_bind_flow_single_use_unbind_and_delivery(oa_app, database):  # noqa: F811
    make_client, wechat, _clock, oa = oa_app
    user = new_member(I["unit_a_id"])
    member, public = make_client(user), make_client(None)
    assert status(member) == {"enabled": True, "bound": False, "subscribed": None, "unbound_by_admin_at": None}
    token, text = bind(public, member, wechat, "code-1", "openid-" + user[:8], 1)
    assert "绑定成功" in text
    assert status(member) == {"enabled": True, "bound": True, "subscribed": True, "unbound_by_admin_at": None}
    # 令牌只能用一次（即使微信又带回同一个 state）
    again = public.get(PREFIX + "/oa/callback", params={"code": "code-1", "state": token})
    assert "请重新打开绑定链接" in again.text  # 用过后“已确认” Cookie 被清掉，回调直接不认
    # 就算同一浏览器重新走一遍确认，令牌也已用过
    href = confirm_href(public.get(PREFIX + "/oa/bind", params={"token": token}))
    assert public.get(href, follow_redirects=False).status_code == 302
    assert "链接已过期" in public.get(PREFIX + "/oa/callback", params={"code": "code-1", "state": token}).text
    # 发送：服务号通道在收件人本人的事务里拿到这条 openid
    channel = ch.OfficialAccountChannel(
        APP,
        "s",
        "tpl",
        {"title": "thing1", "location": "thing2"},
        {"appid": "wx0123456789abcdef"},
        transport=lambda url, payload: {"errcode": 0},
    )
    target = run(database, user, lambda tx: channel.reserve(tx, user))
    assert target == {"openid": "openid-" + user[:8]}
    other_app = ch.OfficialAccountChannel(
        "wx99999999999999ff",
        "s",
        "tpl",
        {"title": "thing1", "location": "thing2"},
        {"appid": "wx0123456789abcdef"},
        transport=lambda url, payload: {"errcode": 0},
    )
    assert run(database, user, lambda tx: other_app.available(tx, user)) == [
        False,
        "未绑定服务号",
    ]  # run() 序列化成列表
    # 未关注：仍记下绑定，结果页提示先关注
    _token, text = bind(public, member, wechat, "code-2", "openid-" + user[:8], 0)
    assert "请先关注服务号" in text
    assert status(member) == {"enabled": True, "bound": True, "subscribed": False, "unbound_by_admin_at": None}
    removed = member.delete(ORG_PATH + "/me/alert-channels/wechat-oa")
    assert removed.status_code == 200 and removed.json()["data"]["wechat_oa"]["bound"] is False
    assert member.delete(ORG_PATH + "/me/alert-channels/wechat-oa").status_code == 200  # 幂等
    assert run(database, user, lambda tx: channel.available(tx, user)) == [
        False,
        "未绑定服务号",
    ]  # run() 序列化成列表


def test_wechat_bound_to_someone_else_is_never_reassigned(oa_app):
    """I2：同公司里这个微信已绑给别人 → 不转让、不动对方的绑定，提示先让对方解绑；本人重新绑定照常。"""
    make_client, wechat, _clock, _oa = oa_app
    first, second = new_member(I["unit_a_id"]), new_member(I["unit_a_id"])
    public = make_client(None)
    openid = "shared-" + first[:8]
    bind(make_client(None), make_client(first), wechat, "c-a", openid, None)
    assert status(make_client(first)) == {"enabled": True, "bound": True, "subscribed": None, "unbound_by_admin_at": None}
    token, text = bind(public, make_client(second), wechat, "c-b", openid, None)
    assert "这个微信已绑定其他账号，请先在对方小程序里解绑" in text
    assert status(make_client(second))["bound"] is False
    assert status(make_client(first))["bound"] is True  # 原主人不受影响
    # 本人用同一个微信重新绑定（关注状态变了）：照常覆盖自己的行
    _token, again = bind(make_client(None), make_client(first), wechat, "c-c", openid, 1)
    assert "绑定成功" in again and status(make_client(first))["subscribed"] is True
    # 原主人解绑后，第二个人原链接（未被消耗，5 分钟内）可以完成
    assert make_client(first).delete(ORG_PATH + "/me/alert-channels/wechat-oa").status_code == 200
    wechat.openids["c-d"] = openid
    done = public.get(PREFIX + "/oa/callback", params={"code": "c-d", "state": token})
    assert "绑定成功" in done.text and status(make_client(second))["bound"] is True


def test_confirmation_page_shows_company_and_masked_account(oa_app):
    make_client, _wechat, _clock, _oa = oa_app
    user = new_member(I["unit_a_id"])
    with owner() as c:
        tail = str(uuid.uuid4().int)[-8:]
        c.execute("UPDATE farm.business_users SET display_name='张三丰',phone=%s WHERE user_id=%s",
                  ("+86138" + tail, user))
        company = c.execute("SELECT name FROM iot.organizations WHERE organization_id=%s",
                            (I["organization_id"],)).fetchone()[0]
    member, public = make_client(user), make_client(None)
    url = urlsplit(member.post(ORG_PATH + "/me/alert-channels/wechat-oa/bind-token").json()["data"]["url"])
    page = public.get(PREFIX + "/oa/bind?" + url.query, follow_redirects=False)
    assert page.status_code == 200
    assert "张**" in page.text and "138****" + tail[-4:] in page.text and company in page.text
    assert "张三丰" not in page.text and "138" + tail not in page.text
    assert "confirm=1" in page.text and "open.weixin.qq.com" not in page.text


def test_callback_rechecks_alert_permission(oa_app):
    """M13：签发令牌后被收回预警查看权，回调不再绑定。"""
    make_client, wechat, _clock, _oa = oa_app
    user = new_member(I["unit_a_id"])
    member, public = make_client(user), make_client(None)
    token = parse_qs(urlsplit(member.post(ORG_PATH + "/me/alert-channels/wechat-oa/bind-token")
                              .json()["data"]["url"]).query)["token"][0]
    ask = public.get(PREFIX + "/oa/bind", params={"token": token})
    assert public.get(confirm_href(ask), follow_redirects=False).status_code == 302  # 在这个浏览器里确认过
    with owner() as c:
        c.execute(
            """INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,allowed,
            updated_by) SELECT %s,membership_id,'iot.alerts.read',false,%s FROM farm.company_memberships
            WHERE organization_id=%s AND user_id=%s""",
            (I["organization_id"], user, I["organization_id"], user),
        )
    wechat.openids["c-p"] = "openid-p-" + user[:8]
    assert "没有预警权限" in public.get(PREFIX + "/oa/bind", params={"token": token}).text
    page = public.get(PREFIX + "/oa/callback", params={"code": "c-p", "state": token})
    assert "没有预警权限" in page.text
    with owner() as c:
        assert c.execute("SELECT count(*) FROM farm.alert_channel_bindings WHERE user_id=%s", (user,)).fetchone()[0] == 0


def test_binding_disabled_when_delivery_appid_differs(caplog, tmp_path, database):  # noqa: F811
    """I3：发送用的服务号 AppID 与绑定 AppID 都配了且不同 → 绑定按未开通（OA_DISABLED），一条警告，不带密钥。"""
    import logging

    from huahai_iot_farm.repository import PostgresFarmRepository
    from huahai_iot_farm.service import FarmService

    def service(delivery_appid):
        channels = {"MINIAPP": Fake("MINIAPP")}
        if delivery_appid:
            channels["WECHAT_OA"] = ch.OfficialAccountChannel(
                delivery_appid, "s", "tpl", {"title": "thing1", "location": "thing2"},
                {"appid": "wx0123456789abcdef"}, transport=lambda url, payload: {"errcode": 0},
            )
        return FarmService(PostgresFarmRepository(database), private_storage_root=tmp_path, local_test_mode=True,
                           load_alert_provider_from_environment=False, alert_channels=channels,
                           oa_binding=binding(Wechat(), Clock()))

    with caplog.at_level(logging.WARNING, logger="huahai_iot_farm.oa_binding"):
        mismatched = service("wx99999999999999ff")
    assert mismatched.oa_binding.enabled is False and mismatched.oa_binding.app_id is None
    warnings = [r.getMessage() for r in caplog.records if r.name == "huahai_iot_farm.oa_binding"]
    assert len(warnings) == 1 and "synthetic-oa-secret" not in warnings[0]
    with pytest.raises(Exception) as refused:
        mismatched.oa_binding.issue(str(uuid.uuid4()), I["organization_id"])
    assert getattr(refused.value, "code", None) == "OA_DISABLED"
    assert service(APP).oa_binding.enabled is True  # 同一个服务号
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="huahai_iot_farm.oa_binding"):
        missing = service(None)  # 没有服务号预警发送文件：绑了也发不出去
    assert missing.oa_binding.enabled is False
    assert len([r for r in caplog.records if r.name == "huahai_iot_farm.oa_binding"]) == 1


def test_expired_tampered_failed_and_disabled(oa_app, database, tmp_path):  # noqa: F811
    make_client, wechat, clock, _oa = oa_app
    user = new_member(I["unit_a_id"])
    member, public = make_client(user), make_client(None)
    token = parse_qs(
        urlsplit(
            member.post(ORG_PATH + "/me/alert-channels/wechat-oa/bind-token").json()["data"]["url"]
        ).query
    )["token"][0]
    assert "链接已过期" in public.get(PREFIX + "/oa/bind", params={"token": token[:-3] + "aaa"}).text
    assert "链接已过期" in public.get(PREFIX + "/oa/bind", params={"token": token[:-1] + "Z"}).text  # 非十六进制
    public.get(confirm_href(public.get(PREFIX + "/oa/bind", params={"token": token})), follow_redirects=False)
    assert "绑定没有完成" in public.get(PREFIX + "/oa/callback", params={"code": "nope", "state": token}).text
    clock.now += 600
    assert "链接已过期" in public.get(PREFIX + "/oa/bind", params={"token": token}).text
    assert "链接已过期" in public.get(PREFIX + "/oa/callback", params={"code": "x", "state": token}).text
    assert status(member)["bound"] is False
    # 默认（未开通）：绑定令牌 409 OA_DISABLED；公开页显示“服务号未开通”
    plain, _user = member_client(database, tmp_path, {"MINIAPP": Fake("MINIAPP")})
    refused = plain.post(ORG_PATH + "/me/alert-channels/wechat-oa/bind-token")
    assert refused.status_code == 409 and refused.json()["error"]["reason_code"] == "OA_DISABLED"
    assert "服务号未开通" in plain.get(PREFIX + "/oa/bind", params={"token": token}).text
    assert plain.get(ORG_PATH + "/me/alert-channels").json()["data"]["wechat_oa"]["enabled"] is False


def test_unauthenticated_cannot_get_token_or_status(oa_app):
    make_client, _wechat, _clock, _oa = oa_app
    public = make_client(None)
    assert public.post(ORG_PATH + "/me/alert-channels/wechat-oa/bind-token").status_code == 401
    assert public.get(ORG_PATH + "/me/alert-channels").status_code == 401
    assert public.delete(ORG_PATH + "/me/alert-channels/wechat-oa").status_code == 401


def test_migration_007_rollback_and_reapply():
    import re
    from pathlib import Path

    import psycopg

    root = Path(__file__).resolve().parents[2]
    up = root / "sql/baseline/next/007_farm_oa_binding.sql"
    down = root / "sql/baseline/next/rollback/007_farm_oa_binding_down.sql"
    strip = lambda text: re.sub(r"^(BEGIN|COMMIT);\s*$", "", text, flags=re.M)  # noqa: E731
    columns = (
        "SELECT count(*) FROM pg_attribute WHERE attrelid='farm.alert_channel_bindings'::regclass"
        " AND attname IN ('appid','subscribed','checked_at') AND NOT attisdropped"
    )
    with psycopg.connect((root / ".local/farm-dev/owner-dsn").read_text().strip()) as c:  # 事务内，结束回滚
        assert c.execute(columns).fetchone()[0] == 3
        c.execute(strip(down.read_text()))
        assert c.execute(columns).fetchone()[0] == 0
        c.execute(strip(up.read_text()))
        c.execute(strip(up.read_text()))
        assert c.execute(columns).fetchone()[0] == 3
        with pytest.raises(psycopg.errors.CheckViolation):
            c.execute(
                "INSERT INTO farm.alert_channel_bindings(organization_id,user_id,channel,external_id,appid)"
                " VALUES(%s,%s,'WECHAT_OA','x','not-an-appid')",
                (I["organization_id"], I["farmer_id"] if "farmer_id" in I else new_user(c)),
            )
        c.rollback()


def new_user(c):
    user = uuid.uuid4()
    c.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'007')", (user,))
    return user


def test_recipient_oa_status_follows_current_appid(oa_app, database, clients, tmp_path):  # noqa: F811
    """提醒设置的接收人：oa_bound 只认当前服务号 AppID（换了服务号即未绑定），并带 oa_subscribed；未开通一律未绑定。"""
    from test_alert_delivery_postgres import recipient
    from test_farm_postgres import unit

    from huahai_iot_farm.local_fixture import LOCAL_PROFILES

    make_client, _wechat, _clock, _oa = oa_app
    u = unit(clients)
    current, old_app, legacy, unbound = (recipient(u) for _ in range(4))
    with owner() as c:
        for user, appid, subscribed in (
            (current, APP, True),
            (old_app, "wx99999999999999ff", True),
            (legacy, None, None),  # 未记 AppID 的旧行：与发送侧口径一致，照认
        ):
            c.execute(
                "INSERT INTO farm.alert_channel_bindings(organization_id,user_id,channel,external_id,appid,subscribed)"
                " VALUES(%s,%s,'WECHAT_OA',%s,%s,%s)",
                (I["organization_id"], user, "openid-" + user[:12], appid, subscribed),
            )

    def channels(client):
        response = client.get(ORG_PATH + f"/units/{u}/alert-items")
        assert response.status_code == 200, response.text
        return {r["user_id"]: r["channels"] for r in response.json()["data"]["recipients"]}

    shown = channels(make_client(LOCAL_PROFILES["admin"]))
    assert (shown[current]["oa_bound"], shown[current]["oa_subscribed"]) == (True, True)
    assert (shown[old_app]["oa_bound"], shown[old_app]["oa_subscribed"]) == (False, None)
    assert (shown[legacy]["oa_bound"], shown[legacy]["oa_subscribed"]) == (True, None)
    assert (shown[unbound]["oa_bound"], shown[unbound]["oa_subscribed"]) == (False, None)
    off = channels(clients["admin"])  # 默认测试应用：服务号未开通
    assert not any(c["oa_bound"] for c in off.values()) and all(c["oa_subscribed"] is None for c in off.values())


def test_confirm_step_is_bound_to_the_browser(oa_app):
    """N1：确认参数必须和打开绑定页的那个浏览器里的一次性 Cookie 一致，否则只显示确认页、绝不跳授权；
    直接把微信授权地址转发给别人，回调也不认。"""
    make_client, wechat, _clock, oa = oa_app
    user = new_member(I["unit_a_id"])
    member, mine = make_client(user), make_client(None)
    url = urlsplit(member.post(ORG_PATH + "/me/alert-channels/wechat-oa/bind-token").json()["data"]["url"])
    token = parse_qs(url.query)["token"][0]
    href = confirm_href(mine.get(PREFIX + "/oa/bind", params={"token": token}))
    nonce = parse_qs(urlsplit(href).query)["nonce"][0]
    victim = make_client(None)  # 收到转发链接的另一个人：浏览器里没有这个 Cookie
    for params in ({"token": token, "confirm": "1"}, {"token": token, "confirm": "1", "nonce": nonce}):
        page = victim.get(PREFIX + "/oa/bind", params=params, follow_redirects=False)
        assert page.status_code == 200 and "确认绑定" in page.text and "location" not in page.headers
    tampered = mine.get(PREFIX + "/oa/bind", params={"token": token, "confirm": "1", "nonce": "0" * 32},
                        follow_redirects=False)
    assert tampered.status_code == 200 and "确认绑定" in tampered.text  # 参数与 Cookie 对不上
    stranger = make_client(None)
    from huahai_iot_farm.oa_binding import cookie_name

    stranger.cookies.set(cookie_name(oa, token), "n." + "0" * 32 + "." + "0" * 32, domain="testserver", path="/")
    forged = stranger.get(PREFIX + "/oa/bind", params={"token": token, "confirm": "1", "nonce": "0" * 32},
                          follow_redirects=False)
    assert forged.status_code == 200 and "确认绑定" in forged.text  # 自己造的值不认
    # 别人直接打开微信授权地址回来：回调没有这个浏览器的 Cookie → 不换 code、不绑定、不消耗令牌
    wechat.openids["c-n1"] = "openid-n1-" + user[:8]
    restart = victim.get(PREFIX + "/oa/callback", params={"code": "c-n1", "state": token})
    assert "请重新打开绑定链接" in restart.text
    assert not any("/sns/oauth2/access_token" in c and "c-n1" in c for c in wechat.calls)
    stale = mine.get(href, follow_redirects=False)
    assert stale.status_code == 200  # 旧按钮：确认页每次换新值，旧值作废
    jump = mine.get(confirm_href(stale), follow_redirects=False)  # 刚显示的确认页上的按钮
    assert jump.status_code == 302 and "open.weixin.qq.com" in jump.headers["location"]
    done = mine.get(PREFIX + "/oa/callback", params={"code": "c-n1", "state": token})
    assert "绑定成功" in done.text and "__Host-oa_bind_" in done.headers.get("set-cookie", "")  # 用完清掉


def test_admin_can_unbind_someone_and_it_is_idempotent(oa_app, configurer):
    """后台解除别人在本公司的服务号绑定：需要 iot.alerts.configure；幂等；命令回执留痕；普通成员不行。"""
    from huahai_iot_farm.local_fixture import LOCAL_PROFILES

    make_client, wechat, _clock, _oa = oa_app
    user = new_member(I["unit_a_id"])
    bind(make_client(None), make_client(user), wechat, "c-adm", "openid-adm-" + user[:8], 1)
    assert status(make_client(user))["bound"] is True
    path = ORG_PATH + f"/alert-recipients/{user}/wechat-oa"
    farmer = make_client(new_member(I["unit_a_id"]))
    assert farmer.request("DELETE", path, json=command()).status_code == 403
    admin = make_client(LOCAL_PROFILES["admin"])
    body = command()
    first = admin.request("DELETE", path, json=body)
    assert first.status_code == 200, first.text
    assert first.json()["data"]["removed"] is True and "openid" not in first.text
    assert status(make_client(user))["bound"] is False
    replay = admin.request("DELETE", path, json=body)
    assert replay.status_code == 200 and replay.json()["data"]["replayed"] is True
    again = admin.request("DELETE", path, json=command())
    assert again.status_code == 200 and again.json()["data"]["removed"] is False
    with owner() as c:
        rows = c.execute(
            "SELECT count(*) FROM farm.command_receipts WHERE organization_id=%s AND route_key=%s",
            (I["organization_id"], f"alert-oa-unbind:{user}"),
        ).fetchone()[0]
    assert rows == 2  # 每次解除都有一条不可改的回执（谁、何时）


def test_two_bind_links_in_one_browser_do_not_clobber_each_other(oa_app):
    """F-M4：同一浏览器先后打开两条绑定链接（如两家公司 / 两个人），各自的确认 Cookie 互不覆盖。"""
    make_client, _wechat, _clock, _oa = oa_app
    first, second = new_member(I["unit_a_id"]), new_member(I["unit_a_id"])
    browser = make_client(None)

    def token_of(user):
        url = urlsplit(make_client(user).post(ORG_PATH + "/me/alert-channels/wechat-oa/bind-token").json()["data"]["url"])
        return parse_qs(url.query)["token"][0]

    a, b = token_of(first), token_of(second)
    href_a = confirm_href(browser.get(PREFIX + "/oa/bind", params={"token": a}))
    href_b = confirm_href(browser.get(PREFIX + "/oa/bind", params={"token": b}))
    assert browser.get(href_a, follow_redirects=False).status_code == 302
    assert browser.get(href_b, follow_redirects=False).status_code == 302


def test_user_sees_when_admin_removed_their_binding(oa_app, configurer):  # noqa: F811
    """U1：管理员替人解绑后，本人“我的 / 通知方式”看到解除时间；本人重新绑定或自己解绑后不再提示。"""
    from huahai_iot_farm.local_fixture import LOCAL_PROFILES

    make_client, wechat, _clock, _oa = oa_app
    user = new_member(I["unit_a_id"])
    member, admin = make_client(user), make_client(LOCAL_PROFILES["admin"])
    assert status(member)["unbound_by_admin_at"] is None
    bind(make_client(None), member, wechat, "c-u1", "openid-u1-" + user[:8], 1)
    assert status(member)["unbound_by_admin_at"] is None
    path = ORG_PATH + f"/alert-recipients/{user}/wechat-oa"
    assert admin.request("DELETE", path, json=command()).status_code == 200
    removed = status(member)
    assert removed["bound"] is False and removed["unbound_by_admin_at"]
    from datetime import datetime

    datetime.fromisoformat(removed["unbound_by_admin_at"])  # ISO 8601
    # 管理员再“解一次”（已无绑定）不刷新时间
    assert admin.request("DELETE", path, json=command()).json()["data"]["removed"] is False
    assert status(member)["unbound_by_admin_at"] == removed["unbound_by_admin_at"]
    bind(make_client(None), member, wechat, "c-u2", "openid-u1-" + user[:8], 1)  # 重新绑定 → 提示消失
    assert status(member) == {"enabled": True, "bound": True, "subscribed": True, "unbound_by_admin_at": None}
    assert admin.request("DELETE", path, json=command()).status_code == 200
    assert status(member)["unbound_by_admin_at"]
    assert member.delete(ORG_PATH + "/me/alert-channels/wechat-oa").status_code == 200  # 自己解绑 → 不再提示
    assert status(member)["unbound_by_admin_at"] is None


def test_migration_008_rollback_and_reapply():
    from pathlib import Path

    import psycopg

    root = Path(__file__).resolve().parents[2]
    up = root / "sql/baseline/next/008_farm_oa_unbind_notice.sql"
    down = root / "sql/baseline/next/rollback/008_farm_oa_unbind_notice_down.sql"
    strip = lambda text: re.sub(r"^(BEGIN|COMMIT);\s*$", "", text, flags=re.M)  # noqa: E731
    exists = "SELECT to_regclass('farm.alert_channel_unbinds') IS NOT NULL"
    with psycopg.connect((root / ".local/farm-dev/owner-dsn").read_text().strip()) as c:  # 事务内，结束回滚
        assert c.execute(exists).fetchone()[0] is True
        assert c.execute(
            "SELECT relrowsecurity AND relforcerowsecurity FROM pg_class WHERE oid='farm.alert_channel_unbinds'::regclass"
        ).fetchone()[0] is True
        c.execute(strip(down.read_text()))
        assert c.execute(exists).fetchone()[0] is False
        c.execute(strip(up.read_text()))
        c.execute(strip(up.read_text()))
        assert c.execute(exists).fetchone()[0] is True
        c.rollback()
