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
def monitor():
    station_id, organization_id, actor, channel, gateway = [str(uuid4()) for _ in range(5)]
    station = SimpleNamespace(
        station_id=station_id, organization_id=organization_id, status="ACTIVE", source_type="DEVICE"
    )
    principal = SimpleNamespace(user=SimpleNamespace(user_id=actor, roles={SystemRole.ORG_ADMIN}))
    now = datetime(2026, 9, 29, 12, tzinfo=UTC)
    binding = {
        "channel_id": channel,
        "gateway_id": gateway,
        "metric_code": 41206,
        "unit": "mg/L",
        "config_revision": 13,
        "binding_revision": 1,
        "asset_id": str(uuid4()),
        "point_id": str(uuid4()),
    }

    class Repo:
        def get_station(self, key):
            return station if key == station_id else None

        def get_organization(self, key):
            return SimpleNamespace(status="ACTIVE") if key == organization_id else None

    class Store:
        current = {"version": 0, "state_version": 0, "config": None, "state": {"channels": {}, "events": []}}
        cached = {}

        def read(self, station):
            return deepcopy(self.current)

        def save(self, station, expected, config, command):
            if command.idempotency_key_hash in self.cached:
                return self.cached[command.idempotency_key_hash]
            if self.current["version"] != expected:
                raise MetadataRepositoryError(409, "VERSION_CONFLICT", "Conflict")
            self.current = {
                "version": expected + 1,
                "state_version": 0,
                "config": config,
                "state": {"channels": {}, "events": []},
            }
            result = {"value": {"station_id": station_id, "version": expected + 1, "config": config}}
            self.cached[command.idempotency_key_hash] = result
            return result

        def state(self, station, config_version, version, state):
            if self.current["version"] != config_version or self.current["state_version"] != version:
                return False
            self.current.update(state=state, state_version=version + 1)
            return True

    class Reader:
        channels = [binding]

        def catalog(self, station):
            return self.channels

        def observations(self, *args, **kwargs):
            return [
                {
                    **binding,
                    "observed_at_ms": int(now.timestamp() * 1000),
                    "value": 4.0,
                    "source_type": "DEVICE",
                    "quality": "SUSPECT",
                    "calibration_state": "UNVERIFIED",
                }
            ]

    def auth(request: Request):
        if request.headers.get("Authorization") != "test":
            raise HTTPException(401)
        return principal

    def write(request: Request):
        value = auth(request)
        if request.headers.get("X-CSRF-Token") != "csrf":
            raise HTTPException(403)
        return value

    app = FastAPI()
    store = Store()
    store.reader = Reader()
    install_water_monitor_routes(
        app,
        repo=Repo(),
        clock=lambda: now,
        store=store,
        reader=store.reader,
        authenticated_dependency=Depends(auth),
        write_dependency=Depends(write),
        success=lambda request, value, status_code: JSONResponse(value, status_code=status_code),
        api_error=lambda code, reason, message: HTTPException(code, detail=reason),
        can_access_station=lambda user, station: True,
    )
    with TestClient(app) as client:
        yield client, station_id, channel, principal, store, binding


def payload(channel):
    return {"rules": [{"metric_code": 41206, "channel_id": channel, "minimum": 5.0}]}


def test_scoped_history_response_never_returns_unfiltered_internal_windows(monitor):
    c, station, channel, _, store, _ = monitor
    response = c.post(
        "/api/iot/admin/v1/water-monitor/"+station+"/configure",
        json=payload(channel), headers={**headers(),"If-Match":"0"},
    )
    assert response.status_code == 200
    store.current["state"]["events"] = [{
        "id":"outside-scope","key":"private-window","kind":"range","status":"OPEN",
        "detail":"PRIVATE_OTHER_UNIT",
    }]
    store.current["state"]["channels"]["private"] = {"history":[{"value":"PRIVATE_WINDOW"}]}
    store.history = lambda _: {"items":[{"id":"scoped","status":"OPEN"}],"has_more":False}
    result = c.get(
        "/api/iot/admin/v1/water-monitor",params={"station_id":station},headers=headers(),
    ).json()
    assert result["events"] == [{"id":"scoped","status":"OPEN"}]
    assert "state" not in result and "PRIVATE_" not in str(result)
    assert store.current["state"]["events"][0]["detail"] == "PRIVATE_OTHER_UNIT"
    assert store.current["state"]["channels"]["private"]["history"][0]["value"] == "PRIVATE_WINDOW"


