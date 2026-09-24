"""Keep the signed ED1 download response parseable without weakening nosniff."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_only_control_download_route_hides_duplicate_upstream_nosniff():
    config = (ROOT / "deploy/nginx-admin-edge-vhost.conf.example").read_text(encoding="utf-8")
    start = config.index('location ~ "^/api/iot/control/v1/devices/')
    end = config.index("\n    }", start)
    control = config[start:end]
    assert config.count("proxy_hide_header X-Content-Type-Options;") == 1
    assert "proxy_hide_header X-Content-Type-Options;" in control
    assert 'add_header X-Content-Type-Options "nosniff" always;' in config[:start]
    assert "proxy_hide_header Content-Length;" not in control
    assert "proxy_hide_header Cache-Control;" not in control


def test_origin_keeps_nosniff_on_private_download_response():
    source = (ROOT / "src/huahai_iot/config_control_service.py").read_text(encoding="utf-8")
    assert source.count('"X-Content-Type-Options": "nosniff"') == 2
