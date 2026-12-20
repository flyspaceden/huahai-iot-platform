"""保险查看接口的封闭性（第 2 期 Task 14）：没有“此刻生效的授权”时，每一个 /insurer/ 路由都拿不到东西。

路由从应用的路由表（OpenAPI）自动列出，以后新加的 /insurer/ 路由自动进来；新路由需要的查询参数在 QUERY 里补。
情况：没授权的塘 / 只开了 PROFILE（除档案外）/ 授权已到期 / 授权已收回 / 保险公司被停用 /
      养殖公司被停用 / 养殖公司的人 / 保险人员被停用。
- 保险人员（保险公司仍在用）：每个带 {unit_id} 的路由 → 404；/insurer/home、/insurer/alerts → 200 且内容为空；
- 不再是保险人员（养殖公司的人、保险公司被停用）：除 /insurer/units（空列表）外全部 404；
- 保险人员被停用 → 所有路由 401；任何响应里都没有 403。
文件下载用的是授权还在时换到的真凭据（之后各情况都不该再能用）；预警编号是随机的（拿不到授权就到不了查编号这一步）。
第 4 期的本人提醒设置（/insurer/me…）不看授权：保险人员在用时总能调到，其余规则同上。
第 5 期保险公司的大屏幕账号：每个读接口和这家保险公司的人结果一致，本人设置一律 404，带 as_insurer 一律 404。
AI 分析报告第 1 期（/insurer/ai-reports…）：保险人员没有生效授权时列表 200 且为空、凭据和下载 404；
平台预览同其他路由（非平台超管带 as_insurer 一律 404）；大屏幕账号一律 404（096 只认保险人员本人和平台预览）。
前提：本地专用测试库（已执行 070–077、094–096）。"""

import psycopg
from fastapi.testclient import TestClient
from insurer_scene import ALL, as_platform, grant, ins, revoke, scene  # noqa: F401
from people_scene import OWNER_DSN, PREFIX, _session, data
from test_insurer_media_postgres import _photo
from test_insurers_070_postgres import _cmd

ALERT_ID = "00000000-0000-4000-8000-000000000001"
# AI 分析报告编号是随机的（拿不到授权就到不了查编号这一步）
REPORT_ID = "00000000-0000-4000-8000-000000000003"
# 相机视角编号是随机的（大屏看相机照片 Task 5；拿不到授权就到不了查编号这一步）
VIEW_ID = "00000000-0000-4000-8000-000000000004"
QUERY = {
    "/insurer/units/{unit_id}/readings/series": "?channel_key=g~c&range=24h",
    "/insurer/units/{unit_id}/alerts": "?state=open",
    "/insurer/alerts": "?state=open",
}
EMPTY_FOR_INSURER = {"/insurer/home", "/insurer/alerts", "/insurer/ai-reports"}
# AI 分析报告：096 只认保险人员本人和平台预览，大屏幕账号一律 404，不与保险人员比对
AI_REPORTS = "/insurer/ai-reports"
# 第 4 期的本人提醒设置（/insurer/me…）：请求体合法，才轮得到身份核对（否则先 422）
BODY = {
    ("PATCH", "/insurer/me"): {"alert_push": True},
    ("POST", "/insurer/me/alert-subscriptions"): {
        "client_command_id": "00000000-0000-4000-8000-000000000002", "template_results": {"t": "accept"}},
}
# 本人的设置不看授权：保险人员（在用）总能调到。本机没配置服务号 / 小程序模板，
# 换绑定地址 409 OA_UNAVAILABLE、记订阅 503 ALERT_NOTIFICATION_NOT_CONFIGURED 都说明已过了身份核对
PERSONAL_OK = {200, 409, 503}
# 只开档案时能读的（塘的档案、这口塘所在基地的塘轮廓）
PROFILE_ONLY_OPEN = {"/insurer/units/{unit_id}", "/insurer/stations/{station_id}/geometries"}


