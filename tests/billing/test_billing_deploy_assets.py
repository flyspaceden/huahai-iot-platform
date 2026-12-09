"""AI 收费第一期 Task 11：收费服务的单元样例、环境文件样例、数据库登录账号登记。"""

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
UNIT = ROOT / "deploy/billing/huahai-billing.service.example"
ENV = ROOT / "deploy/billing/billing.env.example"


def _load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_unit_binds_loopback_and_is_hardened():
    text = UNIT.read_text(encoding="utf-8")
    assert "--host 127.0.0.1 --port 8096" in text
    for line in ("User=huahai-billing", "NoNewPrivileges=true", "ProtectSystem=strict", "MemoryMax=256M"):
        assert line in text.splitlines()
    assert "0.0.0.0" not in text


def test_env_examples_hold_only_paths():
    lines = [ln.strip() for ln in ENV.read_text(encoding="utf-8").splitlines()]
    values = [ln.split("=", 1)[1] for ln in lines if ln and not ln.startswith("#")]
    assert values
    assert all(v.startswith("/") for v in values)


def test_billing_identity_is_provisionable():
    module = _load("provision_sensor_database_login_t11", "scripts/provision_sensor_database_login.py")
    assert module.IDENTITIES["billing"] == ("huahai_billing_login", "huahai_billing_service")


UUID_RE = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
SEG_RE = r"[A-Za-z0-9_.:-]{1,128}"


def _map_block(relative, variable):
    """取出某个 map 块（到第一个单独的 } 为止）。"""
    text = (ROOT / relative).read_text(encoding="utf-8")
    start = text.index(f"map \"$request_method:$uri\" {variable} {{")
    return text[start:text.index("\n}", start)]


def test_phase2_routes_in_both_route_maps():
    """第二期：平台 18 条进管理后台 map，公司 6 条进农事第一张 map（不进 $huahai_farm_admin_route_allowed）。"""
    admin = _map_block("deploy/nginx-admin-route-map.conf.example", "$huahai_admin_route_allowed")
    a = "/api/iot/admin/v1/billing"
    for method, path in (
        ("GET", "/settings"), ("PUT", f"/settings/{SEG_RE}"),
        ("GET", "/categories"), ("PUT", f"/categories/{SEG_RE}"),
        ("GET", "/promotions"), ("PUT", f"/promotions/{SEG_RE}"),
        ("GET", "/tenants"), ("GET", f"/tenants/{UUID_RE}"),
        ("GET", f"/tenants/{UUID_RE}/objects"), ("PUT", f"/tenants/{UUID_RE}/objects/{SEG_RE}"),
        ("POST", f"/tenants/{UUID_RE}/quote"), ("POST", f"/tenants/{UUID_RE}/orders"),
        ("GET", "/orders"), ("POST", f"/orders/{UUID_RE}/confirm"),
        ("POST", f"/orders/{UUID_RE}/cancel"), ("POST", f"/orders/{UUID_RE}/refund"),
        ("POST", "/grants"), ("GET", "/watchlist"),
    ):
        assert f'"~^{method}:{a}{path}$" 1;' in admin, (method, path)

    farm = _map_block("deploy/farm/nginx-farm-route-map.conf.example", "$huahai_farm_route_allowed")
    f = f"/api/iot/farm/v1/organizations/{UUID_RE}/ai-membership"
    for method, path in (
        ("GET", ""), ("GET", "/objects"), ("POST", "/quote"),
        ("GET", "/orders"), ("POST", "/orders"), ("POST", f"/orders/{UUID_RE}/cancel"),
    ):
        assert f'"~^{method}:{f}{path}$" 1;' in farm, (method, path)
