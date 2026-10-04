"""Exact new method/path routing and private delivery without widening old routes."""

import importlib.util
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location(
    "gateway_patch", ROOT / "scripts/patch_gateway_onboarding_nginx.py"
)
patch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patch)


def test_routes_are_additive_idempotent_and_exact_method_uuid():
    before = (ROOT / "deploy/nginx-admin-route-map.conf.example").read_text()
    after = patch.patch_routes(before)
    assert patch.patch_routes(after) == after
    assert (
        after.replace(
            after[
                after.index("\n    # Optional gateway onboarding;") : after.index(
                    "    # Optional sensor-management"
                )
            ],
            "\n",
        )
        == before
    )
    uid = "74cf36b1-516a-4568-a526-6023bb8d7807"
    patterns = [re.compile(line.split('"')[1][1:]) for line in patch.LINES]
    assert any(
        p.fullmatch("POST:" + patch.PREFIX + "gateway-onboardings/" + uid + "/delivery") for p in patterns
    )
    for invalid in (
        "GET:gateway-onboardings/" + uid + "/delivery",
        "POST:gateway-onboardings/bad/delivery",
        "DELETE:gateway-onboardings/" + uid,
        "POST:gateway-onboardings/" + uid + "/ready",
    ):
        method, path = invalid.split(":")
        assert not any(p.fullmatch(method + ":" + patch.PREFIX + path) for p in patterns)
    with pytest.raises(ValueError):
        patch.patch_routes(after.replace(patch.LINES[0], patch.LINES[0].replace("1;", "0;")))


@pytest.mark.parametrize(
    "edge,filename",
    [(True, "nginx-admin-edge-vhost.conf.example"), (False, "nginx-admin-relay-vhost.conf.example")],
)
def test_delivery_is_nested_under_existing_proxy_and_preserves_headers(edge, filename):
    before = (ROOT / "deploy" / filename).read_text()
    after = patch.patch_delivery(before, edge=edge)
    assert patch.patch_delivery(after, edge=edge) == after
    parent = after.index("location ^~ /api/iot/admin/v1/")
    delivery = after.index('location ~ "^/api/iot/admin/v1/gateway-onboardings/')
    assert delivery > parent
    assert "access_log off;" in after[parent : delivery + 800]
    assert "proxy_cache off;" in after[parent : delivery + 800]
    assert "proxy_buffering off;" in after[parent : delivery + 800]
    assert "proxy_max_temp_file_size 0;" in after[parent : delivery + 800]
    assert after.count("add_header") == before.count("add_header")
    assert after.count("location = /gateway-onboarding") == int(edge)
    with pytest.raises(ValueError):
        patch.patch_delivery(after.replace("proxy_cache off;", "proxy_cache changed;", 1), edge=edge)
    with pytest.raises(ValueError):
        patch.patch_delivery(before.replace("proxy_pass http://", "proxy_pass https://"), edge=edge)
