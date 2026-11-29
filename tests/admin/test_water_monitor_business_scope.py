"""Live modules with a SQL-contract seam: 084 requires telemetry.read on the legacy gateway path."""
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from huahai_iot_admin.aeration_advice import DO_POINT, YONGXING_STATION
from huahai_iot_admin.models import SystemRole
from huahai_iot_admin.postgres_repository import PostgresAdminRepository
from huahai_iot_admin.screens_channels import ScreenChannelReader
from huahai_iot_admin.water_monitor import install_water_monitor_routes

# 11-21 现场换网关后的当前绑定（网关/通道/资产不再写死在生产代码里）。
DO_CHANNEL = "3466fb04-0000-4000-8000-000000000001"
DO_GATEWAY = "07ffd967-0000-4000-8000-000000000001"
DO_ASSET = "32ebaaf0-0000-4000-8000-000000000001"


@pytest.fixture
def chain():
    now = datetime(2026, 11, 11, 16, tzinfo=UTC)
    station = SimpleNamespace(station_id=YONGXING_STATION, organization_id=str(uuid4()), status='ACTIVE', source_type='DEVICE')
    context = {'managed': True, 'resolution_state': 'RESOLVED', 'is_current': True,
               'business_station_id': YONGXING_STATION, 'unit_id': str(uuid4()),
               'physical_asset_id': str(uuid4()), 'deployment_period_id': str(uuid4()),
               'installation_period_id': str(uuid4()), 'control_generation': 1}
    channel = {'gateway_id': DO_GATEWAY, 'channel_id': DO_CHANNEL, 'asset_id': DO_ASSET,
               'point_id': DO_POINT, 'metric_code': 41206, 'unit': 'mg/L',
               'config_revision': 15, 'binding_revision': 1, 'config_epoch': 1,
               'collection_provenance': context}
    sample = {**channel, 'source_type': 'DEVICE', 'quality': 'SUSPECT',
              'calibration_state': 'UNVERIFIED', 'value': 6.0,
              'observed_at_ms': int(now.timestamp()*1000)}
    saved = {'version': 0, 'state_version': 0, 'config': None, 'state': {'channels': {}, 'events': []}}
    trace = []
    state = {'deny_collection': False}

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params=()):
            if sql.startswith('SET LOCAL jit='):
                return SimpleNamespace(fetchone=lambda: (None,))
            if sql.startswith('SELECT iam.authorize_request('):
                self.action = params[1]
                self.station = str(params[3])
                return SimpleNamespace(fetchone=lambda: (True,))
            trace.append({'action': self.action, 'sql': sql, 'params': params, 'station': self.station})
            assert not any(name in sql for name in ('water_monitor_initialize', 'water_monitor_state(', 'water_monitor_configure'))
            if sql == 'SELECT admin_rpc.channel_telemetry(%s::uuid,%s,%s,%s,%s)':
                # Actual 084 delegates this entry to pond_channel_telemetry -> telemetry.read.
                if self.action != 'telemetry.read':
                    raise psycopg.errors.RaiseException('HUAI_REASON:ADMIN_TRANSACTION_CAPABILITY_REQUIRED')
                raise AssertionError('Managed advice must keep the explicit business-station read path')
            assert self.action == 'station.read'
            if sql == 'SELECT admin_rpc.screen_channels(%s::uuid)':
                value = [deepcopy(channel)]
            elif sql == 'SELECT admin_rpc.measurement_points(%s::uuid)':
                value = [{'point_id': DO_POINT, 'name': '真实绑定测点'}]
            elif sql == 'SELECT admin_rpc.water_monitor_read(%s::uuid)':
                value = deepcopy(saved)
            elif sql == 'SELECT admin_rpc.collection_monitor_history(%s::uuid)':
                value = {'items': [], 'has_more': False}
            elif sql == 'SELECT admin_rpc.collection_channel_observations(%s::uuid,%s::uuid,%s,%s,%s,%s)':
                assert self.station == YONGXING_STATION and params[:3] == (YONGXING_STATION, DO_GATEWAY, DO_CHANNEL)
                if state['deny_collection']:
                    raise psycopg.errors.RaiseException('HUAI_REASON:SCOPE_FORBIDDEN')
                value = [{**deepcopy(sample), 'observed_at_ms': sample['observed_at_ms']-i*60_000} for i in range(3 if params[3] is not None else 1)]
            else:
                raise AssertionError(sql)
            return SimpleNamespace(fetchone=lambda: (value,))

    class Repository(PostgresAdminRepository):
        def get_station(self, identifier):
            return station if identifier == station.station_id else None

        def get_organization(self, identifier):
            return SimpleNamespace(status='ACTIVE') if identifier == station.organization_id else None

        def get_gateway(self, identifier):
            return SimpleNamespace(gateway_id=DO_GATEWAY, station_id=YONGXING_STATION) if identifier == DO_GATEWAY else None

    repo = Repository(connect_factory=Connection)
    async def auth():
        repo._current_token_hash.set('f'*64)
        return SimpleNamespace(user=SimpleNamespace(user_id=str(uuid4()), roles={SystemRole.ORG_ADMIN}))

    app = FastAPI()
    install_water_monitor_routes(app, repo=repo, clock=lambda: now,
        authenticated_dependency=Depends(auth), write_dependency=Depends(auth),
        success=lambda request, value, status_code: JSONResponse(value, status_code=status_code),
        api_error=lambda status, reason, message: HTTPException(status, {'reason_code': reason, 'message': message}),
        can_access_station=lambda user, selected: selected.station_id == YONGXING_STATION,
        reader=ScreenChannelReader(repo))
    with TestClient(app) as client:
        yield client, saved, trace, state, channel, sample


