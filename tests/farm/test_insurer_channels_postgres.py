"""保险人员的提醒开关、服务号绑定、小程序订阅额度（第 4 期 Task 3）。微信接口全部用替身，不连外网。

前提：本地专用测试库（已执行到 next/074）。076 没常驻时本模块开始提交执行、结束执行回退，库回到原状；
已常驻（回归一起跑）时不动它。"""

from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from insurer_scene import ins  # noqa: F401
from people_scene import OWNER_DSN, PREFIX, RUNTIME_DSN, _session, owner, scene  # noqa: F401
from test_alert_delivery_postgres import Fake
from test_oa_binding_postgres import Clock, Wechat, binding, confirm_href, delivery_channel

ROOT = OWNER_DSN.parents[2]
UP = ROOT / "sql/baseline/next/076_insurer_alert_push.sql"
DOWN = ROOT / "sql/baseline/next/rollback/076_insurer_alert_push_down.sql"
MINI_APPID, TPL = "wx0011223344556677", "tpl-insurer-alert"
CHANNELS = PREFIX + "/insurer/me/alert-channels"


@pytest.fixture(scope="module", autouse=True)
def migration_076():
    if not OWNER_DSN.exists():
        pytest.skip("未起本机专用测试库（scripts/dev/live_test_db.sh up）")
    dsn = OWNER_DSN.read_text().strip()
    with psycopg.connect(dsn, autocommit=True) as c:
        resident = c.execute(
            "SELECT to_regprocedure('farm.insurer_alert_enqueue(uuid,text)') IS NOT NULL"
        ).fetchone()[0]
        # 077 已常驻时不能再执行 076 正向脚本（会把 077 改写的 insurer_alert_finish 写回 076 版）
        if not c.execute("SELECT to_regclass('iam.insurer_display_accounts') IS NOT NULL").fetchone()[0]:
            c.execute(UP.read_text())
    try:
        yield
    finally:
        if not resident:
            with psycopg.connect(dsn, autocommit=True) as c:
                c.execute(DOWN.read_text())


class Provider:
    """小程序订阅消息发送器替身：只用到 appid 和 template_id。"""

    appid, template_id = MINI_APPID, TPL


@pytest.fixture
def oa(ins, tmp_path):  # noqa: F811
    """同一个库上另起一个开了服务号绑定、配了小程序模板的农事应用；返回 (人 → 客户端, 微信替身)。"""
    from huahai_iot_farm import create_farm_app

    wechat = Wechat()
    app = create_farm_app(
        lambda: psycopg.connect(RUNTIME_DSN.read_text().strip()),
        private_storage_root=tmp_path,
        local_test_mode=True,
        load_alert_provider_from_environment=False,
        alert_notification_provider=Provider(),
        alert_channels={"MINIAPP": Fake("MINIAPP"), "WECHAT_OA": delivery_channel()},
        oa_binding=binding(wechat, Clock()),
    )

    def client(user=None, org=None):
        c = TestClient(app, base_url="https://testserver")  # 绑定页 Cookie 是 Secure 的
        if user:
            c.headers["Authorization"] = "Bearer " + _session(user, org)
        return c

    return SimpleNamespace(client=client, wechat=wechat, me=client(ins.person))


def channels(client):
    response = client.get(CHANNELS)
    assert response.status_code == 200, response.text
    return response.json()["data"]


def walk(o, issued, code, openid, subscribe=1):
    """bind-token 返回的地址 → 确认页 → 跳微信 → 回调；返回 (令牌, 确认页, 结果页)。"""
    o.wechat.openids[code] = openid
    o.wechat.subscribe[openid] = subscribe
    assert issued.status_code == 200, issued.text
    token = parse_qs(urlsplit(issued.json()["data"]["url"]).query)["token"][0]
    public = o.client()
    ask = public.get(PREFIX + "/oa/bind", params={"token": token}, follow_redirects=False)
    assert ask.status_code == 200 and "确认绑定" in ask.text, ask.text
    jump = public.get(confirm_href(ask), follow_redirects=False)
    assert jump.status_code == 302
    page = public.get(PREFIX + "/oa/callback", params={"code": code, "state": token})
    assert page.status_code == 200
    return token, ask.text, page.text, public


