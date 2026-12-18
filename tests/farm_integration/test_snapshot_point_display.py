"""Snapshot display metadata is scoped and batched; source facts remain immutable."""
from contextlib import nullcontext
from copy import deepcopy
from types import SimpleNamespace
from uuid import UUID

import psycopg

from huahai_iot_admin.farm_read import FarmIotReader

ORG, BASE, UNIT, POINT, OTHER = (str(UUID(int=n)) for n in range(1, 6))


class Cursor:
    def __init__(self, one=None, rows=None):
        self.one, self.rows = one, rows

    def fetchone(self):
        return (self.one,)

    def fetchall(self):
        return self.rows or []


class DictCursor:
    """按列名取值的游标：这只探头没换过盒子，读数只有一段。"""

    def __init__(self, connection):
        self.connection = connection

    def execute(self, sql, params=None):
        if 'pond_map_member' in sql:
            return SimpleNamespace(fetchone=lambda: {'member': True})
        if 'sensor_channel_instances' in sql:
            return SimpleNamespace(fetchall=list)
        rows = self.connection.execute(sql, params).fetchone()[0]
        return SimpleNamespace(fetchone=lambda: {'rows': rows})


class Connection:
    def __init__(self, rows, names):
        self.rows, self.names, self.queries = rows, names, []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def transaction(self):
        return nullcontext()

    def cursor(self, **kwargs):
        return nullcontext(DictCursor(self))

    def execute(self, sql, params=None):
        self.queries.append((sql, params))
        if 'set_config' in sql:
            return Cursor()
        if 'runtime_metric_catalog' in sql:
            return Cursor([{'code': 41206, 'name': '溶解氧'}])
        if 'measurement_points' in sql:
            assert 'organization_id=%s' in sql and 'p.station_id=%s' in sql
            assert params[:2] == (ORG, BASE)
            return Cursor(rows=self.names)
        assert 'iot_unit_telemetry' in sql
        return Cursor(deepcopy(self.rows))


def row(point=POINT, name=None, asset='probe-a'):
    return {'point_id': point, 'point_name': name, 'asset_id': asset, 'channel_id': asset+'-do',
            'gateway_id': str(UUID(int=8)), 'config_revision': 4, 'binding_revision': 1,
            'observed_at': '2026-11-08T21:46:56.228Z', 'metric_code': 41206,
            'original': {'value_text': '5.0', 'source_type': 'TEST_GENERATOR', 'quality': 'SUSPECT'}}


def read(connection, kind='snapshot'):
    return FarmIotReader(lambda: connection)({'user_id': 'actor'}, ORG,
        {'organization_id': ORG, 'station_id': BASE, 'unit_id': UNIT}, kind,
        {'gateway_id': str(UUID(int=8)), 'channel_id': 'probe-a-do'} if kind == 'series' else {})


def test_missing_name_uses_same_authorized_point_once_for_two_probes_without_changing_facts():
    source = [row(), row(asset='probe-b')]
    before = deepcopy(source)
    connection = Connection(source, [(POINT, '塘底测点')])
    result = read(connection)
    assert [item['point_name'] for item in result['items']] == ['塘底测点', '塘底测点']
    queries = [(sql, args) for sql, args in connection.queries if 'measurement_points' in sql]
    assert len(queries) == 1 and queries[0][1][2] == [POINT]
    for item, original in zip(result['items'], source, strict=True):
        for key in ('point_id', 'asset_id', 'channel_id', 'gateway_id', 'observed_at',
                    'config_revision', 'binding_revision', 'original'):
            assert item[key] == original[key]
    assert source == before


def test_known_name_retained_and_missing_other_point_never_borrows_first_name():
    connection = Connection([row(name='原有名称'), row(point=OTHER, asset='probe-b')], [])
    result = read(connection)
    assert [item['point_name'] for item in result['items']] == ['原有名称', None]
    query = next(args for sql, args in connection.queries if 'measurement_points' in sql)
    assert query[2] == [OTHER]


def test_history_does_not_apply_current_name():
    connection = Connection([row()], [(POINT, '现在的新名称')])
    result = read(connection, 'series')
    assert result['items'][0]['point_name'] is None
    assert not any('measurement_points' in sql for sql, _ in connection.queries)


def test_display_metadata_denied_does_not_invalidate_authorized_sample():
    class Denied(Connection):
        def execute(self, sql, params=None):
            if 'measurement_points' in sql:
                raise psycopg.errors.InsufficientPrivilege('metadata denied')
            return super().execute(sql, params)

    result = read(Denied([row()], []))
    assert result['items'][0]['value'] == '5.0'
    assert result['items'][0]['point_name'] is None
    assert result['items'][0]['config_revision'] == 4
