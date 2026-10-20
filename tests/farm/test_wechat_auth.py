"""微信登录边界；只用合成凭据与官方HTTP边界替身，不连接数据库或微信。"""

import ast
import io
import json
import os
import stat
from email.message import Message
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from huahai_iot_farm import wechat_auth as wxauth
from huahai_iot_farm.api import PREFIX, install_farm_routes
from huahai_iot_farm.repository import FarmError
from huahai_iot_farm.service import FarmService

APPID = "wx3532523752fe7543"
SECRET = "synthetic-wechat-secret-never-used-on-network"
SESSION_KEY = "synthetic-session-key-not-for-our-client"
CODE = "synthetic-login-code"


def success(**changes):
    return {"openid": "synthetic-openid", "session_key": SESSION_KEY, **changes}


def provider(transport):
    return wxauth.WechatCodeExchange(appid=APPID, app_secret=SECRET, transport=transport)


def denied(call, code, status):
    with pytest.raises(FarmError) as caught:
        call()
    assert (caught.value.code, caught.value.status) == (code, status)
    assert SECRET not in str(caught.value) and SESSION_KEY not in str(caught.value)
    assert CODE not in str(caught.value)
    return caught.value


def test_success_uses_fixed_official_endpoint_and_never_returns_session_key_or_payload_appid():
    calls = []

    def exchange(url, *, timeout):
        calls.append((url, timeout))
        return success(unionid="synthetic-unionid", appid="untrusted-response-appid")

    adapter = provider(exchange)
    for _ in range(2):
        identity = adapter(CODE)
        assert identity == {"appid": APPID, "openid": "synthetic-openid", "unionid": "synthetic-unionid"}
        assert SESSION_KEY not in json.dumps(identity)
    assert len(calls) == 2, "登录code不缓存，也不自行重试"
    address = urlsplit(calls[0][0])
    assert (address.scheme, address.netloc, address.path) == (
        "https",
        "api.weixin.qq.com",
        "/sns/jscode2session",
    )
    assert parse_qs(address.query) == {
        "appid": [APPID],
        "secret": [SECRET],
        "js_code": [CODE],
        "grant_type": ["authorization_code"],
    }
    assert all(timeout == 8 for _, timeout in calls)
    assert SESSION_KEY not in repr(vars(adapter))


@pytest.mark.parametrize(
    "appid,secret",
    [
        ("bad-app", SECRET),
        ("wx3532523752fe754G", SECRET),
        (APPID, ""),
        (APPID, "bad secret"),
        (APPID, "非ASCII"),
        (APPID, "x" * 257),
    ],
)
def test_invalid_configuration_is_safe(appid, secret):
    with pytest.raises(ValueError) as caught:
        wxauth.WechatCodeExchange(appid=appid, app_secret=secret)
    assert secret not in str(caught.value) if secret else True


@pytest.mark.parametrize("code", [None, True, "", "a b", "a\n", "a\x00", "x" * 513])
def test_invalid_code_never_reaches_transport(code):
    def forbidden(*_args, **_kwargs):
        pytest.fail("非法code不得外呼")

    with pytest.raises(FarmError) as caught:
        provider(forbidden)(code)
    assert (caught.value.code, caught.value.status) == ("AUTH_REQUIRED", 401)


@pytest.mark.parametrize(
    "error,code,status",
    [
        (40029, "AUTH_REQUIRED", 401),
        (40163, "AUTH_REQUIRED", 401),
        (45011, "WECHAT_RATE_LIMITED", 429),
        (-1, "WECHAT_AUTH_UNAVAILABLE", 503),
    ],
)
def test_wechat_errors_are_explicit_and_sanitized(error, code, status):
    denied(
        lambda: provider(lambda *_args, **_kwargs: {"errcode": error, "errmsg": SECRET + CODE})(CODE),
        code,
        status,
    )


