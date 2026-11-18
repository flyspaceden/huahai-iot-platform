"""Base-shared observed preview; no database or external provider."""
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from psycopg.errors import InsufficientPrivilege, QueryCanceled, RaiseException
from psycopg.pq import DiagnosticField

from huahai_iot.metric_catalog import current_snapshot
from huahai_iot_farm import alert_rule_center, alert_weather, alert_weather_observed as w
from huahai_iot_farm.repository import FarmError

ORG, STATION, UNIT, POINT, OTHER = map(str, (uuid4() for _ in range(5)))


class Tx:
    org = ORG
    connection = SimpleNamespace(transaction=nullcontext)

    def __init__(self, allowed=True):
        self.allowed = allowed
        self.calls = []

    def require(self, permission):
        assert permission == 'iot.weather.read'

    def scope_sql(self, kind, alias):
        assert kind == 'unit' and alias == 'u'
        return 'u.unit_id=%s', [UNIT]

    def one(self, sql, args):
        assert 'u.organization_id=%s' in sql and 'u.station_id=%s' in sql and 'u.unit_id=%s' in sql
        assert args == (ORG, STATION, UNIT)
        return {'unit_id': UNIT} if self.allowed else None


def options(codes):
    return [{'point_id': POINT, 'name': '基地环境站', 'metric_codes': codes}]


def row(code, value, at, **changes):
    return {'point_id': POINT, 'metric_code': code, 'value_text': value, 'observed_at': at.isoformat(), 'quality': 'GOOD', 'calibration_state': 'NOT_APPLICABLE', 'metric_binding': current_snapshot().get(code).freeze(), **changes}


def test_preview_includes_every_governed_metric_and_keeps_zero(monkeypatch):
    codes = [row['code'] for row in current_snapshot().metric_options('WEATHER_OBSERVED')]
    now = datetime.now(UTC) - timedelta(seconds=1)
    template = [row(code, '0', now) for code in codes]
    rows = [(at, {**item, 'observed_at': at.isoformat()})
            for index in range(241) for item in template
            for at in [now - timedelta(seconds=index * 30)]]
    assert len(rows) > 2000  # ordinary history: nine metrics, every 30s, for two hours
    def read(tx, station, unit, first, last):
        assert station == STATION and unit == UNIT and last - first == timedelta(minutes=15)
        recent = [item for at, item in rows if first <= at <= last]
        assert 0 < len(recent) <= 270
        return {'items': recent[:2000], 'has_more': len(recent) > 2000}
    monkeypatch.setattr(w, 'observed_inputs', read)
    result = w.latest_saved(Tx(), STATION, options(codes), [POINT])
    assert {x['metric_code'] for x in result} == set(codes)
    assert all(x['value'] == '0' and x['unit'] for x in result)
    assert {41101, 41102, 41103, 41104, 41117} <= set(codes)


def test_latest_bad_quality_is_missing_not_older_healthy_fallback_and_absent_metric_remains_visible(monkeypatch):
    now = datetime.now(UTC) - timedelta(seconds=1)
    rows = [row(41101, '20', now - timedelta(seconds=10)), row(41101, '99', now, quality='SUSPECT'), row(41103, '1000', now, point_id=OTHER)]
    monkeypatch.setattr(w, 'observed_inputs', lambda *args: {'items': rows, 'has_more': False})
    result = w.latest_saved(Tx(), STATION, options([41101, 41103, 41206]), [POINT])
    assert len(result) == 2 and all(x['value'] is None for x in result)
    assert result[0]['raw_value'] == '99' and result[0]['quality'] == 'SUSPECT'
    assert result[1]['observed_at'] is None


def test_no_authorized_pond_never_reads_base_values(monkeypatch):
    monkeypatch.setattr(w, 'observed_inputs', lambda *args: pytest.fail('No authorized pond'))
    assert w.latest_saved(Tx(False), STATION, options([41101]), [POINT]) == []


def configured_sources():
    return {'version': 7, 'permissions': {'can_read_weather': True, 'can_configure': True},
            'point_options': options([41101]), 'forecast': {'state': 'CONFIGURED', 'provider': 'TENCENT_LOCATION'},
            'observed': {'state': 'CONFIGURED', 'point_ids': [POINT], 'items': []}}


