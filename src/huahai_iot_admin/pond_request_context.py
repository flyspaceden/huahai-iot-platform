"""设备辅助操作的显式塘上下文；由认证入口设置，由原RPC事务核验。"""

from contextvars import ContextVar
from dataclasses import dataclass
from uuid import UUID

from .metadata_repository import MetadataRepositoryError


@dataclass(frozen=True)
class PondRequest:
    user_id: str
    unit_id: str
    resource_kind: str
    resource_id: str
    gateway_id: str | None = None
    created_operation_kind: str | None = None
    operation_id: str | None = None
    result_operation_kind: str | None = None
    related_operations: tuple[tuple[str, str], ...] = ()


current_pond_request: ContextVar[PondRequest | None] = ContextVar('current_pond_request', default=None)


def parse_pond_request(request, user_id):
    path = request.url.path.removeprefix('/api/iot/admin/v1/').split('/')
    body = getattr(request, '_json', None)
    body = body if isinstance(body, dict) else {}
    params = request.path_params
    query = request.query_params
    head = path[0] if path else ''
    gateway = params.get('gateway_id') or params.get('gateway_code')
    kind = identifier = created = operation_id = result_kind = None
    related = ()
    if head == 'gateways' and len(path) == 3 and path[2] == 'name':
        # 没装的盒子没有塘，可以不带；装着却没带的由改名函数拒绝。
        kind = 'UNIT' if 'unit_id' in query else None
    elif head == 'gateways' and gateway:
        # 这些RPC独立核验盒子的当前归属，无需先查原技术基地目录。
        if ('channel-calibrations' in path or len(path) == 2 and request.method == 'PATCH'
            or len(path) == 3 and path[2] in {'configuration', 'channel-telemetry', 'runtime-status'}
            or len(path) == 4 and path[2:] == ['configuration', 'preview']):
            kind = 'UNIT'
        else:
            kind, identifier = 'GATEWAY', gateway
        if 'diagnostic-reads' in path or 'address-changes' in path:
            job_kind = 'DIAGNOSTIC' if 'diagnostic-reads' in path else 'ADDRESS'
            if params.get('request_id'):
                kind, identifier = job_kind, params['request_id']
            elif request.method == 'POST':
                created, operation_id = job_kind, body.get('request_id')
            elif job_kind == 'ADDRESS':
                result_kind = 'ADDRESS'
            if 'reconcile' in path:
                related = tuple(('DIAGNOSTIC', str(body[key])) for key in ('old_probe_id', 'new_probe_id') if body.get(key))
    elif head == 'gateways' and len(path) == 1:
        kind = 'UNIT'
    elif head in {'sensor-initializations', 'sensor-initialization-options'}:
        # 历史本人任务读取只验原塘；RPC自己核owner/当前归属，不能被新塘盒子目录反挡。
        kind = 'UNIT'
    elif head == 'sensors':
        sensor = params.get('sensor_id') or params.get('sensor_code')
        kind, identifier = ('SENSOR', sensor) if sensor else ('UNIT', None)
    elif head == 'gateway-install-bundles' and query.get('initial') == 'true':
        kind, identifier = 'INITIAL_ONBOARDING', query.get('session_id')
        if not identifier:
            raise MetadataRepositoryError(422, 'ONBOARDING_SESSION_REQUIRED', '请先创建盒子的首次接入记录。')
    elif head == 'gateway-onboardings' and request.method == 'POST' and (
            path[1:] == ['station-place'] or len(path) == 1 and body.get('place') == 'STATION'):
        kind = None  # 直接装在基地上，没有塘；能不能装由数据库函数按整个基地核
    elif head == 'gateway-onboardings':
        if params.get('session_id'):
            kind, identifier = ('INITIAL_ONBOARDING' if query.get('initial') == 'true' and request.method == 'GET' else 'ONBOARDING'), params['session_id']
        elif request.method == 'POST' and body.get('gateway_id'):
            kind, identifier = 'GATEWAY', body['gateway_id']
            gateway = body['gateway_id']
        else:
            kind = 'UNIT'
    elif head == 'mqtt':
        if params.get('request_id'):
            kind, identifier = 'MQTT_REQUEST', params['request_id']
        elif params.get('station_id'):
            kind, identifier = 'STATION', params['station_id']
        elif request.method == 'POST' and body.get('gateway_id'):
            kind, identifier = 'GATEWAY', body['gateway_id']
            gateway, created = body['gateway_id'], 'MQTT_REQUEST'
    elif head == 'gateway-app-deployments':
        if params.get('deployment_id'):
            kind, identifier = 'APP_DEPLOYMENT', params['deployment_id']
            if request.method == 'POST' and path[-1] == 'rollback':
                created = 'APP_DEPLOYMENT'
        elif body.get('gateway_id'):
            kind, identifier = 'GATEWAY', body['gateway_id']
            gateway, created = body['gateway_id'], 'APP_DEPLOYMENT'
    if kind is None:
        return None
    raw = query.get('unit_id') or body.get('unit_id')
    try:
        unit_id = str(UUID(str(raw)))
        if query.get('unit_id') and body.get('unit_id') and str(UUID(str(body['unit_id']))) != unit_id:
            raise MetadataRepositoryError(422, 'POND_CONTEXT_CONFLICT', '塘口或地块上下文不一致，请重新选择。')
    except (ValueError, TypeError, AttributeError) as error:
        raise MetadataRepositoryError(422, 'POND_REQUIRED', '请先选择塘口或地块。') from error
    return PondRequest(str(user_id), unit_id, str(kind), str(identifier or unit_id), str(gateway) if gateway else None,
                       created, str(operation_id) if operation_id else None, result_kind, related)
