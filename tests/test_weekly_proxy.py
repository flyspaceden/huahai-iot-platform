import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "weekly_release", ROOT / "scripts/build_weekly_trend_release.py"
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


@pytest.mark.parametrize("name", ["edge", "relay"])
def test_proxy_adds_only_authorized_get_history_timeout(name):
    original = (ROOT / f"deploy/nginx-admin-{name}-vhost.conf.example").read_text()
    after = module.patch_proxy(original)
    start = after.index('        location ~ "^/api/iot/admin/v1/screens/')
    end = after.index("        }\n\n", start) + len("        }\n\n")
    added = after[start:end]
    assert after[:start] + after[end:] == original
    assert "limit_except GET {" in added and "GET POST PATCH" not in added
    assert "if ($huahai_admin_route_allowed = 0) { return 404; }" in added
    assert "limit_req zone=huahai_admin_requests burst=40 nodelay;" in added
    assert "limit_conn huahai_admin_connections 30;" in added
    assert "proxy_read_timeout 40s;" in added
    with pytest.raises(AssertionError):
        module.patch_proxy(after)
