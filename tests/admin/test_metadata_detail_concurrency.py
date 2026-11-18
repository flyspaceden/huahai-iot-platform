"""同步元数据明细不能阻塞整个 ASGI 事件循环；身份仍逐请求验证。"""
from __future__ import annotations

import asyncio
from contextvars import ContextVar
from datetime import UTC, datetime
import inspect
import threading

from fastapi.routing import APIRoute
import httpx2 as httpx
import pytest

from huahai_iot_admin import (
    AdminSettings, AdminUser, InMemoryAdminRepository, SystemRole,
    create_admin_app, hash_admin_password,
)
from huahai_iot_admin.api import API_PREFIX, SESSION_COOKIE
from huahai_iot_admin.security import token_hash

ORIGIN = "https://detail-concurrency.test"
NOW = datetime(2026, 11, 10, 12, tzinfo=UTC)
PASSWORD = "test-only-detail-concurrency-password"
PASSWORD_HASH = hash_admin_password(PASSWORD)
SYNC_READS = {
    "api": {"me", "user_detail", "organization_detail", "station_detail", "audit_logs"},
    "phase2": {
        "gateway_detail", "list_credentials", "sensor_detail", "calibration_targets",
        "list_calibrations", "list_metrics", "list_change_requests_route",
        "change_request_detail", "calibration_evidence",
    },
    "phase3": {"batch_detail", "inspection_detail", "list_attachments", "alert_detail"},
    "phase4": {
        "list_advice", "advice_detail", "list_feeding_plans", "feeding_plan_detail",
        "list_feeding_ledgers", "list_safety_locks",
    },
    "phase5": {
        "list_corrections", "correction_detail", "list_metric_versions", "list_metric_requests",
        "metric_request_detail", "list_jobs", "job_detail",
    },
}


@pytest.fixture
def metadata_app():
    user = AdminUser(
        user_id="detail-admin", login_name="detail-admin", display_name="本地明细并发测试",
        password_hash=PASSWORD_HASH, roles=frozenset({SystemRole.PLATFORM_SUPER_ADMIN}),
    )
    repo = InMemoryAdminRepository.demo(users=[user])
    app = create_admin_app(
        repository=repo,
        settings=AdminSettings(allowed_origins=frozenset({ORIGIN}), require_login_mfa=False),
        now=lambda: NOW,
    )
    return app, repo, user


def test_all_known_sync_database_gets_use_workers_and_keep_async_auth(metadata_app):
    app, _, _ = metadata_app
    routes = {
        (route.endpoint.__module__.rsplit(".", 1)[-1], route.endpoint.__name__): route
        for route in app.routes if isinstance(route, APIRoute) and "GET" in route.methods
    }
    for module, names in SYNC_READS.items():
        for name in sorted(names):
            route = routes[(module, name)]
            assert not inspect.iscoroutinefunction(route.endpoint), (module, name, route.path)
            assert any(
                dependency.call is not None
                and dependency.call.__name__ == "authenticated"
                and inspect.iscoroutinefunction(dependency.call)
                for dependency in route.dependant.dependencies
            ), (module, name, "认证依赖必须在请求任务中恢复身份上下文")
    health = next(route for route in app.routes if isinstance(route, APIRoute) and route.path == "/healthz")
    assert inspect.iscoroutinefunction(health.endpoint), "纯内存健康检查无需线程池"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["organization", "station", "audit"])
async def test_blocked_detail_read_keeps_health_responsive_and_token_isolated(
    metadata_app, monkeypatch, kind,
):
    app, repo, user = metadata_app
    station = repo.list_stations()[0]
    organization = repo.list_organizations()[0]
    path, method = {
        "organization": (f"/organizations/{organization.organization_id}", "get_organization"),
        "station": (f"/stations/{station.station_id}", "get_station"),
        "audit": ("/audit-logs", "list_audit_events"),
    }[kind]
    route = next(
        route for route in app.routes if isinstance(route, APIRoute)
        and route.endpoint.__name__ == {"organization": "organization_detail", "station": "station_detail", "audit": "audit_logs"}[kind]
    )
    assert not inspect.iscoroutinefunction(route.endpoint), "同步数据库明细仍会阻塞整个事件循环"
    event_loop_thread = threading.get_ident()
    auth_context: ContextVar[str | None] = ContextVar("detail_test_auth", default=None)
    original_resolve = repo.resolve_session
    original_read = getattr(repo, method)
    started, release = threading.Event(), threading.Event()
    observed = {}

    def resolve(hashed_token, now):
        assert threading.get_ident() != event_loop_thread
        result = original_resolve(hashed_token, now)
        auth_context.set(hashed_token)
        return result

    def bind(hashed_token):
        assert threading.get_ident() == event_loop_thread
        auth_context.set(hashed_token)

    def slow_read(*args, **kwargs):
        observed.update(thread=threading.get_ident(), token=auth_context.get())
        started.set()
        assert release.wait(5), "数据库阻塞未释放，可能卡住了事件循环"
        return original_read(*args, **kwargs)

    monkeypatch.setattr(repo, "resolve_session", resolve)
    monkeypatch.setattr(repo, "bind_session_context", bind, raising=False)
    monkeypatch.setattr(repo, method, slow_read)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as client:
        login = await client.post(
            f"{API_PREFIX}/auth/login", headers={"Origin": ORIGIN},
            json={"login_name": user.login_name, "password": PASSWORD},
        )
        assert login.status_code == 200, login.text
        cookie = client.cookies.get(SESSION_COOKIE)
        assert cookie
        slow = asyncio.create_task(client.get(API_PREFIX + path))
        try:
            assert await asyncio.to_thread(started.wait, 1)
            assert not slow.done()
            health = await asyncio.wait_for(client.get("/healthz"), timeout=1)
            assert health.status_code == 200 and health.json()["data"]["status"] == "ok"
            assert not slow.done(), "健康检查必须在数据库仍被阻塞时完成"
            assert observed["thread"] != event_loop_thread
            assert observed["token"] == token_hash(cookie)
            assert auth_context.get() is None, "身份不能泄漏到调用任务"
        finally:
            release.set()
            response = await slow
        assert response.status_code == 200, response.text