def test_sustained_multichannel_overflow_only_disables_preview(monkeypatch):
    now = datetime.now(UTC) - timedelta(seconds=1)
    sample = row(41101, '20', now)
    rows = [(at, {**sample, 'observed_at': at.isoformat(), 'channel_id': f'channel-{channel}'})
            for tick in range(135) for channel in range(16) for at in [now - timedelta(seconds=tick)]]
    def read(tx, station, unit, first, last):
        recent = [item for at, item in rows if first <= at <= last]
        assert len(recent) > 2000
        return {'items': recent[:2000], 'has_more': True}
    metadata = configured_sources()
    metadata['observed']['items'] = [{'value': 'old'}]
    monkeypatch.setattr(alert_weather, 'sources', lambda *args: metadata)
    monkeypatch.setattr(w, 'observed_inputs', read)
    result = alert_rule_center.weather_sources(Tx(), STATION)
    assert result['observed']['items'] == []
    assert result['observed']['preview_window_minutes'] == 15
    assert '超过' in result['observed']['preview_error']
    assert result['version'] == 7 and result['permissions']['can_configure'] is True
    assert result['point_options'] == options([41101]) and result['forecast']['provider'] == 'TENCENT_LOCATION'


def test_preview_sql_dependency_failure_keeps_source_metadata(monkeypatch):
    def unavailable(*args):
        raise QueryCanceled('private SQL diagnostic')
    monkeypatch.setattr(alert_weather, 'sources', lambda *args: configured_sources())
    monkeypatch.setattr(w, 'observed_inputs', unavailable)
    result = alert_rule_center.weather_sources(Tx(), STATION)
    assert result['observed']['items'] == []
    assert '暂不可读' in result['observed']['preview_error']
    assert 'private SQL diagnostic' not in result['observed']['preview_error']
    assert result['version'] == 7 and result['forecast']['state'] == 'CONFIGURED'


def test_preview_does_not_swallow_authorization_loss(monkeypatch):
    def denied(*args):
        raise FarmError('SCOPE_FORBIDDEN', '授权已撤销', 403)
    monkeypatch.setattr(alert_weather, 'sources', lambda *args: configured_sources())
    monkeypatch.setattr(w, 'observed_inputs', denied)
    with pytest.raises(FarmError) as error:
        alert_rule_center.weather_sources(Tx(), STATION)
    assert error.value.status == 403


def test_configuration_only_weather_source_does_not_read_values(monkeypatch):
    value = {'permissions': {'can_read_weather': False}, 'observed': {'point_ids': [POINT], 'items': []}}
    monkeypatch.setattr(alert_weather, 'sources', lambda *args: value)
    monkeypatch.setattr(w, 'latest_saved', lambda *args: pytest.fail('Configuration-only permission'))
    assert alert_rule_center.weather_sources(Tx(), STATION)['observed']['items'] == []


def test_multiple_channels_are_not_collapsed_and_equal_time_conflict_is_not_good(monkeypatch):
    now = datetime.now(UTC) - timedelta(seconds=1)
    rows = [row(41101, '20', now, channel_id='air-a'), row(41101, '21', now, channel_id='air-b'), row(41101, '22', now, channel_id='air-a')]
    monkeypatch.setattr(w, 'observed_inputs', lambda *args: {'items': rows, 'has_more': False})
    result = w.latest_saved(Tx(), STATION, options([41101]), [POINT])
    assert len(result) == 2
    assert next(x for x in result if x['channel_id'] == 'air-a')['value'] is None
    assert next(x for x in result if x['channel_id'] == 'air-b')['value'] == '21'


@pytest.mark.parametrize(('fault', 'status', 'reason'), [
    (RaiseException('scope denied', info={DiagnosticField.MESSAGE_PRIMARY: b'HUAI_REASON:RESOURCE_NOT_FOUND'}), 404, 'RESOURCE_NOT_FOUND'),
    (InsufficientPrivilege('permission denied'), 403, 'SCOPE_FORBIDDEN'),
])
def test_preview_sql_authorization_errors_never_return_source_metadata(monkeypatch, fault, status, reason):
    def denied(*args):
        raise fault
    monkeypatch.setattr(alert_weather, 'sources', lambda *args: configured_sources())
    monkeypatch.setattr(w, 'observed_inputs', denied)
    with pytest.raises(FarmError) as error:
        alert_rule_center.weather_sources(Tx(), STATION)
    assert error.value.status == status and error.value.code == reason