def insurer_routes(app):
    """路由表里所有 /insurer/ 路由：[(方法, 去掉前缀的路径模板)]。"""
    found = []
    for path, operations in app.openapi()["paths"].items():
        if "/insurer/" not in path:
            continue
        for method in operations:
            found.append((method.upper(), path.removeprefix(PREFIX)))
    return sorted(found)


def _call(client, method, template, ins, lease):  # noqa: F811
    url = PREFIX + template.format(
        unit_id=ins.pond_a, station_id=ins.station, alert_id=ALERT_ID, asset_id=lease["asset"],
        report_id=REPORT_ID, view_id=VIEW_ID,
    )
    url += QUERY.get(template, "")
    headers = {"X-Farm-Media-Grant": lease["grant"]} if template.endswith("/download") else {}
    return client.request(method, url, headers=headers, json=BODY.get((method, template)))


def _owner(sql, params):
    with psycopg.connect(OWNER_DSN.read_text().strip()) as c:
        c.execute(sql, params)


def _is_empty(template, body):
    if template == "/insurer/home":
        return body["groups"] == [] and body["stats"] == {"units": 0, "alerting": 0, "offline": 0}
    if template == AI_REPORTS:
        return body["items"] == []
    return body["items"] == [] and body["more"] is False


def _check(name, client, ins, lease, routes, *, member=True, profile_open=False):  # noqa: F811
    """逐个路由请求，返回不符合预期的 (情况, 方法, 路径, 状态码) 列表。"""
    wrong = []
    for method, template in routes:
        got = _call(client, method, template, ins, lease)
        if got.status_code == 403:
            wrong.append((name, method, template, 403))
            continue
        if template == "/insurer/units":
            ok = got.status_code == 200 and (profile_open or data(got)["groups"] == [])
        elif not member:
            ok = got.status_code == 404
        elif template == "/insurer/me":
            ok = got.status_code == 200
        elif template.startswith("/insurer/me/"):
            ok = got.status_code in PERSONAL_OK
        elif template in EMPTY_FOR_INSURER:
            ok = got.status_code == 200 and (profile_open or _is_empty(template, data(got)))
            if profile_open and template in {"/insurer/alerts", AI_REPORTS}:
                ok = ok and data(got)["items"] == []
        elif profile_open and template in PROFILE_ONLY_OPEN:
            ok = got.status_code == 200
        else:
            ok = got.status_code == 404
        if not ok:
            wrong.append((name, method, template, got.status_code))
    return wrong


