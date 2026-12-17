"""新预警路由必须出现在 Nginx 两层白名单的新增路由文件里；以后新增预警路由忘了写会在这里失败。"""

import re
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI

from huahai_iot_farm import alert_retired
from huahai_iot_farm.api import PREFIX, install_farm_routes

CONF = Path(__file__).resolve().parents[2] / "deploy/nginx/farm-alerts-v2-routes.conf"
# 2026-11-20 服务号绑定新增的路由单独一个文件（上一批 14 行已上线，不混在一起）
OA_CONF = Path(__file__).resolve().parents[2] / "deploy/nginx/farm-oa-binding-routes.conf"
CONFS = (CONF, OA_CONF)
UUID_RE = "[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
# 原本就在线上白名单里、本次没有改动的预警相关路由（小程序订阅授权、设备/基地的物联网读取）
EXISTING = {
    ("GET", "/organizations/{organization_id}/alert-notifications/config"),
    ("POST", "/organizations/{organization_id}/alert-notifications/subscriptions"),
    ("GET", "/organizations/{organization_id}/units/{unit_id}/alerts"),
    ("GET", "/organizations/{organization_id}/stations/{station_id}/alerts"),
}


def nginx_line(method, path):
    """与 deploy/farm/nginx-farm-route-map.conf.example 同格式：精确 method:uri，路径参数按 UUID 匹配。"""
    pattern = re.sub(r"\{\w+\}", lambda _: UUID_RE, PREFIX + path)
    return f'    "~^{method}:{pattern}$" 1;'


def api_routes():
    app = FastAPI()
    install_farm_routes(app, service=SimpleNamespace())
    return {
        (method.upper(), path.removeprefix(PREFIX))
        for path, item in app.openapi()["paths"].items()
        for method in item
    }


def retired():
    return {("GET", "/organizations/{organization_id}" + p) for p in alert_retired.RETIRED_READS} | {
        (m, "/organizations/{organization_id}" + p) for m, p in alert_retired.RETIRED_WRITES
    }


def new_alert_routes():
    """所有含 alert 的路由，去掉已停用的旧接口和线上原有的几条：剩下的就是新预警路由。
    保险查看的 /insurer/… 路由不在这里，它们写在农事路由表示例里
    （见 test_insurer_routes_are_in_the_farm_route_map_example）。"""
    return sorted(
        route
        for route in api_routes() - retired() - EXISTING
        if "alert" in route[1] and not route[1].startswith("/insurer/")
    )


def test_every_new_alert_route_is_in_the_nginx_conf():
    text = "".join(conf.read_text() for conf in CONFS)
    routes = new_alert_routes()
    # 防止筛选写错变成空集合：这些是 Task 2/4/5 的路由，必须都在
    expected = {
        ("GET", "alert-defaults"),
        ("PUT", "alert-defaults"),
        ("GET", "alert-settings"),
        ("GET", "units/{unit_id}/alert-items"),
        ("PUT", "units/{unit_id}/alert-items"),
        ("GET", "units/{unit_id}/alert-recipients"),
        ("PUT", "units/{unit_id}/alert-recipients"),
        ("GET", "alerts"),
        ("GET", "alerts/{alert_id}"),
        ("POST", "alerts/{alert_id}/claim"),
        ("POST", "alerts/{alert_id}/handle"),
        ("POST", "alerts/{alert_id}/notes"),
        ("POST", "alert-test"),
        ("GET", "me/alert-channels"),
    }
    found = {(m, p.removeprefix("/organizations/{organization_id}/")) for m, p in routes}
    assert expected <= found, expected - found
    missing = [f"{m} {p}" for m, p in routes if nginx_line(m, p) not in text]
    assert not missing, "这些新预警路由没有写进 deploy/nginx/farm-alerts-v2-routes.conf：" + "；".join(
        missing
    )


