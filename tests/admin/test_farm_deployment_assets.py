"""部署候选的静态契约；不安装Nginx/systemd、不连接数据库或供应商。"""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from huahai_iot_farm import models as m
from huahai_iot_farm.api import install_farm_routes
from huahai_iot_farm.media import MAX_BYTES
from huahai_iot_farm.runtime_tasks import TASKS

ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / "deploy" / "farm"
UUID_PATTERN = "[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"


@pytest.fixture(scope="module")
def schema():
    return install_farm_routes(FastAPI(), service=SimpleNamespace()).openapi()


def map_entries():
    text = (ASSETS / "nginx-farm-route-map.conf.example").read_text()
    return [line.strip() for line in text.splitlines() if line.strip().startswith('"~^')]


def allowed(method, path):
    return any(re.fullmatch(line.split('"')[1][2:-1], method + ":" + path) for line in map_entries())


def test_farm_map_covers_only_current_formal_method_paths(schema):
    expected = set()
    for path, operations in schema["paths"].items():
        if path.endswith("/auth/local-session"):
            continue
        for method, operation in operations.items():
            pattern = path
            for parameter in operation.get("parameters", []):
                if parameter["in"] != "path":
                    continue
                name, value = parameter["name"], parameter["schema"]
                if value.get("format") == "uuid":
                    segment = UUID_PATTERN
                elif name == "version" and value["type"] == "integer":
                    segment = "[1-9][0-9]{0,9}"
                else:
                    assert name == "token" and value["type"] == "string"
                    segment = "[0-9a-f]{2,4096}[.][0-9a-f]{64}"
                pattern = pattern.replace("{" + name + "}", segment)
            expected.add(f'"~^{method.upper()}:{pattern}$" 1;')
    assert len(expected) == 221
    assert set(map_entries()) == expected
    text = (ASSETS / "nginx-farm-route-map.conf.example").read_text()
    assert 'map "$request_method:$uri" $huahai_farm_route_allowed {' in text
    assert "default 0;" in text
    assert "$request_uri" not in text
    assert not any(entry.startswith('"~^DELETE:') for entry in map_entries())


@pytest.mark.parametrize("method,path", [
    ("POST", "/api/iot/farm/v1/auth/local-session"),
    ("POST", "/api/iot/farm/v1/auth/local-session/"),
    ("GET", "/api/iot/farm/v1/openapi.json"),
    ("OPTIONS", "/api/iot/farm/v1/auth/wechat"),
    ("DELETE", "/api/iot/farm/v1/me"),
    ("GET", "/api/iot/farm/v2/me"),
    ("GET", "/api/iot/farm/v1/organizations/other/overview"),
    ("GET", "/api/iot/farm/v1/organizations/" + str(uuid4()) + "/overview/extra"),
    ("POST", "/api/iot/farm/v1/media/private/not-a-token"),
])
def test_unknown_methods_paths_and_test_login_are_not_proxied(method, path):
    assert not allowed(method, path)


def test_real_access_url_signature_contract_matches_private_download_map():
    # 只替代已有授权目录读取，签名和URL编码执行真实API函数；不代表本测试验收了权限。
    actor = {"user_id": str(uuid4()), "session_id": str(uuid4())}
    service = SimpleNamespace(context=lambda *_a: actor, run=lambda *_a: None)
    app = install_farm_routes(FastAPI(), service=service)
    with TestClient(app) as client:
        response = client.post(
            f"/api/iot/farm/v1/organizations/{uuid4()}/media/{uuid4()}/access-url",
            json={"purpose": "VIEW"},
        )
        assert response.status_code == 200
        url = response.json()["data"]["url"]
        assert allowed("GET", url)
        assert not allowed("POST", url)
        assert not allowed("GET", url + "/extra")
        assert not allowed("GET", url.replace("/private/", "/private/../"))
        # 修改签名字节仍走实际签名校验，在访问任何目录前被拒绝。
        altered = url[:-1] + ("0" if url[-1] != "0" else "1")
        assert client.get(altered).status_code == 401