def insurer_bind(o, client, code, openid):
    return walk(o, client.post(CHANNELS + "/wechat-oa/bind-token"), code, openid)


def test_channels_and_push_switch(ins, oa):  # noqa: F811
    got = channels(oa.me)
    assert got["alert_push"] is True and got["oa"]["bound"] is False and got["oa"]["available"] is True
    assert got["miniapp"] == {"available": True, "template_ids": [TPL], "remaining": 0}
    off = oa.me.patch(PREFIX + "/insurer/me", json={"alert_push": False})
    assert off.status_code == 200, off.text
    assert off.json()["data"]["alert_push"] is False
    assert channels(oa.me)["alert_push"] is False
    # 预览请求（带 as_insurer）一律 404
    assert oa.me.get(CHANNELS, params={"as_insurer": str(uuid4())}).status_code == 404
    assert oa.me.patch(PREFIX + "/insurer/me", params={"as_insurer": str(uuid4())},
                       json={"alert_push": True}).status_code == 404
    # 养殖公司的人调这两个 → 404
    farmer = oa.client(ins.s.ids.people["超管"])
    assert farmer.get(CHANNELS).status_code == 404
    assert farmer.patch(PREFIX + "/insurer/me", json={"alert_push": False}).status_code == 404


def test_bind_oa_round_trip(ins, oa):  # noqa: F811
    openid = "ins-oa-" + uuid4().hex[:10]
    token, ask, page, public = insurer_bind(oa, oa.me, "ic-1", openid)
    assert ins.insurer["name"] in ask
    assert "绑定成功" in page
    got = channels(oa.me)["oa"]
    assert got["bound"] is True and got["subscribed"] is True and got["bound_at"]
    with owner() as c:
        assert c.execute("SELECT count(*) AS n FROM farm.alert_channel_bindings WHERE user_id=%s",
                         (ins.person,)).fetchone()["n"] == 0
    # 同一个令牌再用一次 → 失败页（同一浏览器重新确认后回调）
    href = confirm_href(public.get(PREFIX + "/oa/bind", params={"token": token}))
    assert public.get(href, follow_redirects=False).status_code == 302
    again = public.get(PREFIX + "/oa/callback", params={"code": "ic-1", "state": token})
    assert "链接已过期" in again.text
    removed = oa.me.delete(CHANNELS + "/wechat-oa")
    assert removed.status_code == 200 and removed.json()["data"]["oa"]["bound"] is False


def test_oa_openid_cannot_be_taken(ins, oa):  # noqa: F811
    from insurer_scene import _insurer

    openid = "ins-shared-" + uuid4().hex[:10]
    insurer_bind(oa, oa.me, "ic-a", openid)
    other = _insurer(ins.s, ins.admin, ins.admin_session, "别家保险")[2]
    _token, _ask, page, _public = insurer_bind(oa, oa.client(other), "ic-b", openid)
    assert "这个微信已绑定其他账号，请先在那个账号里解除绑定，或联系平台" in page
    assert channels(oa.client(other))["oa"]["bound"] is False
    assert channels(oa.me)["oa"]["bound"] is True


def test_farm_token_still_works(ins, oa):  # noqa: F811
    path = PREFIX + f"/organizations/{ins.org}/me/alert-channels"
    farmer = oa.client(ins.s.ids.people["超管"], ins.s.ids.org)
    _token, ask, page, _public = walk(oa, farmer.post(path + "/wechat-oa/bind-token"), "fc-1",
                                      "farm-oa-" + uuid4().hex[:10])
    assert "绑定成功" in page
    status = farmer.get(path)
    assert status.status_code == 200 and status.json()["data"]["wechat_oa"]["bound"] is True


def test_subscription_records_credit(ins, oa):  # noqa: F811
    body = {"client_command_id": str(uuid4()), "template_results": {TPL: "accept"}}
    first = oa.me.post(PREFIX + "/insurer/me/alert-subscriptions", json=body)
    assert first.status_code == 200, first.text
    assert first.json()["data"]["miniapp"]["remaining"] == 1
    again = oa.me.post(PREFIX + "/insurer/me/alert-subscriptions", json=body)
    assert again.status_code == 200 and again.json()["data"]["miniapp"]["remaining"] == 1
    assert channels(oa.me)["miniapp"]["remaining"] == 1