def test_conf_has_only_known_routes_and_no_retired_ones():
    routes = api_routes()
    lines = [
        line
        for conf in CONFS
        for line in conf.read_text().splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    allowed = {nginx_line(m, p) for m, p in routes}
    for line in lines:
        assert line in allowed, "文件里有 api.py 不存在的路由：" + line
    assert not ({nginx_line(m, p) for m, p in retired()} & set(lines)), "已停用的旧接口不应出现在新增路由里"
    assert len(lines) == len(set(lines))


def test_oa_binding_public_routes_are_listed():
    """服务号绑定的两个公开地址（不含 alert，上面的筛选选不到）也必须在白名单文件里。"""
    text = OA_CONF.read_text()
    routes = api_routes()
    for method, path in (
        ("GET", "/oa/bind"),
        ("GET", "/oa/callback"),
        ("DELETE", "/organizations/{organization_id}/alert-recipients/{user_id}/wechat-oa"),  # 后台替人解绑
    ):
        assert (method, path) in routes and nginx_line(method, path) in text


def test_device_routes_are_in_the_farm_route_map_example():
    """M11：设备中心 / 小程序报修用的路由要在仓库的农事路由表示例（第一个 map）里，与生产一致。"""
    example = Path(__file__).resolve().parents[2] / "deploy/farm/nginx-farm-route-map.conf.example"
    first_map = example.read_text().split('map "$request_method:$uri" $huahai_farm_route_allowed {', 1)[1]
    first_map = first_map.split("\n}", 1)[0]
    routes = api_routes()
    for method, path in (
        ("GET", "/organizations/{organization_id}/device-board"),
        ("GET", "/organizations/{organization_id}/device-board/{gateway_id}"),
        ("GET", "/organizations/{organization_id}/device-work-orders"),
        ("POST", "/organizations/{organization_id}/device-work-orders"),
        ("POST", "/organizations/{organization_id}/device-work-orders/{order_id}/updates"),
        ("POST", "/organizations/{organization_id}/device-replacements"),
        ("GET", "/organizations/{organization_id}/device-replacements/{replacement_id}"),
        ("POST", "/organizations/{organization_id}/device-replacements/{replacement_id}/continue"),
        ("POST", "/organizations/{organization_id}/device-replacements/{replacement_id}/cancel"),
    ):
        assert (method, path) in routes, (method, path)
        assert nginx_line(method, path) in first_map, (method, path)


def test_base_routes_are_in_the_farm_route_map_example():
    """基地列表、基地详情两条路由要在农事路由表示例的第一个 map 里。"""
    example = Path(__file__).resolve().parents[2] / "deploy/farm/nginx-farm-route-map.conf.example"
    first_map = example.read_text().split('map "$request_method:$uri" $huahai_farm_route_allowed {', 1)[1]
    first_map = first_map.split("\n}", 1)[0]
    routes = api_routes()
    for method, path in (
        ("GET", "/organizations/{organization_id}/bases"),
        ("GET", "/organizations/{organization_id}/bases/{station_id}"),
    ):
        assert (method, path) in routes, (method, path)
        assert nginx_line(method, path) in first_map, (method, path)


def test_insurer_routes_are_in_the_farm_route_map_example():
    """保险查看的每一条 /insurer/ 路由都要在农事路由表示例的第一个 map 里；
    第 4 期本人的提醒通道 / 订阅 / 服务号绑定（含 alert 或 DELETE）写在两份预警增量文件里，在那里也算。

    上线时 edge 与 relay 两层照抄。"""
    example = Path(__file__).resolve().parents[2] / "deploy/farm/nginx-farm-route-map.conf.example"
    first_map = example.read_text().split('map "$request_method:$uri" $huahai_farm_route_allowed {', 1)[1]
    first_map = first_map.split("\n}", 1)[0]
    incremental = "".join(conf.read_text() for conf in CONFS)
    insurer = sorted(route for route in api_routes() if route[1].startswith("/insurer/"))
    assert len(insurer) >= 23
    missing = [
        f"{m} {p}" for m, p in insurer if nginx_line(m, p) not in first_map and nginx_line(m, p) not in incremental
    ]
    assert not missing, "这些保险查看路由没有写进农事路由表示例或预警增量文件：" + "；".join(missing)
    # 预警增量文件里的保险路由只能是第 4 期本人的那四条（其余都该在主表）
    in_incremental = {f"{m} {p}" for m, p in insurer if nginx_line(m, p) in incremental}
    assert in_incremental == {
        "GET /insurer/me/alert-channels",
        "POST /insurer/me/alert-subscriptions",
        "POST /insurer/me/alert-channels/wechat-oa/bind-token",
        "DELETE /insurer/me/alert-channels/wechat-oa",
    }, in_incremental