@pytest.mark.parametrize(
    "raw",
    [
        None,
        [],
        {"errcode": False, **success()},
        {"errcode": "0", **success()},
        {"openid": "synthetic-openid"},
        success(openid=""),
        success(openid="x" * 201),
        success(openid="bad id"),
        success(session_key=""),
        success(session_key="x" * 513),
        success(session_key="bad\nkey"),
        success(unionid=""),
        success(unionid="x" * 201),
        success(unionid="bad\x00id"),
    ],
)
def test_incomplete_or_malformed_success_never_becomes_an_identity(raw):
    denied(lambda: provider(lambda *_args, **_kwargs: raw)(CODE), "WECHAT_AUTH_UNAVAILABLE", 503)


def test_strict_zero_success_and_optional_unionid():
    assert provider(lambda *_args, **_kwargs: success(errcode=0))(CODE) == {
        "appid": APPID,
        "openid": "synthetic-openid",
    }


def test_error_code_wins_over_success_shaped_identity_fields():
    denied(
        lambda: provider(lambda *_args, **_kwargs: success(errcode=40029, errmsg=SECRET))(CODE),
        "AUTH_REQUIRED",
        401,
    )


@pytest.mark.parametrize(
    "error",
    [
        TimeoutError(SECRET + CODE),
        OSError(SECRET),
        HTTPError("https://api.weixin.qq.com/?secret=" + SECRET, 401, CODE, None, None),
    ],
)
def test_transport_errors_do_not_escape_or_retry(error):
    calls = []

    def exchange(*_args, **_kwargs):
        calls.append(True)
        raise error

    error = denied(lambda: provider(exchange)(CODE), "WECHAT_AUTH_UNAVAILABLE", 503)
    assert error.__suppress_context__, "传输异常的secret/code/URL不得沿异常链泄漏"
    assert len(calls) == 1


@pytest.mark.parametrize(
    "raw,valid", [(json.dumps(success()).encode(), True), (b"{invalid-json", False), (b" " * 65537, False)]
)
def test_default_http_boundary_disables_proxy_redirect_and_bounds_read(monkeypatch, raw, valid):
    calls = []

    class Response(io.BytesIO):
        status = 200
        headers = Message()

        def read(self, size=-1):
            assert 0 < size <= 65537, "HTTP读取必须有64KiB边界"
            return super().read(size)

    class Opener:
        def open(self, address, *, timeout):
            calls.append((address, timeout))
            return Response(raw)

    def opener(*handlers):
        assert any(getattr(handler, "proxies", None) == {} for handler in handlers)
        redirects = [handler for handler in handlers if isinstance(handler, wxauth._NoRedirect)]
        assert len(redirects) == 1
        assert redirects[0].redirect_request(None, None, 302, None, None, "https://elsewhere.invalid") is None
        return Opener()

    monkeypatch.setattr(wxauth, "build_opener", opener)
    adapter = wxauth.WechatCodeExchange(appid=APPID, app_secret=SECRET)
    if valid:
        assert adapter(CODE) == {"appid": APPID, "openid": "synthetic-openid"}
    else:
        denied(lambda: adapter(CODE), "WECHAT_AUTH_UNAVAILABLE", 503)
    assert len(calls) == 1 and calls[0][1] == 8


def loader(tmp_path):
    source = Path(__file__).parents[2] / "scripts/farm/run_local.py"
    node = next(
        item
        for item in ast.parse(source.read_text()).body
        if isinstance(item, ast.FunctionDef) and item.name == "wechat_options"
    )
    namespace = {"PRIVATE": tmp_path, "os": os, "stat": stat}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(source), "exec"), namespace)
    return namespace["wechat_options"]


def config(tmp_path, value):
    target = tmp_path / "wechat-login.json"
    target.write_text(json.dumps(value))
    target.chmod(0o600)
    return target


