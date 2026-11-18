"""验证当前实际装配的传感器读取链不会同步阻塞ASGI，不连接外部设备或数据库。"""
import asyncio
from contextvars import ContextVar
from datetime import UTC, datetime
import threading

import httpx2 as httpx
import pytest

from huahai_iot.metric_catalog import legacy_snapshot
from huahai_iot_admin import (
    AdminSettings, AdminUser, InMemoryAdminRepository, SystemRole,
    create_admin_app, hash_admin_password,
)
from huahai_iot_admin.api import SESSION_COOKIE
from huahai_iot_admin.runtime_metric_catalog import install_runtime_metric_catalog
from huahai_iot_admin.security import token_hash

ORIGIN = "https://sensor-read-concurrency.test"
BASE = "20000000-0000-4000-8000-000000000001"
POND = "20000000-0000-4000-8000-000000000002"
GATEWAY = "20000000-0000-4000-8000-000000000003"
ORG = "20000000-0000-4000-8000-000000000004"
PASSWORD = "test-only-sensor-read-concurrency"
PASSWORD_HASH = hash_admin_password(PASSWORD)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["catalog", "summary", "points", "configuration", "catalog_loader"])
async def test_installed_sensor_read_keeps_health_responsive_and_auth_context(kind, monkeypatch):
    user = AdminUser("sensor-read-admin", "sensor-read-admin", "本地传感器并发测试",
                     PASSWORD_HASH, frozenset({SystemRole.PLATFORM_SUPER_ADMIN}))
    repo = InMemoryAdminRepository.demo(users=[user])
    started, release = threading.Event(), threading.Event()
    main = threading.get_ident()
    observed = {}
    identity: ContextVar[str | None] = ContextVar("sensor_read_test_identity", default=None)
    original = repo.resolve_session

    def resolve(hashed, now):
        result = original(hashed, now)
        identity.set(hashed)
        return result

    def bind(hashed):
        identity.set(hashed)

    def slow():
        observed.update(thread=threading.get_ident(), token=identity.get())
        started.set()
        assert release.wait(5), "传感器读取阻塞了事件循环"

    def protected(action, statement, params=(), **kwargs):
        assert not kwargs.get("write"), "本用例只应读取"
        match = {
            "catalog": "sensor_template_list(", "summary": "sensor_template_catalog_summary(",
            "points": "measurement_points_for_pond(", "configuration": "sensor_configuration_get_for_pond(",
        }.get(kind)
        if match and match in statement:
            slow()
        if "pond_configuration_context(" in statement:
            return {"gateway_id": GATEWAY, "unit_id": POND, "station_id": BASE,
                    "organization_id": ORG, "technical_station_id": BASE,
                    "node_id": "local-test-node", "source_type": "TEST_GENERATOR", "point_ids": []}
        if "sensor_template_" in statement:
            return {"published": [], "drafts": []}
        if "measurement_points_for_pond(" in statement:
            return []
        if "sensor_configuration_get_for_pond(" in statement:
            return {"desired_revision": 0, "gateway_id": GATEWAY}
        raise AssertionError(statement)

    monkeypatch.setattr(repo, "resolve_session", resolve)
    monkeypatch.setattr(repo, "bind_session_context", bind, raising=False)
    monkeypatch.setattr(repo, "_protected_rpc", protected, raising=False)
    app = create_admin_app(repository=repo, settings=AdminSettings(
        allowed_origins=frozenset({ORIGIN}), require_login_mfa=False, sensor_config_enabled=True,
    ), now=lambda: datetime(2026, 11, 11, tzinfo=UTC))
    snapshot = legacy_snapshot()

    def loader():
        if kind == "catalog_loader":
            slow()
        return snapshot

    install_runtime_metric_catalog(app, admin_loader=loader)
    path = {
        "catalog": f"/sensor-model-templates?organization_id={ORG}",
        "summary": f"/sensor-model-templates?organization_id={ORG}&summary=true",
        "points": f"/measurement-points?station_id={BASE}&unit_id={POND}",
        "configuration": f"/gateways/{GATEWAY}/configuration?unit_id={POND}",
        "catalog_loader": f"/sensor-model-templates?organization_id={ORG}&summary=true",
    }[kind]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as client:
        login = await client.post("/api/iot/admin/v1/auth/login", headers={"Origin": ORIGIN},
                                  json={"login_name": user.login_name, "password": PASSWORD})
        assert login.status_code == 200, login.text
        cookie = client.cookies.get(SESSION_COOKIE)
        assert cookie
        pending = asyncio.create_task(client.get("/api/iot/admin/v1" + path))
        try:
            assert await asyncio.to_thread(started.wait, 1), "读取未进入指定阻塞点"
            assert not pending.done()
            health = await asyncio.wait_for(client.get("/healthz"), timeout=1)
            assert health.status_code == 200 and not pending.done()
            assert observed["thread"] != main
            if kind != "catalog_loader":
                assert observed["token"] == token_hash(cookie)
            assert identity.get() is None
        finally:
            release.set()
            response = await pending
        assert response.status_code == 200, response.text