@pytest.mark.parametrize("hop,upstream", [
    ("edge", "http://172.17.228.115:18081"), ("relay", "http://127.0.0.1:8081"),
])
def test_proxy_includes_keep_authentication_limits_and_existing_server_headers(hop, upstream):
    text = (ASSETS / f"nginx-farm-{hop}.locations.conf.example").read_text()
    assert not re.search(r"^\s*(server|listen|root|ssl_certificate)\b", text, re.M)
    assert "location = /api/iot/farm/v1/auth/local-session { return 404; }" in text
    assert "location /api/iot/farm/v1/" in text
    # 只有私有路径可用^~，不能让整个v1前缀跳过上传正则location。
    assert not re.search(r"location\s+\^~\s+/api/iot/farm/v1/\s*\{", text)
    assert "location ^~ /api/iot/farm/ { return 404; }" in text
    assert text.count("if ($huahai_farm_route_allowed = 0) { return 404; }") == 3
    assert text.count("proxy_pass " + upstream + ";") == 3
    assert text.count("client_max_body_size 20m;") == 1
    assert text.count("client_max_body_size 8m;") == 1
    assert text.count("client_max_body_size 1k;") == 1
    assert "limit_except PUT { deny all; }" in text
    for header, value in [("Authorization", "$http_authorization"), ("Cookie", "$http_cookie"),
                          ("Origin", "$http_origin"), ("X-CSRF-Token", "$http_x_csrf_token"),
                          ("If-Match", "$http_if_match")]:
        assert text.count(f"proxy_set_header {header} {value};") == 3
    for directive in ["proxy_cache off;", "proxy_next_upstream off;", "proxy_request_buffering off;",
                      "limit_req zone=huahai_admin_requests burst=40 nodelay;",
                      "limit_conn huahai_admin_connections 30;", "proxy_connect_timeout 3s;"]:
        assert text.count(directive) == 3
    assert "access_log off;" in text and "proxy_buffering off;" in text
    # location级add_header会覆盖旧server的HSTS/CSP等继承，故不新增。
    assert not re.search(r"^\s*add_header\b", text, re.M)
    assert "Access-Control-Allow-Origin" not in text and "0.0.0.0" not in text
    if hop == "relay":
        assert text.count("allow 172.17.228.114;") == text.count("deny all;\n    if") == 3


@pytest.mark.parametrize("hop", ["edge", "relay"])
def test_private_prefix_hides_location_logs_but_early_parser_privacy_remains_release_blocked(hop):
    text = (ASSETS / f"nginx-farm-{hop}.locations.conf.example").read_text()
    location = "location ^~ /api/iot/farm/v1/media/private {"
    assert location in text
    block = text.split(location, 1)[1].split("location /api/iot/farm/v1/", 1)[0]
    assert "access_log off;" in block and "error_log /dev/null;" in block
    assert text.count("error_log /dev/null;") == 1
    assert text.count("access_log off;") == 1
    assert "正式启用阻断" in block and "location选择前" in block and "目标机" in block
    assert not allowed("GET", "/api/iot/farm/v1/media/privatebad.png")
    assert not allowed("GET", "/api/iot/farm/v1/media/private")


def test_json_limit_accepts_the_bounded_large_correction_dto_and_schema_rejects_excess():
    # 本样本覆盖500条、每条2000字符的有界字段上限，不声称无界extra_values存在总上限。
    body = {
        "client_command_id": str(uuid4()), "occurred_at": "2026-10-27T12:00:00+00:00",
        "event_type": "OBSERVATION", "unit_id": str(uuid4()),
        "calculation_corrections": [{"field_key": "reference", "intake_id": str(uuid4()),
                                    "corrected_value": "0", "reason": "𠀀" * 2000} for _ in range(500)],
    }
    value = m.ProductionEvent.model_validate(body)
    encoded = value.model_dump_json().encode()
    assert 256 * 1024 < len(encoded) < 8 * 1024 * 1024
    with pytest.raises(ValidationError):
        m.ProductionEvent.model_validate({
            **body, "calculation_corrections": body["calculation_corrections"] * 2,
        })