def test_every_insurer_route_is_closed_without_a_live_grant(ins):  # noqa: F811
    routes = insurer_routes(ins.app)
    templates = {t for _m, t in routes}
    assert len(routes) >= 17 and "/insurer/media/{asset_id}/download" in templates
    assert all("{unit_id}" in t for t in templates if t.startswith("/insurer/units/"))

    # 授权还在时换一张真凭据，之后每种情况都拿它去下载
    asset, _ = _photo(ins, ins.pond_a, "green")
    live = grant(ins, [ins.pond_a], ALL)
    issued = data(ins.client.post(f"{PREFIX}/insurer/units/{ins.pond_a}/media/{asset}/access"))
    assert ins.client.get(issued["url"], headers=issued["headers"]).status_code == 200
    lease = {"asset": asset, "grant": issued["headers"]["X-Farm-Media-Grant"]}
    revoke(ins, live)
    wrong = []

    # 没授权的塘：只授权了同一基地的另一口塘
    other = grant(ins, [ins.pond_b], ALL)
    for method, template in routes:
        if "{unit_id}" in template or template.endswith("/download"):
            got = _call(ins.client, method, template, ins, lease)
            if got.status_code != 404:
                wrong.append(("没授权的塘", method, template, got.status_code))
    revoke(ins, other)
    wrong += _check("没有任何授权", ins.client, ins, lease, routes)

    only = grant(ins, [ins.pond_a], ["PROFILE"])
    wrong += _check("只开了档案", ins.client, ins, lease, routes, profile_open=True)
    revoke(ins, only)

    expired = grant(ins, [ins.pond_a], ALL)
    _owner("UPDATE farm.insurer_grants SET valid_from=now()-interval '10 days', "
           "valid_until=now()-interval '1 second' WHERE grant_id=%s", (expired,))
    wrong += _check("授权已到期", ins.client, ins, lease, routes)

    revoked = grant(ins, [ins.pond_a], ALL)
    revoke(ins, revoked)
    wrong += _check("授权已收回", ins.client, ins, lease, routes)

    held = grant(ins, [ins.pond_a], ALL)
    _owner("UPDATE iot.organizations SET status='SUSPENDED' WHERE organization_id=%s", (ins.org,))
    wrong += _check("养殖公司被停用", ins.client, ins, lease, routes)
    _owner("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (ins.org,))

    _owner("UPDATE farm.insurers SET status='SUSPENDED' WHERE insurer_id=%s", (ins.insurer["insurer_id"],))
    wrong += _check("保险公司被停用", ins.client, ins, lease, routes, member=False)
    _owner("UPDATE farm.insurers SET status='ACTIVE' WHERE insurer_id=%s", (ins.insurer["insurer_id"],))

    token = _session(ins.s.ids.people["超管"], None)
    farmer = TestClient(ins.app, headers={"Authorization": "Bearer " + token})
    wrong += _check("养殖公司的人（身份级会话）", farmer, ins, lease, routes, member=False)
    wrong += _check("养殖公司的人（公司会话）", ins.farm, ins, lease, routes, member=False)

    # 保险人员被停用：会话随之作废，所有路由 401（授权 held 仍然生效）
    suspend = "SELECT admin_rpc.insurer_member_update(%s,'{\"status\":\"SUSPENDED\"}'::jsonb,%s::jsonb)"
    as_platform(ins, suspend, (ins.member["insurer_member_id"], _cmd()))
    for method, template in routes:
        got = _call(ins.client, method, template, ins, lease)
        if got.status_code != 401:
            wrong.append(("保险人员被停用", method, template, got.status_code))
    revoke(ins, held)

    assert wrong == []


def test_as_insurer_is_404_for_everyone_but_platform(ins, tmp_path):  # noqa: F811
    """第 3 期平台预览：每个 /insurer/ 路由带 as_insurer，由不是平台超管的人调用 → 404。
    授权（全部种类）此刻生效，这些人不带参数时能读，所以 404 只能来自参数本身。
    文件下载用平台超管预览时换到的凭据（凭据里记着 as_insurer），由别人拿去下载。"""
    from test_insurer_preview_postgres import _computers

    pcs = _computers(ins, tmp_path)
    routes = insurer_routes(ins.app)
    asset, _ = _photo(ins, ins.pond_a, "green")
    live = grant(ins, [ins.pond_a], ALL)
    me = f"as_insurer={ins.insurer['insurer_id']}"
    issued = data(pcs["platform"].post(f"{PREFIX}/insurer/units/{ins.pond_a}/media/{asset}/access?{me}"))
    assert pcs["platform"].get(issued["url"], headers=issued["headers"]).status_code == 200
    lease = {"asset": asset, "grant": issued["headers"]["X-Farm-Media-Grant"]}
    # 不带参数时保险人员能读（对照）
    assert ins.client.get(f"{PREFIX}/insurer/units/{ins.pond_a}").status_code == 200
    assert data(ins.client.get(f"{PREFIX}/insurer/units"))["groups"]

    token = _session(ins.s.ids.people["超管"], None)
    callers = {
        "保险人员本人（小程序）": ins.client,
        "保险人员本人（电脑）": pcs["insurer"],
        "养殖公司超管（电脑，非平台）": pcs["farm"],
        "养殖公司的人（公司会话）": ins.farm,
        "养殖公司的人（身份级会话）": TestClient(ins.app, headers={"Authorization": "Bearer " + token}),
    }
    wrong = []
    for name, client in callers.items():
        for method, template in routes:
            url = PREFIX + template.format(
                unit_id=ins.pond_a, station_id=ins.station, alert_id=ALERT_ID, asset_id=asset,
                report_id=REPORT_ID, view_id=VIEW_ID,
            )
            query = QUERY.get(template, "")
            url += (query + "&" if query else "?") + me
            headers = {"X-Farm-Media-Grant": lease["grant"]} if template.endswith("/download") else {}
            got = client.request(method, url, headers=headers, json=BODY.get((method, template)))
            if got.status_code != 404:
                wrong.append((name, method, template, got.status_code))
    revoke(ins, live)
    assert wrong == []


def test_display_account_reads_like_the_insurers_people(ins, tmp_path):  # noqa: F811
    """大屏幕账号（电脑会话，带 insurer_display 标记）调每个 /insurer/ 路由：
    读接口的状态码和内容与这家保险公司的人（小程序）一致；/insurer/me 能读（名字是账号名称、不收提醒）；
    本人设置（PATCH /insurer/me、/insurer/me/…）404；每个路由带 as_insurer 404。
    文件凭据各换各的（凭据记着是谁换的），下载各用自己的。"""
    from test_insurer_display_postgres import DISPLAY_NAME
    from test_insurer_display_postgres import _computers as _display_computers

    pcs = _display_computers(ins, tmp_path)
    screen = pcs["display"]
    routes = insurer_routes(ins.app)
    asset, _ = _photo(ins, ins.pond_a, "green")
    live = grant(ins, [ins.pond_a], ALL)

    def lease_of(client):
        issued = data(client.post(f"{PREFIX}/insurer/units/{ins.pond_a}/media/{asset}/access"))
        return {"asset": asset, "grant": issued["headers"]["X-Farm-Media-Grant"]}

    leases = {"person": lease_of(ins.client), "screen": lease_of(screen)}
    wrong = []
    for method, template in routes:
        mine = _call(screen, method, template, ins, leases["screen"])
        if template == "/insurer/me" and method == "GET":
            body = data(mine)
            ok = body == {"insurer": {"insurer_id": ins.insurer["insurer_id"], "name": ins.insurer["name"]},
                          "display_name": DISPLAY_NAME, "alert_push": False}
        elif template == "/insurer/me" or template.startswith(("/insurer/me/", AI_REPORTS)):
            ok = mine.status_code == 404
        else:
            theirs = _call(ins.client, method, template, ins, leases["person"])
            ok = mine.status_code == theirs.status_code
            if ok and mine.status_code == 200 and template.endswith("/download"):
                ok = mine.content == theirs.content
            elif ok and mine.status_code == 200 and not template.endswith("/access"):
                ok = data(mine) == data(theirs)
        if not ok:
            wrong.append(("大屏幕账号", method, template, mine.status_code))

    # 下载不读查询参数（as_insurer 记在凭据里，换凭据那一步带 as_insurer 已是 404），所以不列下载
    me = f"as_insurer={ins.insurer['insurer_id']}"
    for method, template in routes:
        if template.endswith("/download"):
            continue
        url = PREFIX + template.format(
            unit_id=ins.pond_a, station_id=ins.station, alert_id=ALERT_ID, asset_id=asset, report_id=REPORT_ID,
            view_id=VIEW_ID,
        )
        query = QUERY.get(template, "")
        url += (query + "&" if query else "?") + me
        got = screen.request(method, url, json=BODY.get((method, template)))
        if got.status_code != 404:
            wrong.append(("大屏幕账号带 as_insurer", method, template, got.status_code))
    revoke(ins, live)
    assert wrong == []
