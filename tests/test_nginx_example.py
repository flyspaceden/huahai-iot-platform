from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NGINX = (ROOT / "deploy" / "nginx-api-locations.conf.example").read_text(
    encoding="utf-8"
)


def test_nginx_example_proxies_only_api_and_websocket_to_loopback() -> None:
    assert "Same-host example only" in NGINX
    assert "separate website ECS" in NGINX
    assert "location = /api/iot/v1/dashboard/stream" in NGINX
    assert "location /api/iot/" in NGINX
    assert "location ^~ /api/iot/" not in NGINX
    assert "location = /api/iot/v1/ingest/test" in NGINX
    assert "limit_except GET" in NGINX
    assert "return 404" in NGINX
    assert NGINX.count("proxy_pass http://127.0.0.1:8080") == 5
    assert "proxy_set_header Upgrade $http_upgrade" in NGINX
    assert "location /screen" not in NGINX
    assert "0.0.0.0" not in NGINX
