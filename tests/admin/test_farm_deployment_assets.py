"""部署候选的静态契约；不安装Nginx/systemd、不连接数据库或供应商。"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from huahai_iot_admin import AdminSettings, PostgresAdminRepository, create_admin_app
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


def map_entries(variable="huahai_farm_route_allowed"):
    text = (ASSETS / "nginx-farm-route-map.conf.example").read_text()
    block = text.split(f'map "$request_method:$uri" ${variable} {{', 1)[1].split("\n}", 1)[0]
    return [line.strip() for line in block.splitlines() if line.strip().startswith('"~^')]


def allowed(method, path):
    return any(re.fullmatch(line.split('"')[1][2:-1], method + ":" + path) for line in map_entries())


def test_farm_map_covers_only_current_formal_method_paths(schema):
    expected = set()
    for path, operations in schema["paths"].items():
        if path.endswith("/auth/local-session") or path == "/api/iot/farm/v1/media/private/{token}":
            # 已退役入口由Nginx直接拒绝，不代理到应用。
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
                elif path.endswith("/knowledge/species/{key}"):
                    # 品种标识（tilapia、cherry_tomato 等）
                    segment = "[a-z_]{1,32}"
                elif name == "key" and value["type"] == "string":
                    # 锦鲤指标标识（koi_indicators 目录里的 key：小写字母、数字和下划线，如 nh3）
                    segment = "[a-z0-9_]{1,32}"
                elif name == "filename" and value["type"] == "string":
                    # 病原图片：文件名白名单（pathogen_guide.media_path 同一规则）
                    segment = "[a-z0-9-]{1,64}[.]webp"
                elif name == "day" and value.get("format") == "date":
                    # 按塘×天确认（pond-board …/days/{day}/confirm）：北京时间日期 YYYY-MM-DD
                    segment = "[0-9]{4}-[0-9]{2}-[0-9]{2}"
                elif name == "code" and value["type"] == "string":
                    # 小程序确认登录电脑后台的短码（迁移 017，8 位字母数字）
                    segment = "[A-Za-z0-9]{8}"
                else:
                    assert name == "token" and value["type"] == "string"
                    segment = "[0-9a-f]{2,4096}[.][0-9a-f]{64}"
                pattern = pattern.replace("{" + name + "}", segment)
            # 已停用的旧预警接口没声明参数类型
            pattern = re.sub(r"\{[a-z_]+_id\}", lambda _: UUID_PATTERN, pattern)
            pattern = pattern.replace("{version}", "[1-9][0-9]{0,9}")
            expected.add(f'"~^{method.upper()}:{pattern}$" 1;')
    assert len(expected) == 411  # 2026-12-31 多了盒子联网方式保存、再试一次 2 条
    assert set(map_entries()) == expected
    text = (ASSETS / "nginx-farm-route-map.conf.example").read_text()
    assert 'map "$request_method:$uri" $huahai_farm_route_allowed {' in text
    assert "default 0;" in text
    assert "$request_uri" not in text
    # 只有解绑服务号用 DELETE
    assert all("/wechat-oa$" in entry for entry in map_entries() if entry.startswith('"~^DELETE:'))


def test_farm_admin_proxy_adds_only_integrated_routes_and_preserves_legacy_map():
    repo = PostgresAdminRepository(connect_factory=lambda: None)
    settings = {"sensor_config_enabled": True, "screens_enabled": True}
    base = create_admin_app(repository=repo, settings=AdminSettings(**settings)).openapi()["paths"]
    integrated = create_admin_app(
        repository=repo,
        settings=AdminSettings(**settings, gateway_onboarding_enabled=True),
        farm_service=SimpleNamespace(), function_permission_service=SimpleNamespace(),
    ).openapi()["paths"]
    expected = set()
    for path, operations in integrated.items():
        if not path.startswith("/api/iot/admin/v1/"):
            continue
        for method, operation in operations.items():
            if method in base.get(path, {}):
                continue
            pattern = path
            for parameter in operation.get("parameters", []):
                if parameter["in"] == "path":
                    name, value = parameter["name"], parameter["schema"]
                    if value.get("format") == "uuid":
                        segment = UUID_PATTERN
                    elif name == "version" and value["type"] == "integer":
                        segment = "[1-9][0-9]{0,9}"
                    else:
                        assert name == "slug" and value["type"] == "string"
                        segment = "[A-Za-z0-9_-]+"
                    pattern = pattern.replace("{" + name + "}", segment)
            expected.add(f'"~^{method.upper()}:{pattern}$" 1;')
    assert len(expected) == 34  # 2026-12-19 多了地块气象走势 weather-series；12-20 多了大屏相机照片 3 条
    assert set(map_entries("huahai_farm_admin_route_allowed")) == expected
    assert "default $huahai_admin_route_allowed;" in (ASSETS / "nginx-farm-route-map.conf.example").read_text()
    for hop in ("edge", "relay"):
        vhost = (ASSETS / f"nginx-admin-{hop}-farm-vhost.conf.example").read_text()
        assert "limit_except GET POST PATCH PUT { deny all; }" in vhost
        assert "/delivery$" in vhost and "proxy_max_temp_file_size 0;" in vhost
        long_read = re.search(r'location ~ "(\^/api/iot/admin/v1/screens/[^"\n]+)"', vhost).group(1)
        pond = "/api/iot/admin/v1/screens/base/ponds/" + str(uuid4())
        assert re.fullmatch(long_read, pond + "/snapshot")
        assert re.fullmatch(long_read, pond + "/series")
        assert re.fullmatch(long_read, pond + "/history-channels")
        assert re.fullmatch(long_read, pond + "/weather-series")
        assert not re.fullmatch(long_read, pond + "/changes")
        assert "proxy_read_timeout 40s;" in vhost
        assert "$huahai_farm_admin_route_allowed" in vhost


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


@pytest.mark.parametrize("resource", ["photo-assignment-units", "photo-assignment-options"])
def test_photo_assignment_metadata_has_only_its_exact_get_proxy_route(resource):
    path = f"/api/iot/farm/v1/organizations/{uuid4()}/{resource}"
    assert allowed("GET", path)
    for method in ["POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]:
        assert not allowed(method, path)
    for invalid in [path + "/", path + "/extra", path + "-extra", path.replace("/organizations/", "/companies/")]:
        assert not allowed("GET", invalid)


@pytest.mark.parametrize("resource", ["lab-documents", "quality-reports"])
def test_report_versions_proxy_only_valid_exact_get_paths(resource):
    path = f"/api/iot/farm/v1/organizations/{uuid4()}/{resource}/{uuid4()}/versions/1"
    assert allowed("GET", path)
    for invalid in [path + "/", path + "/extra", path[:-1] + "0", path[:-1] + "01"]:
        assert not allowed("GET", invalid)
    for method in ["POST", "PUT", "PATCH", "DELETE"]:
        assert not allowed(method, path)


def test_download_map_matches_real_nonsecret_url_and_keeps_grant_out_of_uri():
    actor = {"user_id": str(uuid4()), "session_id": str(uuid4())}
    service = SimpleNamespace(context=lambda *_a: actor, run=lambda *_a: None)
    organization, asset = uuid4(), uuid4()
    with TestClient(install_farm_routes(FastAPI(), service=service)) as client:
        response = client.post(
            f"/api/iot/farm/v1/organizations/{organization}/media/{asset}/access-url",
            json={"purpose": "VIEW"},
        )
        assert response.status_code == 200
        value = response.json()["data"]
        url = f"/api/iot/farm/v1/organizations/{organization}/media/{asset}/download"
        assert value["url"] == value["access_url"] == url
        assert set(value["headers"]) == {"X-Farm-Media-Grant"}
        assert value["headers"]["X-Farm-Media-Grant"] not in url and "?" not in url and "#" not in url
        assert allowed("GET", url)
        for method in ["POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]:
            assert not allowed(method, url)
        assert not allowed("GET", url + "/extra")
        assert not allowed("GET", url.replace("/media/", "/media/../"))
        # URI不携带授权；请求头缺失时，即使路径合法也不能下载。
        denied = client.get(url)
        assert denied.status_code == 403
        assert denied.json()["error"]["reason_code"] == "MEDIA_ACCESS_INVALID"


def test_retired_private_prefix_is_rejected_locally_without_suppressing_diagnostics():
    old = "/api/iot/farm/v1/media/private/" + "a" * 128 + "." + "b" * 64
    assert not allowed("GET", old)
    for hop in ["edge", "relay"]:
        text = (ASSETS / f"nginx-farm-{hop}.locations.conf.example").read_text()
        # JSON本身含花括号，按完整return语句核验，不能借字符串截取漏掉代理。
        match = re.search(
            r"location \^~ /api/iot/farm/v1/media/private \{\s*"
            r"default_type application/json;\s*charset utf-8;\s*return 410 '([^']+)';\s*\}", text,
        )
        assert match
        body = json.loads(match[1])
        assert body == {
            "error": {"reason_code": "MEDIA_LINK_RETIRED", "message": "文件访问方式已更新，请重新打开"},
            "trace_id": "$request_id",
        }
        assert "proxy_pass" not in match.group(0)
        assert "error_log /dev/null" not in text and "access_log off" not in text


@pytest.mark.parametrize("hop,upstream", [
    ("edge", "http://172.17.228.115:18081"), ("relay", "http://127.0.0.1:8081"),
])
def test_proxy_includes_keep_authentication_limits_and_existing_server_headers(hop, upstream):
    text = (ASSETS / f"nginx-farm-{hop}.locations.conf.example").read_text()
    assert not re.search(r"^\s*(server|listen|root|ssl_certificate)\b", text, re.M)
    assert "location = /api/iot/farm/v1/auth/local-session { return 404; }" in text
    assert "location /api/iot/farm/v1/" in text
    # 退役前缀直接拒绝；整个v1不能跳过上传与下载的精确正则location。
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
    assert "access_log off;" not in text and "error_log /dev/null;" not in text
    assert "proxy_buffering off;" in text
    assert text.count("proxy_set_header X-Farm-Media-Grant $http_x_farm_media_grant;") == 1
    download = text.split('/download$" {', 1)[1].split("\nlocation /api/iot/farm/v1/", 1)[0]
    assert "limit_except GET { deny all; }" in download and "client_max_body_size 1k;" in download
    assert "proxy_intercept_errors on;" in download and "proxy_hide_header Location;" in download
    assert "error_page 301 302 303 307 308 =502 @huahai_farm_media_redirect_denied;" in download
    denied = re.search(r"location @huahai_farm_media_redirect_denied \{\s*internal;\s*"
                       r"default_type application/json;\s*charset utf-8;\s*return 502 '([^']+)';\s*\}", text)
    assert denied and "proxy_pass" not in denied.group(0)
    assert json.loads(denied[1]) == {
        "error": {"reason_code": "MEDIA_REDIRECT_DENIED", "message": "文件下载地址异常，请重新打开"},
        "trace_id": "$request_id",
    }
    # location级add_header会覆盖旧server的HSTS/CSP等继承，故不新增。
    assert not re.search(r"^\s*add_header\b", text, re.M)
    assert "Access-Control-Allow-Origin" not in text and "0.0.0.0" not in text
    if hop == "relay":
        assert text.count("allow 172.17.228.114;") == text.count("deny all;\n    if") == 3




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
    text = (ASSETS / f"huahai-farm-{task}.service.example").read_text()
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
    if task in {"pond-map", "kb-recognition"}:
        assert "--all-companies" not in parts
        assert not any(flag in parts for flag in ["--company-id", "--actor-id", "--station-id"])
        assert f"farm-{task}.env" in text
    else:
        assert "--all-companies" in parts
        assert not any(flag in parts for flag in ["--company-id", "--actor-id", "--station-id"])
        assert f"farm-{task}.env" in text and "%i" not in text


def test_camera_intake_routes_in_both_layers():
    prefix = r"location ~ \"\^/api/iot/control/v1/devices/\[A-Za-z0-9\]\[A-Za-z0-9_.:-\]\{0,63\}"
    for hop, upstream in [("edge", "http://<中继内网IP>:18081"), ("relay", "http://127.0.0.1:8097")]:
        text = (ASSETS / f"nginx-admin-{hop}-farm-vhost.conf.example").read_text()
        fallback = text.index("location /api/iot/control/ { return 404; }")
        for suffix, method, size in [
            ("/camera-plan$", "GET", "1k"),
            ("/camera-uploads$", "POST", "64k"),
            (f"/camera-uploads/{UUID_PATTERN}/content$", "PUT", "4m"),
            ("/camera-previews$", "POST", "64k"),
            (f"/camera-previews/{UUID_PATTERN}/content$", "PUT", "4m"),
            ("/network-settings$", "POST", "4k"),
        ]:
            found = re.findall(prefix + re.escape(suffix) + r'" \{\n.*?\n    \}', text, re.S)
            assert len(found) == 1 and text.index(found[0]) < fallback
            block = found[0]
            for line in [f"limit_except {method} {{ deny all; }}", f"client_max_body_size {size};",
                         f"proxy_pass {upstream};", "access_log off;",
                         "limit_req zone=huahai_admin_requests burst=40 nodelay;"]:
                assert line in block
            if method == "PUT":
                for line in ["proxy_request_buffering off;", "proxy_read_timeout 120s;",
                             "proxy_send_timeout 120s;"]:
                    assert line in block


def test_box_network_settings_routes_and_key_files():
    """后台保存和再试一次各放行一条，别的方法不放；两份环境示例各写一个钥匙文件的位置。"""
    base = f"/api/iot/farm/v1/organizations/{uuid4()}/collection/gateways/{uuid4()}/network-settings"
    assert allowed("PUT", base) and allowed("POST", base + "/retries")
    assert not any(allowed(method, base) for method in ("GET", "POST", "PATCH", "DELETE"))
    assert not allowed("PUT", base + "/retries") and not allowed("POST", base + "/retries/x")
    intake = (ASSETS / "camera-intake.env.example").read_text().splitlines()
    api = (ASSETS / "farm-api.env.example").read_text().splitlines()
    private = "HUAI_CAMERA_INTAKE_NETWORK_PRIVATE_KEY_FILE"
    public = "HUAI_FARM_NETWORK_SETTINGS_PUBLIC_KEY_FILE"
    assert f"{private}=/etc/huahai-camera-intake/network-settings.key" in intake
    assert f"{public}=/etc/huahai-iot-admin/network-settings.pub" in api
    # 私钥只给收图服务
    assert not any(private in line for line in api)


def test_camera_units_are_hardened():
    intake = (ASSETS / "huahai-camera-intake.service.example").read_text()
    routine = (ASSETS / "huahai-farm-camera-routine.service.example").read_text()
    for text in (intake, routine):
        assert {"NoNewPrivileges=true", "ProtectSystem=strict"} <= set(text.splitlines())
    for line in ["User=huahai-camera-intake", "Group=huahai-camera-intake", "RequiresMountsFor=/data",
                 "ReadWritePaths=/data/huahai-camera/photos",
                 # 照片文件要 0640（后台经组权限读）；0077 会把组权限去掉
                 "UMask=0027"]:
        assert line in intake.splitlines()
    assert ("huahai_iot_farm.camera_intake_app:create_camera_intake_app --factory "
            "--host 127.0.0.1 --port 8097 --no-access-log") in intake
    assert "--task camera-routine " in routine and "--all-companies --execute" in routine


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


def test_document_tasks_keep_external_processing_disabled_until_explicitly_configured():
    api = (ASSETS / "farm-api.env.example").read_text()
    lab = (ASSETS / "farm-lab-documents.env.example").read_text()
    report = (ASSETS / "farm-quality-reports.env.example").read_text()
    for flag in ["HUAI_FARM_LAB_VISION_ENABLED", "HUAI_FARM_LAB_EXTERNAL_PROCESSING_APPROVED"]:
        assert f"{flag}=false" in api and f"{flag}=false" in lab
    for flag in ["HUAI_FARM_REPORT_LLM_ENABLED", "HUAI_FARM_REPORT_EXTERNAL_PROCESSING_APPROVED"]:
        assert f"{flag}=false" in report
