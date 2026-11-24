"""正常session/CSRF/功能服务的新增与修改分离；SQL动作矩阵另由专库测试。"""

from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
from test_phase5_corrections import NOW, ORIGIN, _client, _repo

from huahai_iot_admin import AdminSettings, SystemRole, create_admin_app
from huahai_iot_admin.function_permissions import FunctionPermissionService, MemoryFunctionPermissionStore
from huahai_iot_admin.gateway_onboarding import OnboardingRepository
from huahai_iot_admin.permission_context import current_function_context
from huahai_iot_admin.sensor_workspace_api import SensorWorkspaceRepository


def test_normal_session_create_only_update_only_and_legacy_deny(monkeypatch):
    repository = _repo()
    repository._users['maker'] = replace(repository.get_user('maker'), roles=frozenset({SystemRole.STATION_OPERATOR}))
    original, headers = _client(repository, 'maker')
    repository._protected_rpc = lambda *args, **kwargs: None
    store = MemoryFunctionPermissionStore()
    functions = FunctionPermissionService(repository, store, lambda: NOW)
    calls = []

    def created(self, *args):
        calls.append(('create', current_function_context.get().code))
        return {'phase': 'DRAFT', 'gateway_id': str(uuid4())}

    def restarted(self, *args):
        calls.append(('update', current_function_context.get().code))
        return {'phase': 'DRAFT'}

    def point(self, station, name, unit=None):
        calls.append(('point', current_function_context.get().code))
        return {'point_id': str(uuid4()), 'name': name}

    monkeypatch.setattr(OnboardingRepository, 'create_for_pond', created)
    monkeypatch.setattr(OnboardingRepository, 'begin_for_pond', restarted)
    monkeypatch.setattr(SensorWorkspaceRepository, 'create_point', point)
    app = create_admin_app(repository=repository, settings=AdminSettings(
        allowed_origins=frozenset({ORIGIN}), gateway_onboarding_enabled=True, sensor_config_enabled=True),
        now=lambda: NOW, farm_service=SimpleNamespace(repository=SimpleNamespace()),
        function_permission_service=functions)
    station, unit, gateway = map(str, (uuid4(), uuid4(), uuid4()))

    def grants(values):
        store.values[('maker', 'org-a')] = {'user_id': 'maker', 'organization_id': 'org-a',
            'version': 1, 'surface_mode': 'BACKEND_AND_SCREEN',
            'grants': [{'permission_code': code, 'allowed': allowed} for code, allowed in values.items()]}

    with TestClient(app) as client:
        client.cookies.update(original.cookies)
        h = {**headers, 'Idempotency-Key': 'normal-creation-contract'}
        create_body = {'station_id': station, 'unit_id': unit, 'name': '本地权限验收盒子'}
        retry_body = {'gateway_id': gateway, 'unit_id': unit, 'name': '本地权限验收盒子'}
        point_body = {'station_id': station, 'unit_id': unit, 'name': '表层测点'}
        grants({'gateway:create': True, 'gateway:update': False, 'sensor:create': True, 'sensor:update': False})
        assert client.post('/api/iot/admin/v1/gateway-onboardings', json=create_body, headers=h).status_code == 201
        assert client.post('/api/iot/admin/v1/gateway-onboardings', json=retry_body, headers=h).status_code == 403
        assert client.post('/api/iot/admin/v1/measurement-points', json=point_body, headers=h).status_code == 200
        assert calls == [('create', 'gateway:create'), ('point', 'sensor:create')]
        grants({'gateway:create': False, 'gateway:update': True, 'sensor:create': False, 'sensor:update': True})
        assert client.post('/api/iot/admin/v1/gateway-onboardings', json=create_body, headers=h).status_code == 403
        assert client.post('/api/iot/admin/v1/gateway-onboardings', json=retry_body, headers=h).status_code == 201
        assert client.post('/api/iot/admin/v1/measurement-points', json=point_body, headers=h).status_code == 403
        assert calls[-1] == ('update', 'gateway:update')
        count = len(calls)
        grants({'gateway:update': False, 'sensor:update': False})
        assert client.post('/api/iot/admin/v1/gateway-onboardings', json=create_body, headers=h).status_code == 403
        assert client.post('/api/iot/admin/v1/measurement-points', json=point_body, headers=h).status_code == 403
        assert len(calls) == count


def test_company_super_admin_appointment_passes_onboarding_role_gate(monkeypatch):
    """公司超级管理员（任命、影子账号底角色 VIEWER、无显式授权行）在电脑上也能加盒子；普通只看成员仍拒。"""
    repository = _repo()
    repository._users['maker'] = replace(repository.get_user('maker'), roles=frozenset({SystemRole.VIEWER}))
    original, headers = _client(repository, 'maker')
    repository._protected_rpc = lambda *args, **kwargs: None
    store = MemoryFunctionPermissionStore(owners={('maker', 'org-a')})
    functions = FunctionPermissionService(repository, store, lambda: NOW)
    calls = []

    def created(self, *args):
        calls.append(current_function_context.get().code)
        return {'phase': 'DRAFT', 'gateway_id': str(uuid4())}

    monkeypatch.setattr(OnboardingRepository, 'create_for_pond', created)
    app = create_admin_app(repository=repository, settings=AdminSettings(
        allowed_origins=frozenset({ORIGIN}), gateway_onboarding_enabled=True),
        now=lambda: NOW, farm_service=SimpleNamespace(repository=SimpleNamespace()),
        function_permission_service=functions)
    body = {'station_id': str(uuid4()), 'unit_id': str(uuid4()), 'name': '超管加盒子'}
    with TestClient(app) as client:
        client.cookies.update(original.cookies)
        h = {**headers, 'Idempotency-Key': 'owner-onboarding-gate'}
        response = client.post('/api/iot/admin/v1/gateway-onboardings', json=body, headers=h)
        assert response.status_code == 201, response.text
        assert calls == ['gateway:create']
        store.owners.pop(('maker', 'org-a'))
        response = client.post('/api/iot/admin/v1/gateway-onboardings', json=body, headers=h)
        assert response.status_code == 403
        assert calls == ['gateway:create']