@pytest.mark.parametrize("purpose,limit", [("PHOTO", MAX_BYTES), ("POND_MAP", m.POND_MAP_MAX_BYTES)])
def test_actual_upload_api_keeps_file_bounds_under_larger_proxy_limit(tmp_path, purpose, limit):
    calls = 0
    def run(*_args):
        nonlocal calls
        calls += 1
        return (True if calls == 1 else {"content_type": "image/jpeg", "byte_size": limit + 1,
                                       "upload_purpose": purpose} if calls == 2 else None)
    service = SimpleNamespace(context=lambda *_a: {"user_id": str(uuid4())}, run=run,
                              private_storage_root=tmp_path)
    with TestClient(install_farm_routes(FastAPI(), service=service)) as client:
        response = client.put(
            f"/api/iot/farm/v1/organizations/{uuid4()}/media/{uuid4()}/content",
            content=b"0" * (limit + 1), headers={"Content-Type": "image/jpeg"},
        )
    assert response.status_code == 422
    assert response.json()["error"]["reason_code"] == "VALIDATION_FAILED"
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("task", list(TASKS))
def test_explicit_task_units_are_separate_nonroot_candidates(task):
    marker = "@" if task == "weather" else ""
    text = (ASSETS / f"huahai-farm-{task}{marker}.service.example").read_text()
    command = next(line[10:] for line in text.splitlines() if line.startswith("ExecStart="))
    parts = shlex.split(command)
    assert parts[:3] == ["/opt/huahai-iot-platform/.venv/bin/python", "-m", "huahai_iot_farm.runtime_tasks"]
    assert parts[parts.index("--task") + 1] == task
    assert parts[parts.index("--interval-seconds") + 1] == "${HUAI_FARM_TASK_INTERVAL_SECONDS}"
    assert parts.count("--execute") == 1 and "--once" not in parts
    for fragment in ["User=huahai-iot-admin", "Group=huahai-iot-admin", "Restart=on-failure",
                     "TimeoutStopSec=660s", "KillSignal=SIGTERM", "NoNewPrivileges=true",
                     "ProtectSystem=strict", "PrivateDevices=true", "UMask=0077",
                     "StateDirectory=huahai-iot-admin", "StateDirectoryMode=0700",
                     "EnvironmentFile=/etc/huahai-iot-admin/farm-common.env"]:
        assert fragment in text
    assert "HUAI_ADMIN_TOTP" not in text and "PASSWORD=" not in text
    assert "systemctl " not in text and "--dsn " not in text and "/bin/sh" not in text
    if task == "pond-map":
        assert not any(flag in parts for flag in ["--company-id", "--actor-id", "--station-id"])
    else:
        assert "--company-id" in parts and "--actor-id" in parts
        assert ("--station-id" in parts) == (task == "weather")
    if task == "weather":
        assert "farm-weather-%i.env" in text


def test_environment_examples_contain_only_paths_switches_and_required_empty_parameters():
    common = (ASSETS / "farm-common.env.example").read_text()
    assert "HUAI_FARM_PRIVATE_STORAGE_ROOT=/var/lib/huahai-iot-admin/farm-media" in common
    assert "HUAI_SENSOR_VISION_ENABLED=false" in common
    assert "HUAI_POND_MAP_EXTERNAL_PROCESSING_APPROVED=false" in common
    assert not re.search(r"^(?:.*SECRET|.*PASSWORD|.*TOKEN|.*APPID|.*OPENID)=", common, re.M)
    for task in TASKS:
        text = (ASSETS / f"farm-{task}.env.example").read_text()
        assert "HUAI_FARM_TASK_INTERVAL_SECONDS=\n" in text
        assert not re.search(r"^HUAI_FARM_TASK_INTERVAL_SECONDS=\d", text, re.M)
    weather = (ASSETS / "farm-weather.env.example").read_text()
    assert "副本共用身份" in weather and "改间隔先停旧调度" in weather and "手动刷新" in weather
