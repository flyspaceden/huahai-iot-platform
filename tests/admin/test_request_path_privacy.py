"""请求事实保留，真实签发的私有媒体凭证不进入访问或安全审计字段。"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from uvicorn.logging import AccessFormatter

from huahai_iot_admin import InMemoryAdminRepository, create_admin_app, production
from huahai_iot_admin.request_paths import (
    PRIVATE_MEDIA_PREFIX,
    PRIVATE_MEDIA_REDACTED,
    PrivateRequestPathFilter,
    redact_private_request_path,
)
from huahai_iot_farm.api import install_farm_routes


@pytest.fixture(scope="module")
def private_path():
    # 已停用旧地址仍脱敏；这里只用真实签发的请求头构造历史URL，不用于下载。
    actor = {"user_id": str(uuid4()), "session_id": str(uuid4())}
    service = SimpleNamespace(context=lambda *_a: actor, run=lambda *_a: None)
    with TestClient(install_farm_routes(FastAPI(), service=service)) as client:
        response = client.post(
            f"/api/iot/farm/v1/organizations/{uuid4()}/media/{uuid4()}/access-url",
            json={"purpose": "VIEW"},
        )
    assert response.status_code == 200
    return PRIVATE_MEDIA_PREFIX + "/" + response.json()["data"]["headers"]["X-Farm-Media-Grant"]


@pytest.mark.parametrize("variant", ["valid", "malformed", "no-token", "encoded", "query"])
def test_access_record_redacts_entire_private_target_and_keeps_request_facts(private_path, variant):
    path = {
        "valid": private_path,
        "malformed": private_path + "/invalid.png",
        "no-token": PRIVATE_MEDIA_PREFIX,
        "encoded": private_path.replace("/", "%2F"),
        "query": "/ordinary?next=" + private_path,
    }[variant]
    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1,
        '%s - "%s %s HTTP/%s" %d', ("127.0.0.1:12345", "GET", path, "1.1", 401), None,
    )
    record.trace_id, record.reason_code = "trace-kept", "AUTH_REQUIRED"
    record.message, record.color_message = record.getMessage(), record.getMessage()
    assert PrivateRequestPathFilter().filter(record) is True
    assert record.args == ("127.0.0.1:12345", "GET", PRIVATE_MEDIA_REDACTED, "1.1", 401)
    assert record.trace_id == "trace-kept" and record.reason_code == "AUTH_REQUIRED"
    assert private_path.rsplit("/", 1)[1] not in record.getMessage()
    assert private_path.rsplit("/", 1)[1] not in record.message
    assert private_path.rsplit("/", 1)[1] not in record.color_message
    formatter = AccessFormatter("%(client_addr)s - %(request_line)s %(status_code)s", use_colors=False)
    formatted = formatter.format(record)
    assert "127.0.0.1:12345" in formatted and "401" in formatted and "GET" in formatted
    assert PRIVATE_MEDIA_REDACTED in formatted


def test_normal_access_records_and_nonstrings_are_unchanged():
    path = "/api/iot/admin/v1/stations?status=ACTIVE"
    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1,
        '%s - "%s %s HTTP/%s" %d', ("127.0.0.1:12345", "POST", path, "1.1", 200), None,
    )
    before = record.getMessage()
    assert PrivateRequestPathFilter().filter(record) is True
    assert record.getMessage() == before
    assert redact_private_request_path(None) is None
    assert redact_private_request_path(0) == 0
    assert redact_private_request_path("ordinary-id") == "ordinary-id"


def test_mapping_access_arguments_keep_status_while_removing_private_path(private_path):
    record = logging.makeLogRecord({
        "name": "uvicorn.access", "msg": "GET %(path)s %(status)d",
        "args": {"path": private_path, "status": 403},
    })
    assert PrivateRequestPathFilter().filter(record) is True
    assert record.getMessage() == f"GET {PRIVATE_MEDIA_REDACTED} 403"


def test_production_factory_installs_filter_once_before_serving_without_loading_secrets(monkeypatch):
    logger = logging.getLogger("uvicorn.access")
    previous = list(logger.filters)
    logger.filters = [item for item in previous if not isinstance(item, PrivateRequestPathFilter)]
    monkeypatch.setenv("HUAI_ADMIN_REPOSITORY", "invalid-for-check")
    monkeypatch.setattr(production, "_load_connection_material", lambda: pytest.fail("不得读取私密配置"))
    try:
        for _ in range(2):
            with pytest.raises(RuntimeError, match="HUAI_ADMIN_REPOSITORY"):
                production.create_production_admin_app()
        assert sum(isinstance(item, PrivateRequestPathFilter) for item in logger.filters) == 1
    finally:
        logger.filters = previous


@pytest.mark.parametrize("kind", ["route", "validation", "internal", "origin"])
def test_security_audit_masks_only_target_and_preserves_error_classification(private_path, kind):
    repository = InMemoryAdminRepository()
    app = create_admin_app(repository=repository)
    path, method, headers = private_path, "GET", {}
    expected = (404, "request.route", "ROUTE_NOT_FOUND", "DENIED")
    if kind == "validation":
        @app.get(PRIVATE_MEDIA_PREFIX + "/{number}")
        def invalid_number(number: int):
            return {"number": number}
        expected = (422, "request.validation", "REQUEST_INVALID", "DENIED")
    elif kind == "internal":
        @app.get(PRIVATE_MEDIA_PREFIX + "/{token}")
        def internal_error(token: str):
            raise RuntimeError("synthetic-failure")
        expected = (500, "request.internal", "INTERNAL_ERROR", "FAILED")
    elif kind == "origin":
        path, method = "/api/iot/admin/v1/invalid" + private_path, "POST"
        headers = {"Origin": "https://untrusted.invalid"}
        expected = (403, "request.origin", "ORIGIN_DENIED", "DENIED")
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.request(method, path, headers=headers)
    assert response.status_code == expected[0]
    event = repository.list_audit_events()[0]
    assert (event.action, event.reason_code, event.result) == expected[1:]
    assert event.target_hint == PRIVATE_MEDIA_REDACTED
    assert event.trace_id and event.remote_address and event.occurred_at
    assert response.json()["trace_id"] == event.trace_id


def test_normal_route_audit_still_keeps_original_target_and_reason():
    repository = InMemoryAdminRepository()
    with TestClient(create_admin_app(repository=repository)) as client:
        response = client.get("/ordinary-unknown?value=visible")
    assert response.status_code == 404
    event = repository.list_audit_events()[0]
    assert event.target_hint == "/ordinary-unknown"
    assert event.action == "request.route" and event.reason_code == "ROUTE_NOT_FOUND"
