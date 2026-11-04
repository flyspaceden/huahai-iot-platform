from copy import deepcopy
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.models import SystemRole
from huahai_iot_admin.water_monitor import install_water_monitor_routes


@pytest.fixture
def monitor(monkeypatch):
    station_id, organization_id, actor, channel, gateway = [str(uuid4()) for _ in range(5)]
    station = SimpleNamespace(
        station_id=station_id, organization_id=organization_id, status="ACTIVE", source_type="DEVICE"
    )
    principal = SimpleNamespace(user=SimpleNamespace(user_id=actor, roles={SystemRole.ORG_ADMIN}))
    now = datetime(2026, 9, 29, 12, tzinfo=UTC)
    binding = {
        "channel_id": channel, "gateway_id": gateway, "metric_code": 41206, "unit": "mg/L",
        "config_revision": 13, "binding_revision": 1,
        "asset_id": str(uuid4()), "point_id": str(uuid4()),
    }

    def no_write(*args, **kwargs):
        pytest.fail("旧联调读取或停用配置入口不得生成、初始化或写入任何预警")

    monkeypatch.setattr("huahai_iot_admin.water_monitor.evaluate", no_write)

    class Repo:
        def get_station(self, key):
            return station if key == station_id else None

        def get_organization(self, key):
            return SimpleNamespace(status="ACTIVE") if key == organization_id else None

    class Store:
        def __init__(self):
            self.current = {
                "version": 1, "state_version": 4,
                "config": {
                    "enabled": True, "unit_name": "联调水桶", "note": "历史规则",
                    "rules": [{**payload(channel)["rules"][0], "binding": deepcopy(binding)}],
                },
                "state": {"channels": {"saved": {"history": [{"value": 99}]}}, "events": []},
            }
            self.events = [{
                "id": "saved-open", "key": "do", "kind": "range", "status": "OPEN",
                "label": "溶解氧", "detail": "历史异常",
                "first_seen_at": "2026-09-28T12:00:00+00:00",
            }]

        def read(self, station):
            return deepcopy(self.current)

        def history(self, station):
            return {"items": deepcopy(self.events), "has_more": False}

        save = initialize = state = no_write

    class Reader:
        channels = [binding]
        row = {
            **binding, "observed_at_ms": int(now.timestamp() * 1000), "value": 0.0,
            "source_type": "DEVICE", "quality": "SUSPECT", "calibration_state": "UNVERIFIED",
        }
        calls = []

        def catalog(self, station):
            return self.channels

        def observations(self, *args, **kwargs):
            self.calls.append((args, kwargs))
            return [self.row] if self.row else []

    def auth(request: Request):
        if request.headers.get("Authorization") != "test":
            raise HTTPException(401)
        return principal

    def write(request: Request):
        value = auth(request)
        if request.headers.get("X-CSRF-Token") != "csrf":
            raise HTTPException(403)
        return value

    app, store = FastAPI(), Store()
    store.reader = Reader()
    install_water_monitor_routes(
        app, repo=Repo(), clock=lambda: now, store=store, reader=store.reader,
        authenticated_dependency=Depends(auth), write_dependency=Depends(write),
        success=lambda request, value, status_code: JSONResponse(value, status_code=status_code),
        api_error=lambda code, reason, message: HTTPException(
            code, detail={"code": reason, "message": message}
        ),
        can_access_station=lambda user, station: True,
    )
    with TestClient(app) as client:
        yield client, station_id, channel, principal, store, binding


def payload(channel):
    return {"rules": [{"metric_code": 41206, "channel_id": channel, "minimum": 5.0}]}


def headers():
    return {
        "Authorization": "test", "X-CSRF-Token": "csrf", "If-Match": "1",
        "Idempotency-Key": "configure-one",
    }


@pytest.mark.parametrize("url", [
    "/api/iot/admin/v1/water-monitor", "/api/iot/admin/v1/screen-overview/water-monitor",
])
def test_refresh_only_reads_facts_and_preserves_old_event_state_without_evaluation(monitor, url):
    client, station, _, _, store, _ = monitor
    original = deepcopy(store.current)
    for _ in range(2):
        response = client.get(url, params={"station_id": station}, headers=headers())
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "private, no-store"
        result = response.json()
        assert result["source_type"] == "DEVICE" and result["data_truth"] == "FIELD_UNVERIFIED"
        assert result["evaluation_mode"] == "HISTORICAL_ONLY"
        assert result["read_only"] is True and result["current_evaluation_enabled"] is False
        assert result["checked_at"] is None and result["retrieved_at"] == "2026-09-29T12:00:00+00:00"
        assert result["metrics"] == []
        assert result["readings"][0]["value"] == 0.0
        assert result["readings"][0]["quality"] == "SUSPECT"
        assert result["readings"][0]["calibration_state"] == "UNVERIFIED"
        assert "rule" not in result["readings"][0] and "status" not in result["readings"][0]
        assert "history" not in result["readings"][0]
        assert result["events"] == store.events and "state" not in result
        assert result["version"] == 1 and result["state_version"] == 4
    assert store.current == original and store.events[0]["status"] == "OPEN"


