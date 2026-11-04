"""辅助入口只接受显式塘，所有核验与原RPC/操作归属共用原事务。"""

from uuid import uuid4

import pytest
from starlette.requests import Request

from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.permission_context import current_function_context
from huahai_iot_admin.pond_request_context import PondRequest, current_pond_request, parse_pond_request
from huahai_iot_admin.postgres_repository import PostgresPhase2Repository


def request(path, params=None, body=None, unit=None, method='GET'):
    req = Request({'type': 'http', 'scheme': 'http', 'server': ('localhost', 80), 'method': method,
                   'path': '/api/iot/admin/v1/' + path, 'path_params': params or {},
                   'query_string': (('unit_id=' + unit).encode() if unit else b''), 'headers': []})
    if body is not None:
        req._json = body
    return req


@pytest.mark.parametrize('suffix', ['diagnostic-reads', 'address-changes', 'application-state', 'configuration', 'runtime-status', 'channel-telemetry'])
def test_gateway_auxiliary_entries_require_explicit_unit(suffix):
    gateway = str(uuid4())
    req = request(f'gateways/{gateway}/{suffix}', {'gateway_id': gateway})
    with pytest.raises(MetadataRepositoryError) as failure:
        parse_pond_request(req, str(uuid4()))
    assert failure.value.reason_code == 'POND_REQUIRED'


def test_strict_post_bodies_can_keep_unit_in_query_and_mismatches_are_rejected():
    gateway, unit, job = map(str, (uuid4(), uuid4(), uuid4()))
    req = request(f'gateways/{gateway}/diagnostic-reads', {'gateway_id': gateway},
                  {'request_id': job}, unit, 'POST')
    context = parse_pond_request(req, str(uuid4()))
    assert (context.unit_id, context.resource_id, context.created_operation_kind, context.operation_id) == (unit, gateway, 'DIAGNOSTIC', job)
    req._json['unit_id'] = str(uuid4())
    with pytest.raises(MetadataRepositoryError) as failure:
        parse_pond_request(req, str(uuid4()))
    assert failure.value.reason_code == 'POND_CONTEXT_CONFLICT'


def test_mqtt_and_upgrade_identifiers_are_not_treated_as_gateway_ids():
    unit, identifier = str(uuid4()), str(uuid4())
    mqtt = parse_pond_request(request(f'mqtt/requests/{identifier}/review', {'request_id': identifier}, unit=unit, method='POST'), str(uuid4()))
    assert mqtt.resource_kind == 'MQTT_REQUEST' and mqtt.resource_id == identifier
    rollback = parse_pond_request(request(f'gateway-app-deployments/{identifier}/rollback', {'deployment_id': identifier}, unit=unit, method='POST'), str(uuid4()))
    assert rollback.resource_kind == rollback.created_operation_kind == 'APP_DEPLOYMENT'


def test_company_template_libraries_and_farm_routes_are_not_given_device_context():
    for path in ['sensor-model-templates', 'sensor-documents', 'gateway-app-releases', 'screens/stations/x/ponds']:
        assert parse_pond_request(request(path), str(uuid4())) is None


@pytest.mark.parametrize('path,params,kind,identity', [
    ('gateways/BOX-A', {'gateway_code': 'BOX-A'}, 'GATEWAY', 'BOX-A'),
    ('gateways/BOX-A/quarantine', {'gateway_code': 'BOX-A'}, 'GATEWAY', 'BOX-A'),
    ('sensors/PROBE-A/calibrations', {'sensor_code': 'PROBE-A'}, 'SENSOR', 'PROBE-A'),
    ('sensors/PROBE-A/transition', {'sensor_code': 'PROBE-A'}, 'SENSOR', 'PROBE-A'),
    ('gateways', {}, 'UNIT', None), ('sensors', {}, 'UNIT', None),
])
def test_legacy_code_and_collection_entries_are_bound_to_the_selected_unit(path, params, kind, identity):
    with pytest.raises(MetadataRepositoryError):
        parse_pond_request(request(path, params), str(uuid4()))
    unit = str(uuid4())
    value = parse_pond_request(request(path, params, unit=unit), str(uuid4()))
    assert (value.resource_kind, value.resource_id, value.unit_id) == (kind, identity or unit, unit)


class Connection:
    def __init__(self, gateway, operation, fail_guard=False, fail_record=False):
        self.gateway, self.operation = gateway, operation
        self.fail_guard, self.fail_record = fail_guard, fail_record
        self.calls = []
        self.failed = False

    def __enter__(self):
        return self

    def __exit__(self, kind, value, trace):
        self.failed = kind is not None

    def execute(self, sql, values=()):
        self.calls.append((sql, values))
        if 'pond_request_guard' in sql:
            if self.fail_guard:
                raise MetadataRepositoryError(404, 'RESOURCE_NOT_FOUND', 'scope')
            result = {'gateway_id': self.gateway}
        elif sql == 'SELECT original_device_write()':
            result = {'request_id': self.operation}
        elif 'pond_record_operation' in sql and self.fail_record:
            raise MetadataRepositoryError(409, 'IDEMPOTENCY_CONFLICT', 'different unit')
        else:
            result = None
        return type('Row', (), {'fetchone': lambda _: (result,)})()


