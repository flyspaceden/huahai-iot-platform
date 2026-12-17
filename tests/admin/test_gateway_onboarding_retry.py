from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from huahai_iot_admin.gateway_onboarding import ROLES, OnboardingRepository, install_onboarding_routes
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.permission_routes import route_permission


@pytest.mark.parametrize('state',['40001','40P01'])
def test_rolled_back_transaction_replays_exact_request(state):
    cause=RuntimeError('disposable rollback');cause.sqlstate=state
    failure=MetadataRepositoryError(409,'SERIALIZATION_CONFLICT','retry');failure.__cause__=cause
    call=Mock(side_effect=[failure,{'phase':'PROVISIONING'}])
    repository=OnboardingRepository(SimpleNamespace(_protected_rpc=call))
    assert repository.call('gateway.update','gateway_onboarding_mutate(%s)',('same-key',),write=True)=={'phase':'PROVISIONING'}
    assert call.call_args_list[0]==call.call_args_list[1]


def test_business_denial_is_not_retried():
    cause=RuntimeError('business denial');cause.sqlstate='P0001'
    failure=MetadataRepositoryError(403,'MQTT_SOURCE_POLICY_FORBIDDEN','denied');failure.__cause__=cause
    call=Mock(side_effect=failure)
    with pytest.raises(MetadataRepositoryError):OnboardingRepository(SimpleNamespace(_protected_rpc=call)).call('gateway.update','function()',write=True)
    assert call.call_count==1


def test_restart_replays_the_same_key_and_never_retries_a_refusal():
    cause = RuntimeError('disposable rollback')
    cause.sqlstate = '40001'
    failure = MetadataRepositoryError(409, 'SERIALIZATION_CONFLICT', 'retry')
    failure.__cause__ = cause
    call = Mock(side_effect=[failure, {'phase': 'DRAFT', 'unit_id': 'unit'}])
    repository = OnboardingRepository(SimpleNamespace(_protected_rpc=call))
    assert repository.restart('old', 'unit', '盒子', '', 'same-key', 'trace')['initial_access'] is True
    assert call.call_args_list[0] == call.call_args_list[1]
    assert call.call_args.args[0] == 'gateway.create'  # 只要“加盒子”
    refused = MetadataRepositoryError(409, 'ONBOARDING_ALREADY_STARTED', '别人正在装')
    refused.__cause__ = RuntimeError('refused')
    call = Mock(side_effect=refused)
    with pytest.raises(MetadataRepositoryError):
        OnboardingRepository(SimpleNamespace(_protected_rpc=call)).restart('old', 'unit', '盒子', '', 'k', 't')
    assert call.call_count == 1


def restart_client(**fakes):
    calls = []

    class Repo:
        def is_login_throttled(self, key, now):
            return fakes.get('throttled', False)

        def record_login_failure(self, key, now, **limits):
            calls.append((key, limits))

        def _protected_rpc(self, action, statement, values=(), **_):
            calls.append((action, statement, values))
            if 'others' in statement:
                return [{'actor_name': '甲'}]
            if '_list' in statement:
                return []
            return {'unit_id': values[1]} if 'restart' in statement else {'state': 'NEW'}

    user = SimpleNamespace(user=SimpleNamespace(user_id='user-1', roles=ROLES))
    app = FastAPI()
    install_onboarding_routes(
        app, repository=OnboardingRepository(Repo()), delivery_client=None,
        authenticated_dependency=Depends(lambda: user),
        write_dependency=Depends(lambda: user), api_error=lambda s, c, m: HTTPException(s, c),
        success=lambda request, data, status_code=200: JSONResponse(data, status_code=status_code))
    return TestClient(app), calls


def test_restart_route_needs_initial_pond_and_idempotency_key():
    client, calls = restart_client()
    path, unit = f'/api/iot/admin/v1/gateway-onboardings/{uuid4()}/restart', str(uuid4())
    body, key = {'display_name': '东边盒子'}, {'Idempotency-Key': 'once'}
    good = {'initial': 'true', 'unit_id': unit}
    assert client.post(path, json=body, headers=key).status_code == 422
    assert client.post(path, params={'unit_id': unit}, json=body, headers=key).status_code == 422
    assert client.post(path, params=good, json=body).status_code == 428
    assert client.post(path, params=good, json={'display_name': ''}, headers=key).status_code == 422
    assert client.post(path, params=good, json=body | {'gateway_id': unit}, headers=key).status_code == 422
    assert calls == []
    assert client.post(path, params=good, json=body, headers=key).status_code == 201


def test_lookup_route_hashes_the_uid_and_is_rate_limited():
    client, calls = restart_client()
    path, unit = '/api/iot/admin/v1/gateway-onboardings/lookup', str(uuid4())
    body = {'uid': 'a1b2c3d4e5f6', 'model': 'ED1-V2'}
    assert client.post(path, params={'unit_id': unit}, json=body).status_code == 200
    assert calls[0][0] == 'gateway-lookup:user-1' and calls[0][1]['threshold'] == 30
    assert calls[1][0] == 'gateway.create' and body['uid'] not in str(calls[1])
    assert client.post(path, json=body).status_code == 422
    assert client.post(path, params={'unit_id': unit}, json=body | {'uid': 'x'}).status_code == 422
    blocked, calls = restart_client(throttled=True)
    assert blocked.post(path, params={'unit_id': unit}, json=body).status_code == 429
    assert calls == []


def test_others_are_only_listed_when_asked_for():
    client, calls = restart_client()
    query = {'station_id': str(uuid4()), 'unit_id': str(uuid4()), 'initial': 'true'}
    path = '/api/iot/admin/v1/gateway-onboardings'
    assert client.get(path, params=query).json() == []
    assert client.get(path, params=query | {'others': 'true'}).json() == [{'actor_name': '甲'}]


def test_restart_and_lookup_only_need_gateway_create():
    base = '/api/iot/admin/v1/gateway-onboardings/'
    for path, query in [(base + 'lookup', {}), (base + str(uuid4()) + '/restart', {'initial': 'true'})]:
        assert route_permission(path, 'POST', query=query).code == 'gateway:create'