def test_moved_out_channel_with_old_managed_binding_and_empty_catalog_is_missing(monitor):
    c, station, channel, _, store, binding = monitor
    binding["collection_provenance"] = {
        "managed": True, "resolution_state": "RESOLVED", "is_current": True,
        "business_station_id": station, "deployment_period_id": str(uuid4()),
        "installation_period_id": str(uuid4()), "control_generation": 1,
    }
    response = c.post(
        "/api/iot/admin/v1/water-monitor/" + station + "/configure",
        json=payload(channel), headers=headers(),
    )
    assert response.status_code == 200
    store.reader.channels = []
    store.history = lambda _: {"items": [], "has_more": False}
    result = c.get(
        "/api/iot/admin/v1/water-monitor", params={"station_id": station}, headers=headers(),
    )
    assert result.status_code == 200
    metric = result.json()["metrics"][0]
    assert metric["quality"] == "MISSING" and metric["value"] is None
    assert metric["history"] == [] and "state" not in result.json()


def headers():
    return {
        "Authorization": "test",
        "X-CSRF-Token": "csrf",
        "If-Match": "0",
        "Idempotency-Key": "configure-one",
    }


def test_real_reads_scope_and_controls_permissions(monitor):
    c, station, channel, principal, _, binding = monitor
    url = "/api/iot/admin/v1/water-monitor"
    assert c.get(url, params={"station_id": station}).status_code == 401
    assert c.get(url, params={"station_id": str(uuid4())}, headers=headers()).status_code == 404
    configure = url + "/" + station + "/configure"
    assert c.post(configure, json=payload(channel), headers={"Authorization": "test"}).status_code == 403
    assert c.post(configure, json=payload(str(uuid4())), headers=headers()).status_code == 422
    principal.user.roles = {SystemRole.VIEWER}
    assert c.post(configure, json=payload(channel), headers=headers()).status_code == 403
    principal.user.roles = {SystemRole.ORG_ADMIN}
    binding["unit"] = "mS/cm"
    assert c.post(configure, json=payload(channel), headers=headers()).status_code == 422


def test_live_read_is_provisional_and_refresh_does_not_duplicate_samples(monitor):
    c, station, channel, _, store, _ = monitor
    url = "/api/iot/admin/v1/water-monitor"
    response = c.post(url + "/" + station + "/configure", json=payload(channel), headers=headers())
    assert response.status_code == 200
    assert (
        c.post(url + "/" + station + "/configure", json=payload(channel), headers=headers()).json()
        == response.json()
    )
    first = c.get(url, params={"station_id": station}, headers=headers())
    assert first.status_code == 200
    data = first.json()
    assert data["source_type"] == "DEVICE" and data["purpose"] == "COMMISSIONING"
    assert data["data_truth"] == "FIELD_UNVERIFIED"
    assert data["metrics"][0]["value"] == 4.0 and data["metrics"][0]["quality"] == "SUSPECT"
    assert data["metrics"][0]["status"] == "pending" and not data["events"]
    assert len(data["metrics"][0]["history"]) == 1
    second = c.get(url, params={"station_id": station}, headers=headers()).json()
    assert second["state_version"] == data["state_version"]
    assert next(iter(store.current["state"]["channels"].values()))["count"] == 1


def test_new_base_initializes_once_and_preserves_paused_configuration(monitor):
    c, station, channel, _, store, binding = monitor
    calls = []

    def initialize(target):
        calls.append(target.station_id)
        store.current = {
            'version': 1, 'state_version': 0,
            'config': {**payload(channel), 'enabled': True, 'unit_name': '本基地水体预警',
                       'note': '系统自动初始化',
                       'configured_at': '2026-09-29T11:00:00+00:00',
                       'rules': [{**payload(channel)['rules'][0], 'maximum': None,
                                  'duration_seconds': 60, 'recovery_seconds': 60,
                                  'freshness_seconds': 120, 'max_gap_seconds': 90,
                                  'min_samples': 2, 'hysteresis': .1, 'binding': binding}]},
            'state': {'channels': {}, 'events': []},
        }
        return deepcopy(store.current)

    store.initialize = initialize
    url = '/api/iot/admin/v1/water-monitor'
    first = c.get(url, params={'station_id': station}, headers=headers())
    assert first.status_code == 200
    assert first.json()['metrics'][0]['status'] == 'pending'
    assert calls == [station]
    store.current['config']['enabled'] = False
    second = c.get(url, params={'station_id': station}, headers=headers())
    assert second.status_code == 200
    assert second.json()['metrics'][0]['status'] == 'disabled'
    assert calls == [station]