def test_absent_wechat_settings_stay_unconfigured_and_private_project_settings_enable_provider(tmp_path):
    assert loader(tmp_path)() == {}
    config(tmp_path, {"appid": APPID, "app_secret": SECRET})
    options = loader(tmp_path)()
    assert set(options) == {"wechat_code_exchange"}
    assert isinstance(options["wechat_code_exchange"], wxauth.WechatCodeExchange)


@pytest.mark.parametrize(
    "value",
    [
        [],
        {},
        {"appid": APPID},
        {"appid": APPID, "app_secret": SECRET, "unexpected": True},
        {"appid": "wx0000000000000000", "app_secret": SECRET},
        {"appid": APPID, "app_secret": ""},
    ],
)
def test_partial_foreign_or_unknown_settings_fail_closed(tmp_path, value):
    config(tmp_path, value)
    with pytest.raises(RuntimeError) as caught:
        loader(tmp_path)()
    assert SECRET not in str(caught.value)


@pytest.mark.parametrize("kind", ["permissions", "symlink", "oversize", "owner", "bad_json"])
def test_settings_refuse_unsafe_private_files(tmp_path, monkeypatch, kind):
    target = config(tmp_path, {"appid": APPID, "app_secret": SECRET})
    if kind == "permissions":
        target.chmod(0o644)
    elif kind == "symlink":
        target.rename(tmp_path / "synthetic-secret")
        target.symlink_to(tmp_path / "synthetic-secret")
    elif kind == "oversize":
        target.write_text(" " * 4097)
    elif kind == "owner":
        monkeypatch.setattr(os, "geteuid", lambda: target.stat().st_uid + 1)
    else:
        target.write_text("{invalid-json")
    with pytest.raises(RuntimeError) as caught:
        loader(tmp_path)()
    assert SECRET not in str(caught.value)


def test_runner_wires_wechat_to_both_real_app_constructors_without_running_main():
    tree = ast.parse((Path(__file__).parents[2] / "scripts/farm/run_local.py").read_text())
    main = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "main")
    worker_branches = [
        node
        for node in ast.walk(main)
        if isinstance(node, ast.If)
        and any(
            isinstance(test, ast.Attribute)
            and isinstance(test.value, ast.Name)
            and test.value.id == "args"
            and test.attr == "pond_map_worker_once"
            for test in ast.walk(node.test)
        )
    ]
    assert len(worker_branches) == 1
    worker = ast.Module(body=worker_branches[0].body, type_ignores=[])
    worker_calls = [
        node for node in ast.walk(worker) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    ]
    worker_services = [node for node in worker_calls if node.func.id == "FarmService"]
    assert len(worker_services) == 1
    unpacked = [key.value for key in worker_services[0].keywords if key.arg is None]
    assert len(unpacked) == 1
    # 单步与常驻共用worker分支，配置可来自预先核验值或同一个配置加载器。
    assert {
        node.func.id
        for node in ast.walk(unpacked[0])
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    } == {"pond_map_options"}
    assert not {"wechat_options", "weather_options", "prepare"} & {node.func.id for node in worker_calls}
    for name in ["FarmService", "create_farm_app"]:
        calls = [
            node
            for node in ast.walk(main)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == name
            and node not in worker_services
        ]
        assert len(calls) == 1
        assert any(
            key.arg is None
            and isinstance(key.value, ast.Call)
            and isinstance(key.value.func, ast.Name)
            and key.value.func.id == "wechat_options"
            for key in calls[0].keywords
        )


class IdentityRepositorySpy:
    """只观察真实路由是否调用既有仓储接口；不模拟PG身份绑定或公司授权。"""

    def __init__(self):
        self.calls = []
        self.user = str(uuid4())

    def wechat_user(self, identity):
        self.calls.append(("wechat_user", identity))
        return self.user

    def session(self, user):
        self.calls.append(("session", user))
        return {
            "user": {"user_id": user},
            "access_token": "synthetic-internal-token",
            "scope_kind": "IDENTITY",
        }