def test_scoped_history_never_returns_unfiltered_internal_windows(monitor):
    client, station, _, _, store, _ = monitor
    store.current["state"]["events"] = [{"id": "outside-scope", "detail": "PRIVATE_OTHER_UNIT"}]
    store.current["state"]["channels"]["private"] = {"history": [{"value": "PRIVATE_WINDOW"}]}
    original = deepcopy(store.current)
    store.history = lambda _: {"items": [{"id": "scoped", "status": "OPEN"}], "has_more": True}
    result = client.get(
        "/api/iot/admin/v1/water-monitor", params={"station_id": station}, headers=headers(),
    ).json()
    assert result["events"] == [{"id": "scoped", "status": "OPEN"}]
    assert result["history_has_more"] is True and "PRIVATE_" not in str(result)
    assert store.current == original


def test_new_base_is_not_initialized_and_does_not_claim_current_safety(monitor):
    client, station, _, _, store, _ = monitor
    store.current.update(config=None, version=0, state_version=0)
    result = client.get(
        "/api/iot/admin/v1/water-monitor", params={"station_id": station}, headers=headers(),
    ).json()
    assert result["config"] is None and result["metrics"] == [] and result["readings"] == []
    assert store.current["config"] is None and not store.reader.calls


@pytest.mark.parametrize("change", [
    "removed", "binding_revision", "source", "future", "quality", "nonfinite",
])
def test_unusable_or_reassigned_samples_cannot_become_current_facts(monitor, change):
    client, station, _, _, store, _ = monitor
    if change == "removed":
        store.reader.channels = []
    elif change == "binding_revision":
        store.reader.channels = [{**store.reader.channels[0], "binding_revision": 2}]
    elif change == "source":
        store.reader.row = {**store.reader.row, "source_type": "TEST_GENERATOR"}
    elif change == "future":
        store.reader.row = {**store.reader.row, "observed_at_ms": store.reader.row["observed_at_ms"] + 1000}
    elif change == "quality":
        store.reader.row = {**store.reader.row, "quality": "BAD"}
    else:
        store.reader.row = {**store.reader.row, "value": float("nan")}
    result = client.get(
        "/api/iot/admin/v1/water-monitor", params={"station_id": station}, headers=headers(),
    ).json()
    assert not result["readings"] or result["readings"][0]["value"] is None
    assert result["metrics"] == [] and result["events"][0]["status"] == "OPEN"


def test_unproven_collection_context_cannot_reuse_old_saved_sample(monitor):
    client, station, _, _, store, binding = monitor
    binding["collection_provenance"] = {"managed": True}
    result = client.get(
        "/api/iot/admin/v1/water-monitor", params={"station_id": station}, headers=headers(),
    ).json()
    assert result["readings"][0]["value"] is None
    assert store.reader.calls[0][1]["station"].station_id == station


def test_old_config_is_definitively_rejected_without_catalog_or_write(monitor):
    client, station, channel, _, store, _ = monitor
    original = deepcopy(store.current)
    store.reader.catalog = lambda _: pytest.fail("停用入口不应查询候选或执行旧配置")
    for _ in range(2):
        response = client.post(
            f"/api/iot/admin/v1/water-monitor/{station}/configure",
            json=payload(channel), headers=headers(),
        )
        assert response.status_code == 409
        assert response.json()["detail"] == {
            "code": "LEGACY_MONITOR_CONFIG_FORBIDDEN",
            "message": "旧联调预警已停用，请在预警规则中心设置当前预警",
        }
    assert store.current == original


def test_retired_routes_keep_authentication_scope_write_permissions_and_preconditions(monitor):
    client, station, channel, principal, _, _ = monitor
    url = "/api/iot/admin/v1/water-monitor"
    configure = f"{url}/{station}/configure"
    assert client.get(url, params={"station_id": station}).status_code == 401
    assert client.get(url, params={"station_id": str(uuid4())}, headers=headers()).status_code == 404
    assert client.post(configure, json=payload(channel), headers={"Authorization": "test"}).status_code == 403
    principal.user.roles = {SystemRole.VIEWER}
    assert client.post(configure, json=payload(channel), headers=headers()).status_code == 403
    principal.user.roles = {SystemRole.ORG_ADMIN}
    for key in ("If-Match", "Idempotency-Key"):
        assert client.post(
            configure, json=payload(channel), headers={k: v for k, v in headers().items() if k != key},
        ).status_code == 428
    assert client.post(configure, json={"rules": []}, headers=headers()).status_code == 422


def test_read_failure_does_not_fall_back_to_saved_sample_or_old_current_status(monitor):
    client, station, _, _, store, _ = monitor

    def unavailable(_):
        raise MetadataRepositoryError(503, "MONITOR_UNAVAILABLE", "历史暂时无法读取")

    store.history = unavailable
    response = client.get(
        "/api/iot/admin/v1/water-monitor", params={"station_id": station}, headers=headers(),
    )
    assert response.status_code == 503 and response.json()["detail"]["message"] == "历史暂时无法读取"
