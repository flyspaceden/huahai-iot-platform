"""只读路由转交契约；数据库投影与RLS由独立reader测试验证。"""

from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from huahai_iot_farm.api import install_farm_routes
from huahai_iot_farm.permissions import route_permission
from huahai_iot_farm.repository import FarmError


def test_saved_monitor_routes_validate_resource_and_path_wins_over_query():
    company, station, unit = map(str, [uuid4(), uuid4(), uuid4()])
    calls = []

    def context(request, organization_id, write=False):
        assert not write
        assert str(organization_id) == company
        assert route_permission(request.url.path, request.method) == "iot.alerts.read"
        return {"user_id": "verified-test-principal"}

    def resource(kind, identifier):
        if str(identifier) != {"station": station, "unit": unit}[kind]:
            raise FarmError("RESOURCE_NOT_FOUND", "scope denied", 404)
        return {"organization_id": company, "unit_id": unit, "station_id": station}

    def reader(actor, organization_id, selected, kind, params):
        calls.append((selected, kind, params))
        assert organization_id == company
        return {
            "state": "AVAILABLE",
            "items": [],
            "saved_at": "2026-10-16T00:00:00Z",
            "state_version": 17,
            "source_type": "DEVICE",
            "data_truth": "FIELD_UNVERIFIED",
            "purpose": "COMMISSIONING",
            "evaluation_mode": "ON_REFRESH",
            "read_only": True,
            "retention_limit": 100,
            "history_complete": False,
            "has_more": False,
            "next_cursor": None,
        }

    service = SimpleNamespace(
        context=context,
        run=lambda actor, org, callback: callback(SimpleNamespace(resource=resource)),
        iot_reader=reader,
    )
    client = TestClient(install_farm_routes(FastAPI(), service=service))
    base = f"/api/iot/farm/v1/organizations/{company}"
    response = client.get(base + f"/units/{unit}/water-monitor", params={"unit_id": str(uuid4())})
    assert response.status_code == 200 and response.json()["data"]["state_version"] == 17
    assert calls[-1][0]["unit_id"] == unit and calls[-1][1] == "water_monitor"
    response = client.get(base + f"/stations/{station}/water-monitor", params={"station_id": str(uuid4())})
    assert response.status_code == 200 and calls[-1][2]["station_id"] == station
    assert calls[-1][0] is None and calls[-1][1] == "station_water_monitor"
    assert response.json()["data"]["history_complete"] is False
    count = len(calls)
    assert client.get(base + f"/stations/{uuid4()}/water-monitor").status_code == 404
    assert client.get(base + f"/units/{uuid4()}/water-monitor").status_code == 404
    assert client.post(base + f"/units/{unit}/water-monitor").status_code == 405
    assert len(calls) == count, "denied resource and unsupported writes never reach the reader"