@pytest.mark.parametrize('path', ['/api/iot/admin/v1/water-monitor', '/api/iot/admin/v1/screen-overview/water-monitor'])
def test_managed_advice_refresh_uses_station_capability_without_legacy_initialization(chain, path):
    client, saved, trace, _, _, _ = chain
    before = deepcopy(saved)
    for _ in range(2):
        response = client.get(path, params={'station_id': YONGXING_STATION})
        assert response.status_code == 200, response.text
        value = response.json()
        assert value['evaluation_mode'] == 'HISTORICAL_ONLY' and value['read_only'] is True
        assert value['current_evaluation_enabled'] is False and value['config'] is None
        assert value['aeration_advice']['control_enabled'] is False
    observations = [row for row in trace if 'collection_channel_observations' in row['sql']]
    assert len(observations) == 4 and all(row['action'] == 'station.read' for row in observations)
    assert any(row['params'][3] is not None for row in observations), '20-minute history must use the same station-bound path'
    assert not any('channel_telemetry(' in row['sql'] for row in trace)
    assert saved == before


def test_usable_saved_current_sample_still_binds_the_advice_history_request(chain):
    client, saved, trace, _, channel, _ = chain
    saved.update(config={'rules': [{'metric_code': 41206, 'binding': channel}]})
    response = client.get('/api/iot/admin/v1/water-monitor', params={'station_id': YONGXING_STATION})
    assert response.status_code == 200, response.text
    observations = [row for row in trace if 'collection_channel_observations' in row['sql']]
    assert len(observations) == 2 and observations[-1]['params'][3] is not None


def test_station_scope_rejection_is_not_replaced_with_empty_success(chain):
    client, _, _, state, _, _ = chain
    state['deny_collection'] = True
    response = client.get('/api/iot/admin/v1/water-monitor', params={'station_id': YONGXING_STATION})
    assert response.status_code == 403 and response.json()['detail']['reason_code'] == 'SCOPE_FORBIDDEN'
    assert 'aeration_advice' not in response.json()


def test_unknown_station_still_rejected_before_any_data_rpc(chain):
    client, _, trace, _, _, _ = chain
    response = client.get('/api/iot/admin/v1/water-monitor', params={'station_id': str(uuid4())})
    assert response.status_code == 404 and not trace
