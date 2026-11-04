"""正常认证threadpool回到ASGI任务后仍把塘上下文传入业务worker。"""

from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
from test_phase5_corrections import NOW, ORIGIN, _client, _repo

from huahai_iot_admin import AdminSettings, create_admin_app
from huahai_iot_admin.pond_request_context import PondRequest, current_pond_request
from huahai_iot_admin.sensor_config_repository import SensorConfigurationRepository
from huahai_iot_admin.sensor_diagnostic_repository import AdminDiagnosticRepository


def test_normal_session_preserves_read_and_csrf_write_context_and_clears_failures(monkeypatch):
    repository = _repo()
    authenticated, write_headers = _client(repository, 'maker')
    repository._protected_rpc = lambda *args, **kwargs: None
    seen = []

    def get(self, gateway, unit):
        seen.append(('read', current_pond_request.get()))
        return {'binding_current': True, 'unit_id': unit}

    def create(self, gateway, job, *args):
        seen.append(('write', current_pond_request.get()))
        return {'request_id': job, 'status': 'PENDING'}

    monkeypatch.setattr(SensorConfigurationRepository, 'get', get)
    monkeypatch.setattr(AdminDiagnosticRepository, 'create', create)
    app = create_admin_app(repository=repository, settings=AdminSettings(
        allowed_origins=frozenset({ORIGIN}), sensor_config_enabled=True,
        sensor_diagnostic_enabled=True), now=lambda: NOW,
        farm_service=SimpleNamespace(repository=SimpleNamespace()))

    @app.get('/test-context-only')
    async def context_only():
        return {'has_pond_context': current_pond_request.get() is not None}

    with TestClient(app) as client:
        client.cookies.update(authenticated.cookies)
        unit, gateway, job = map(str, (uuid4(), uuid4(), uuid4()))
        prefix = '/api/iot/admin/v1/gateways/' + gateway
        assert client.get(prefix + '/configuration', params={'unit_id': unit}).status_code == 200
        read = seen[-1][1]
        assert read is not None and (read.user_id, read.unit_id, read.resource_id, read.resource_kind, read.gateway_id) == ('maker', unit, unit, 'UNIT', gateway)
        body = {'request_id': job, 'bus_id': 'rs485', 'address': 1, 'function': 3, 'start': 0, 'count': 1}
        assert client.post(prefix + '/diagnostic-reads', params={'unit_id': unit}, json=body,
                           headers=write_headers).status_code == 200
        write = seen[-1][1]
        assert seen[-1][0] == 'write' and write is not None
        assert (write.user_id, write.unit_id, write.resource_id, write.operation_id) == ('maker', unit, gateway, job)
        count = len(seen)
        assert client.post(prefix + '/diagnostic-reads', params={'unit_id': unit}, json=body,
                           headers={'Origin': ORIGIN}).status_code == 403
        client.cookies.clear()
        assert client.get(prefix + '/configuration', params={'unit_id': unit}).status_code == 401
        assert len(seen) == count
        stale = current_pond_request.set(PondRequest('old-user', unit, 'GATEWAY', gateway))
        try:
            assert client.get('/test-context-only').json()['has_pond_context'] is False
        finally:
            current_pond_request.reset(stale)
