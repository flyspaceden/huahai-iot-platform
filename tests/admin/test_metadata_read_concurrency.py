"""ASGI regression for worker-thread metadata reads and auth context propagation.

The slow synchronous repository deliberately holds a threading.Event. This is
not a latency benchmark or proof of PostgreSQL throughput: it checks that the
actual installed FastAPI/AnyIO stack offloads route bodies while preserving a
ContextVar set by the real async authentication dependency.
"""

from __future__ import annotations

import asyncio
import inspect
import threading
from collections import Counter
from contextvars import ContextVar
from dataclasses import replace
from datetime import UTC, datetime

import httpx2 as httpx
import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from huahai_iot_admin import (
    AdminSettings,
    AdminUser,
    InMemoryAdminRepository,
    SystemRole,
    create_admin_app,
    hash_admin_password,
)
from huahai_iot_admin.api import API_PREFIX, SESSION_COOKIE
from huahai_iot_admin.models import GatewayRecord, SensorRecord
from huahai_iot_admin.security import token_hash

ORIGIN = "https://admin.test"
NOW = datetime(2026, 9, 5, tzinfo=UTC)
PASSWORD = "metadata concurrency test password"
PASSWORD_HASH = hash_admin_password(PASSWORD)
READS = [
    ("users", "page_managed_users"),
    ("roles", "list_role_catalog"),
    ("permissions", "list_permission_catalog"),
    ("organizations", "list_organizations"),
    ("stations", "list_stations"),
    ("gateways", "list_gateways"),
    ("sensors", "list_sensors"),
    ("batches", "list_batches"),
    ("inspections", "list_inspections"),
    ("alerts", "list_alerts"),
    ("audit-logs", "list_audit_events"),
    ("metrics", "list_metrics"),
    ("change-requests", "page_change_requests"),
    ("decision-advice", "list_advices"),
    ("feeding-plans", "list_feeding_plans"),
    ("telemetry-corrections", "list_telemetry_corrections"),
    ("metric-change-requests", "list_metric_change_requests"),
    ("system/jobs", "list_admin_jobs"),
    ("telemetry/latest", "list_stations"),
    ("telemetry/series?time_from=2026-09-04T00:00:00Z&time_to=2026-09-05T00:00:00Z", "list_stations"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("path", "method"), READS)
async def test_metadata_read_does_not_block_health_and_inherits_auth_context(
    path: str, method: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = AdminUser(
        user_id="concurrency-admin",
        login_name="concurrency-admin",
        display_name="并发测试管理员",
        password_hash=PASSWORD_HASH,
        roles=frozenset({SystemRole.PLATFORM_SUPER_ADMIN}),
    )
    repo = InMemoryAdminRepository.demo(users=[user])
    app = create_admin_app(
        repository=repo,
        settings=AdminSettings(allowed_origins=frozenset({ORIGIN}), require_login_mfa=False),
        now=lambda: NOW,
    )
    route = next(
        route for route in app.routes
        if isinstance(route, APIRoute) and route.path == f"{API_PREFIX}/{path.split('?')[0]}"
        and "GET" in route.methods
    )
    assert inspect.iscoroutinefunction(route.endpoint) == path.startswith("telemetry/")
    assert any(
        dependency.call is not None
        and dependency.call.__name__ == "authenticated"
        and inspect.iscoroutinefunction(dependency.call)
        for dependency in route.dependant.dependencies
    ), "Authentication must remain async so token context survives dependency resolution"
    auth_context: ContextVar[str | None] = ContextVar("metadata_test_auth", default=None)
    original_resolve = repo.resolve_session
    original_read = getattr(repo, method)
    started, release = threading.Event(), threading.Event()
    event_loop_thread = threading.get_ident()
    observed: dict[str, object] = {}

    def resolve(hashed_token, now):
        assert threading.get_ident() != event_loop_thread
        result = original_resolve(hashed_token, now)
        # Same place where PostgresAdminRepository.resolve_session writes its
        # request-specific _current_token_hash before a protected RPC read.
        auth_context.set(hashed_token)
        return result

    def bind(hashed_token):
        assert threading.get_ident() == event_loop_thread
        auth_context.set(hashed_token)

    def slow_read(*args, **kwargs):
        observed["thread"] = threading.get_ident()
        observed["token"] = auth_context.get()
        started.set()
        assert release.wait(5), "Slow read was not released; it may be blocking the event loop"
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
        slow = asyncio.create_task(client.get(f"{API_PREFIX}/{path}"))
        try:
            assert await asyncio.to_thread(started.wait, 1), "Repository read did not start"
            assert not slow.done()
            health = await asyncio.wait_for(client.get("/healthz"), timeout=1)
            assert health.status_code == 200, health.text
            assert health.json()["data"]["status"] == "ok"
            assert not slow.done(), "Health must finish while metadata read remains blocked"
            assert observed["thread"] != event_loop_thread
            assert observed["token"] == token_hash(cookie)
            assert auth_context.get() is None, "Request context must not leak to the caller task"
        finally:
            release.set()
            response = await slow
        assert response.status_code == 200, response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["resolve_session", "touch_session"])
async def test_waiting_for_session_database_lock_does_not_stop_other_requests(method, monkeypatch):
    user = AdminUser(
        user_id="lock-admin", login_name="lock-admin", display_name="Lock admin",
        password_hash=PASSWORD_HASH, roles=frozenset({SystemRole.PLATFORM_SUPER_ADMIN}),
    )
    repo = InMemoryAdminRepository.demo(users=[user])
    app = create_admin_app(
        repository=repo,
        settings=AdminSettings(allowed_origins=frozenset({ORIGIN}), require_login_mfa=False),
        now=lambda: NOW,
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as client:
        response = await client.post(f"{API_PREFIX}/auth/login", headers={"Origin": ORIGIN},
                                    json={"login_name": user.login_name, "password": PASSWORD})
        assert response.status_code == 200
        started, release = threading.Event(), threading.Event()
        original = getattr(repo, method)

        def waiting(*args, **kwargs):
            started.set()
            assert release.wait(5), "Authentication blocked the ASGI event loop"
            return original(*args, **kwargs)

        monkeypatch.setattr(repo, method, waiting)
        slow = asyncio.create_task(client.get(f"{API_PREFIX}/stations"))
        try:
            assert await asyncio.to_thread(started.wait, 1)
            health = await asyncio.wait_for(client.get("/healthz"), timeout=1)
            assert health.status_code == 200
            assert not slow.done()
        finally:
            release.set()
            response = await slow
        assert response.status_code == 200, response.text


def metadata_fixture():
    superuser = AdminUser(
        user_id="super", login_name="super", display_name="超级管理员", password_hash=PASSWORD_HASH,
        roles=frozenset({SystemRole.PLATFORM_SUPER_ADMIN}),
    )
    limited = AdminUser(
        user_id="limited", login_name="limited", display_name="限定基地人员", password_hash=PASSWORD_HASH,
        roles=frozenset({SystemRole.VIEWER}), organization_scopes=frozenset({"org-allowed"}),
        # site-1 belongs to a forbidden organization; being in the station list
        # must not bypass the independent organization check.
        station_scopes=frozenset({"site-0", "site-1"}),
    )
    template = InMemoryAdminRepository.demo()
    organizations = [replace(template.list_organizations()[0], organization_id=org)
                     for org in ["org-allowed", "org-forbidden"]]
    stations = [replace(template.list_stations()[0], station_id=f"site-{i}", station_code=f"SITE-{i}",
                        organization_id=organizations[i % 2].organization_id) for i in range(10)]
    gateways = [GatewayRecord(f"gateway-{i}", f"site-{i}", f"GW-{i}", f"node-{i}") for i in range(10)]
    sensors = [SensorRecord(f"sensor-{i}", f"gateway-{i % 10}", f"SENSOR-{i:03}", 41201)
               for i in range(125)]
    repo = InMemoryAdminRepository(
        users=[superuser, limited], organizations=organizations, stations=stations,
        gateways=gateways, sensors=sensors,
    )
    app = create_admin_app(
        repository=repo,
        settings=AdminSettings(allowed_origins=frozenset({ORIGIN}), require_login_mfa=False),
        now=lambda: NOW,
    )
    return repo, app, sensors


@pytest.mark.parametrize("path", ["sensors", "gateways"])
def test_binding_lookups_are_bounded_by_unique_ids_and_not_cached_across_requests(
    path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, app, _ = metadata_fixture()
    gateway_calls: Counter[str] = Counter()
    station_calls: Counter[str] = Counter()
    original_gateway, original_station = repo.get_gateway, repo.get_station

    def get_gateway(identifier):
        gateway_calls[identifier] += 1
        return original_gateway(identifier)

    def get_station(identifier):
        station_calls[identifier] += 1
        return original_station(identifier)

    monkeypatch.setattr(repo, "get_gateway", get_gateway)
    monkeypatch.setattr(repo, "get_station", get_station)
    with TestClient(app, base_url=ORIGIN) as client:
        assert client.post(f"{API_PREFIX}/auth/login", headers={"Origin": ORIGIN},
                           json={"login_name": "super", "password": PASSWORD}).status_code == 200
        for number in (1, 2):
            result = client.get(f"{API_PREFIX}/{path}?limit=200")
            assert result.status_code == 200, result.text
            assert len(result.json()["data"]) == (125 if path == "sensors" else 10)
            assert station_calls == Counter({f"site-{i}": number for i in range(10)})
            if path == "sensors":
                assert gateway_calls == Counter({f"gateway-{i}": number for i in range(10)})


def test_sensor_lookup_cache_preserves_scope_and_hides_missing_bindings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, app, sensors = metadata_fixture()
    sensors += [SensorRecord(f"broken-{i}", gateway, f"BROKEN-{i}", 41201)
                for i, gateway in enumerate(["absent-gateway"] * 3 + ["orphan-gateway"] * 3)]
    original_gateway, original_station = repo.get_gateway, repo.get_station
    gateway_calls: Counter[str] = Counter()
    station_calls: Counter[str] = Counter()

    def get_gateway(identifier):
        gateway_calls[identifier] += 1
        if identifier == "orphan-gateway":
            return GatewayRecord(identifier, "absent-station", "ORPHAN", "orphan-node")
        return original_gateway(identifier)

    def get_station(identifier):
        station_calls[identifier] += 1
        return original_station(identifier)

    monkeypatch.setattr(repo, "list_sensors", lambda: sensors)
    monkeypatch.setattr(repo, "get_gateway", get_gateway)
    monkeypatch.setattr(repo, "get_station", get_station)
    with TestClient(app, base_url=ORIGIN) as client:
        login = client.post(f"{API_PREFIX}/auth/login", headers={"Origin": ORIGIN},
                            json={"login_name": "limited", "password": PASSWORD})
        assert login.status_code == 200, login.text
        result = client.get(f"{API_PREFIX}/sensors?limit=200")
        assert result.status_code == 200, result.text
        assert {row["sensor_id"] for row in result.json()["data"]} == {
            f"sensor-{i}" for i in range(0, 125, 10)
        }
        assert gateway_calls["absent-gateway"] == 1
        assert gateway_calls["orphan-gateway"] == 1
        assert station_calls["absent-station"] == 1
        # A second request must repeat even negative lookups, rather than keep
        # stale absence or permission data in a shared process cache.
        again = client.get(f"{API_PREFIX}/sensors?limit=200")
        assert again.status_code == 200
        assert gateway_calls["absent-gateway"] == 2
        assert station_calls["absent-station"] == 2