@pytest.mark.parametrize("mode", ["success", "missing", "invalid", "forged"])
def test_real_wechat_route_validates_code_and_issues_only_internal_identity_session(tmp_path, mode):
    calls, repository = [], IdentityRepositorySpy()

    def exchange(*args, **kwargs):
        calls.append(True)
        return success() if mode != "invalid" else {"errcode": 40163, "errmsg": SECRET}

    service = FarmService(
        repository,
        private_storage_root=tmp_path,
        wechat_code_exchange=None if mode == "missing" else provider(exchange),
    )
    client = TestClient(install_farm_routes(FastAPI(), service=service))
    response = client.post(
        PREFIX + "/auth/wechat",
        json={"code": CODE, **({"openid": "forged-openid"} if mode == "forged" else {})},
    )
    assert SECRET not in response.text and SESSION_KEY not in response.text
    if mode == "success":
        assert response.status_code == 200
        assert repository.calls == [
            ("wechat_user", {"appid": APPID, "openid": "synthetic-openid"}),
            ("session", repository.user),
        ]
        assert response.json()["data"]["scope_kind"] == "IDENTITY"
        assert response.json()["data"]["access_token"] == "synthetic-internal-token"
        assert client.post(PREFIX + "/auth/local-session", json={"profile": "farmer"}).status_code == 401
    else:
        assert response.status_code == {"missing": 503, "invalid": 401, "forged": 422}[mode]
        assert repository.calls == []
    assert len(calls) == (1 if mode in {"success", "invalid"} else 0)


@pytest.mark.parametrize("valid", [True, False])
def test_local_test_mode_never_substitutes_a_local_profile_for_wechat_exchange(tmp_path, valid):
    calls, repository = [], IdentityRepositorySpy()

    def exchange(url, *, timeout):
        calls.append((url, timeout))
        return success() if valid else {"errcode": 40163, "errmsg": "synthetic expired code"}

    service = FarmService(
        repository,
        private_storage_root=tmp_path,
        local_test_mode=True,
        local_profiles={"farmer": str(uuid4())},
        wechat_code_exchange=provider(exchange),
    )
    client = TestClient(install_farm_routes(FastAPI(), service=service))
    response = client.post(PREFIX + "/auth/wechat", json={"code": CODE})
    assert len(calls) == 1 and parse_qs(urlsplit(calls[0][0]).query)["js_code"] == [CODE]
    if valid:
        assert response.status_code == 200
        assert repository.calls == [
            ("wechat_user", {"appid": APPID, "openid": "synthetic-openid"}),
            ("session", repository.user),
        ]
    else:
        assert response.status_code == 401
        assert response.json()["error"]["reason_code"] == "AUTH_REQUIRED"
        assert repository.calls == [], "真实code失败时不得转用local profile签发会话"


def test_reused_code_is_exchanged_again_and_expiry_does_not_reuse_identity_or_session(tmp_path):
    repository, calls = IdentityRepositorySpy(), []
    results = iter([success(), {"errcode": 40163, "errmsg": "synthetic reused code"}])

    def exchange(url, *, timeout):
        calls.append((url, timeout))
        return next(results)

    service = FarmService(repository, private_storage_root=tmp_path, wechat_code_exchange=provider(exchange))
    client = TestClient(install_farm_routes(FastAPI(), service=service))
    first = client.post(PREFIX + "/auth/wechat", json={"code": CODE})
    assert first.status_code == 200
    original_calls = list(repository.calls)
    assert original_calls == [
        ("wechat_user", {"appid": APPID, "openid": "synthetic-openid"}),
        ("session", repository.user),
    ]
    second = client.post(PREFIX + "/auth/wechat", json={"code": CODE})
    assert second.status_code == 401 and second.json()["error"]["reason_code"] == "AUTH_REQUIRED"
    assert len(calls) == 2, "每次请求都需官方交换，不缓存、重试或重用上次登录结果"
    assert repository.calls == original_calls, "失效code不能再进入建号或签发内部会话"
