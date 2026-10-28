"""安全日志候选的静态契约，不代替真实Nginx或目标机验收。"""

import re
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from huahai_iot_farm.api import install_farm_routes

ROOT = Path(__file__).resolve().parents[2]
FARM = ROOT / "deploy/farm"
MASK = "/api/iot/farm/v1/media/private/[凭证已隐藏]"


@pytest.fixture(scope="module")
def issued_url():
    actor = {"user_id": str(uuid4()), "session_id": str(uuid4())}
    service = SimpleNamespace(context=lambda *_a: actor, run=lambda *_a: None)
    with TestClient(install_farm_routes(FastAPI(), service=service)) as client:
        response = client.post(
            f"/api/iot/farm/v1/organizations/{uuid4()}/media/{uuid4()}/access-url",
            json={"purpose": "VIEW"},
        )
    assert response.status_code == 200
    return response.json()["data"]["url"]


def static_map(name, value, default):
    text = (FARM / "nginx-farm-safe-logging-http.conf.example").read_text()
    block = text.split("$" + name + " {", 1)[1].split("\n}", 1)[0]
    for pattern, replacement in re.findall(r'"~\*(.*?)"\s+"(.*?)";', block):
        if re.search(pattern, value, re.I):
            return replacement
    return default


@pytest.mark.parametrize("kind", ["uri", "referer", "encoded-referer", "encoded-query", "malformed"])
def test_static_maps_hide_real_signature_url_in_target_or_referer(issued_url, kind):
    target = issued_url
    if kind == "uri":
        assert static_map("huahai_farm_safe_request_uri", target + "|" + target, target) == MASK
    elif kind == "encoded-query":
        raw = "/ordinary?next=" + quote(target, safe="")
        assert static_map("huahai_farm_safe_request_uri", "/ordinary|" + raw, raw) == MASK
    else:
        referer = "https://iot-admin.huahainongke.com" + target
        if kind == "encoded-referer":
            referer = "https://iot-admin.huahainongke.com/viewer?image=" + quote(target, safe="")
        elif kind == "malformed":
            referer += "/invalid.png"
        assert static_map("huahai_farm_safe_referer", referer, referer) == MASK


def test_safe_format_keeps_normal_facts_without_raw_request_or_referer():
    text = (FARM / "nginx-farm-safe-logging-http.conf.example").read_text()
    format_text = text.split("log_format huahai_farm_safe", 1)[1].split(";", 1)[0]
    for variable in ["time_iso8601", "remote_addr", "request_id", "request_method", "server_protocol",
                     "status", "body_bytes_sent", "upstream_http_x_trace_id",
                     "huahai_farm_safe_request_uri", "huahai_farm_safe_referer"]:
        assert "$" + variable in format_text
    assert "escape=json" in format_text
    assert not re.search(r"\$request(?![a-zA-Z_])", format_text)
    assert "$http_referer" not in format_text and "$request_uri" not in format_text
    assert not re.search(r"^\s*(server|listen|access_log|error_log)\b", text, re.M)
    assert "正式启用阻断" in text and "error_log" in text
    raw = "/api/iot/farm/v1/companies/public-search?q=ordinary%20value&source=A"
    assert static_map("huahai_farm_safe_request_uri", raw.split("?")[0] + "|" + raw, raw) == raw
    referer = "https://iot-admin.huahainongke.com/production?base=A"
    assert static_map("huahai_farm_safe_referer", referer, referer) == referer


@pytest.mark.parametrize("hop", ["edge", "relay"])
def test_complete_candidate_replaces_server_log_and_preserves_original_boundaries(hop):
    original = (ROOT / f"deploy/nginx-admin-{hop}-vhost.conf.example").read_text()
    candidate = (FARM / f"nginx-admin-{hop}-farm-vhost.conf.example").read_text()
    assert "完整替换候选" in candidate and "不与旧vhost并装" in candidate
    assert "不能另追加combined/default日志" in candidate
    assert candidate.count(" huahai_farm_safe;") == 1
    assert not re.search(r"^\s*access_log\s+[^;]*\bcombined\b", candidate, re.M)
    include = f"    include /etc/nginx/snippets/huahai-farm-{hop}.locations.conf;\n\n"
    assert include in candidate
    body = candidate[candidate.index(original.splitlines()[0]):].replace(include, "", 1)
    if hop == "edge":
        body = body.replace(
            "    access_log /var/log/nginx/huahai-iot-admin-edge.access.log huahai_farm_safe;\n\n", "", 1
        )
    else:
        body = body.replace(
            "access_log /var/log/nginx/huahai-iot-admin-relay.access.log huahai_farm_safe;",
            "access_log /var/log/nginx/huahai-iot-admin-relay.access.log;", 1,
        )
    assert body == original
