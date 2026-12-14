"""锦鲤月度报告列表路由必须出现在农事路由表示例（第一个 map）里；上线时 edge 与 relay 两层照抄。"""

from pathlib import Path

from test_alert_nginx_routes import api_routes, nginx_line

EXAMPLE = Path(__file__).resolve().parents[2] / "deploy/farm/nginx-farm-route-map.conf.example"


def test_koi_monthly_route_is_in_the_farm_route_map_example():
    first_map = EXAMPLE.read_text().split('map "$request_method:$uri" $huahai_farm_route_allowed {', 1)[1]
    first_map = first_map.split("\n}", 1)[0]
    route = ("GET", "/organizations/{organization_id}/koi/monthly-reports")
    assert route in api_routes()
    assert nginx_line(*route) in first_map