def invoke(connection):
    repository = PostgresPhase2Repository(connect_factory=lambda: connection)
    repository.bind_session_context('fake-local-test-token-hash')
    context = PondRequest(str(uuid4()), str(uuid4()), 'GATEWAY', connection.gateway,
                          connection.gateway, 'DIAGNOSTIC', connection.operation)
    marker = current_pond_request.set(context)
    normal = current_function_context.set(None)
    try:
        return repository._protected_rpc('sensor.create', 'SELECT original_device_write()', write=True)
    finally:
        current_pond_request.reset(marker)
        current_function_context.reset(normal)


def test_scope_guard_and_operation_binding_surround_the_original_write_in_one_transaction():
    connection = Connection(str(uuid4()), str(uuid4()))
    assert invoke(connection)['request_id'] == connection.operation
    statements = [call[0] for call in connection.calls]
    assert statements[0] == 'SET TRANSACTION ISOLATION LEVEL SERIALIZABLE'
    guard = next(i for i, sql in enumerate(statements) if 'pond_request_guard' in sql)
    original = statements.index('SELECT original_device_write()')
    recorded = next(i for i, sql in enumerate(statements) if 'pond_record_operation' in sql)
    assert guard < original < recorded and not connection.failed


def test_scope_denial_prevents_original_write_and_binding_failure_aborts_the_same_transaction():
    denied = Connection(str(uuid4()), str(uuid4()), fail_guard=True)
    with pytest.raises(MetadataRepositoryError):
        invoke(denied)
    assert denied.failed and not any(sql == 'SELECT original_device_write()' for sql, _ in denied.calls)
    failed = Connection(str(uuid4()), str(uuid4()), fail_record=True)
    with pytest.raises(MetadataRepositoryError):
        invoke(failed)
    assert failed.failed and any(sql == 'SELECT original_device_write()' for sql, _ in failed.calls)


def test_internal_permission_summary_is_not_bound_to_the_device_company():
    connection = Connection(str(uuid4()), str(uuid4()))
    repository = PostgresPhase2Repository(connect_factory=lambda: connection)
    repository.bind_session_context('fake-local-test-token-hash')
    marker = current_pond_request.set(PondRequest(str(uuid4()), str(uuid4()), 'GATEWAY', connection.gateway))
    normal = current_function_context.set(None)
    try:
        repository._protected_rpc('function.permissions.self', 'SELECT self_permissions_for_another_company()')
    finally:
        current_pond_request.reset(marker)
        current_function_context.reset(normal)
    assert not any('pond_request_guard' in sql for sql, _ in connection.calls)


def test_initial_session_and_bundle_reads_keep_explicit_original_pond_context():
    unit, session = str(uuid4()), str(uuid4())
    req = request('gateway-onboardings/' + session, {'session_id': session}, unit=unit)
    req.scope['query_string'] += b'&initial=true'
    parsed = parse_pond_request(req, str(uuid4()))
    assert (parsed.resource_kind, parsed.resource_id, parsed.unit_id) == ('INITIAL_ONBOARDING', session, unit)
    req = request('gateway-install-bundles', unit=unit)
    req.scope['query_string'] += ('&initial=true&session_id=' + session).encode()
    parsed = parse_pond_request(req, str(uuid4()))
    assert (parsed.resource_kind, parsed.resource_id) == ('INITIAL_ONBOARDING', session)
    req = request('gateway-onboardings/' + session + '/probe', {'session_id': session}, unit=unit, method='POST')
    req.scope['query_string'] += b'&initial=true'
    assert parse_pond_request(req, str(uuid4())).resource_kind == 'ONBOARDING'


@pytest.mark.parametrize('suffix,method', [
    ('configuration','GET'), ('configuration','POST'), ('configuration/preview','POST'),
    ('runtime-status','GET'), ('channel-telemetry','GET'),
])
def test_specialized_pond_reads_and_configuration_check_unit_before_gateway_proof(suffix, method):
    gateway, unit = str(uuid4()), str(uuid4())
    selected = request('gateways/' + gateway + '/' + suffix, {'gateway_id': gateway}, unit=unit, method=method)
    result = parse_pond_request(selected, str(uuid4()))
    assert (result.resource_kind, result.resource_id, result.gateway_id) == ('UNIT', unit, gateway)
    diagnostic = request('gateways/' + gateway + '/diagnostic-reads', {'gateway_id': gateway}, unit=unit)
    other = parse_pond_request(diagnostic, str(uuid4()))
    assert (other.resource_kind, other.resource_id) == ('GATEWAY', gateway)


def test_gateway_serial_patch_uses_current_unit_without_changing_advanced_operations():
    unit, gateway, actor = str(uuid4()), 'GW-1', str(uuid4())
    def parse(suffix, method):
        return parse_pond_request(
            request('gateways/' + gateway + suffix, {'gateway_code': gateway}, unit=unit, method=method),
            actor,
        )

    serial = parse('', 'PATCH')
    assert (serial.resource_kind, serial.resource_id) == ('UNIT', unit)
    assert parse('', 'GET').resource_kind == 'GATEWAY'
    assert parse('/quarantine', 'POST').resource_kind == 'GATEWAY'
