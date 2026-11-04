"""塘上下文契约；SQL事务及范围交集另由专库集成验收。"""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from huahai_iot_admin.gateway_onboarding import install_onboarding_routes
from huahai_iot_admin.models import SystemRole
from huahai_iot_admin.pond_context import PondContextRepository, install_pond_context_routes
from huahai_iot_admin.sensor_config_api import install_sensor_config_routes
from huahai_iot_admin.sensor_workspace_api import install_sensor_workspace_routes


def harness(installer, repository, **extra):
    app = FastAPI()

    def auth(request: Request):
        if request.headers.get("Authorization") != "local":
            raise HTTPException(401)
        return SimpleNamespace(user=SimpleNamespace(roles={SystemRole.STATION_OPERATOR}))

    def write(request: Request):
        user = auth(request)
        if request.headers.get("X-CSRF-Token") != "csrf":
            raise HTTPException(403)
        return user

    options = dict(repository=repository, authenticated_dependency=Depends(auth),
                   api_error=lambda status, code, message: HTTPException(status, code),
                   success=lambda request, value, status_code=200: JSONResponse(value, status_code=status_code))
    if installer is not install_pond_context_routes:
        options.update(write_dependency=Depends(write), require_pond_context=True)
    installer(app, **options, **extra)
    return TestClient(app)


HEADERS = {"Authorization": "local", "X-CSRF-Token": "csrf", "Idempotency-Key": "new-pond-request"}


def test_onboarding_requires_unit_and_sends_it_inside_the_create_operation():
    calls = []
    repo = SimpleNamespace(create_for_pond=lambda *args: calls.append(args) or {"phase": "DRAFT"})
    client = harness(install_onboarding_routes, repo, delivery_client=None)
    station, unit = str(uuid4()), str(uuid4())
    body = {"station_id": station, "name": "塘口盒子"}
    assert client.post('/api/iot/admin/v1/gateway-onboardings', json=body, headers=HEADERS).status_code == 422
    assert not calls
    result = client.post('/api/iot/admin/v1/gateway-onboardings', json=body | {"unit_id": unit}, headers=HEADERS)
    assert result.status_code == 201 and calls[0][:2] == (station, unit)


def test_onboarding_listing_requires_unit_without_reading_all_station_sessions():
    calls = []
    repo = SimpleNamespace(list_for_pond=lambda *args: calls.append(args) or [])
    client = harness(install_onboarding_routes, repo, delivery_client=None)
    station, unit = str(uuid4()), str(uuid4())
    path = '/api/iot/admin/v1/gateway-onboardings'
    assert client.get(path, params={"station_id": station}, headers=HEADERS).status_code == 422
    assert not calls
    assert client.get(path, params={"station_id": station, "unit_id": unit}, headers=HEADERS).status_code == 200
    assert calls == [(station, unit)]


def test_configuration_get_requires_unit_and_preserves_valid_uuid_strings():
    calls = []
    repo = SimpleNamespace(get=lambda *args: calls.append(args) or {"binding_current": True})
    client = harness(install_sensor_config_routes, repo)
    gateway, unit = str(uuid4()), str(uuid4())
    path = f'/api/iot/admin/v1/gateways/{gateway}/configuration'
    assert client.get(path, headers=HEADERS).status_code == 422
    assert not calls
    assert client.get(path, params={"unit_id": unit}, headers=HEADERS).status_code == 200
    assert calls == [(gateway, unit)]


def test_configuration_save_passes_unit_in_the_same_operation_and_keeps_csrf():
    from test_sensor_config_api import body

    calls = []
    repo = SimpleNamespace(save=lambda *args: calls.append(args) or {"revision": 1})
    validated = []
    client = harness(install_sensor_config_routes, repo, published_template_validator=lambda *args: validated.append(args) or True)
    gateway, unit = str(uuid4()), str(uuid4())
    path = f'/api/iot/admin/v1/gateways/{gateway}/configuration'
    assert client.post(path, json=body(), headers=HEADERS).status_code == 422
    assert not calls
    headers = {key: value for key, value in HEADERS.items() if key != 'X-CSRF-Token'}
    assert client.post(path, json=body(unit_id=unit), headers=headers).status_code == 403
    assert client.post(path, json=body(unit_id=unit), headers=HEADERS).status_code == 200
    assert calls[0][0] == gateway and calls[0][-1] == unit
    assert len(validated) == 1 and validated[0][1:] == (gateway, unit)


@pytest.mark.parametrize('suffix', ['measurement-points', 'gateways/{gateway}/runtime-status', 'gateways/{gateway}/channel-telemetry'])
def test_sensor_read_entries_do_not_fall_back_to_station_scope(suffix):
    client = harness(install_sensor_workspace_routes, SimpleNamespace())
    path = '/api/iot/admin/v1/' + suffix.format(gateway=uuid4())
    assert client.get(path, params={"station_id": str(uuid4())}, headers=HEADERS).status_code == 422


def test_pond_options_reject_unknown_operations_and_require_authentication():
    repo = SimpleNamespace(options=lambda *args: {"items": []})
    client = harness(install_pond_context_routes, repo)
    params = {"station_id": str(uuid4())}
    assert client.get('/api/iot/admin/v1/ponds', params=params).status_code == 401
    assert client.get('/api/iot/admin/v1/ponds', params=params | {"operation": "control"}, headers=HEADERS).status_code == 422


def test_repository_binds_each_option_query_to_the_requested_feature():
    calls = []
    repo = PondContextRepository(SimpleNamespace(_protected_rpc=lambda *args, **kwargs: calls.append((args, kwargs))))
    station = str(uuid4())
    for operation, action in [('gateways', 'gateway.read'), ('sensors', 'sensor.read'), ('telemetry', 'telemetry.read')]:
        repo.options(station, operation)
        assert calls[-1][0][0] == action
        assert calls[-1][0][2] == (station, action)
        assert not calls[-1][1].get('station_id')
