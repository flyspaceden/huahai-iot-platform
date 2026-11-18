"""主任务交付克隆的照片真实API验收；只在显式target.json对应42369运行。"""
import hashlib
import io
import json
import os
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from psycopg.conninfo import conninfo_to_dict

from huahai_iot_farm import create_farm_app


def data(response, status=200):
    assert response.status_code == status, response.text
    return response.json()['data']


@pytest.fixture
def delivery_scene(tmp_path, request):
    target_path = os.environ.get('HUAI_PHOTO_DELIVERY_TARGET')
    if not target_path:
        pytest.skip('仅主任务显式交付克隆窗口运行；不回落其他库')
    target_path = Path(target_path)
    target = json.loads(target_path.read_text())
    assert (target['target'], target['host'], target['port'], target['oid']) == (
        'huahai_farm_audit_photo_alias_delivery_20261108', '127.0.0.1', 55241, 42369)
    assert not any(os.environ.get(name) for name in ('PGSERVICE', 'PGSERVICEFILE', 'PGOPTIONS', 'PGHOSTADDR'))
    dsns = []
    for filename, role in [('owner.dsn', None), ('api.dsn', 'huahai_farm_api')]:
        path = target_path.parent / filename
        assert path.is_file() and not path.is_symlink() and not path.stat().st_mode & 0o077
        dsn = path.read_text().strip()
        info = conninfo_to_dict(dsn)
        assert info.get('host') == target['host'] and info.get('port') == str(target['port'])
        assert info.get('dbname') == target['target']
        assert not info.get('service') and not info.get('options')
        assert info.get('hostaddr') in {None, '', '127.0.0.1'}
        if role:
            assert info.get('user') == role
        dsns.append(dsn)
    owner_dsn, api_dsn = dsns
    connections, requests = [], []

    def owner():
        return psycopg.connect(owner_dsn, application_name='photo-delivery-fixture', connect_timeout=3)

    def api_connection():
        connection = psycopg.connect(api_dsn, application_name='photo-delivery-api', connect_timeout=3)
        try:
            proof = connection.execute(
                "SELECT session_user,current_user,rolcanlogin,rolsuper,rolbypassrls,"
                "row_security_active('farm.photo_records'::regclass),"
                "(SELECT oid FROM pg_database WHERE datname=current_database()) "
                "FROM pg_roles WHERE rolname=current_user"
            ).fetchone()
            assert proof == ('huahai_farm_api', 'huahai_farm_api', True, False, False, True, 42369)
            connection.rollback()
        except Exception:
            connection.close()
            raise
        connections.append(connection)
        return connection

    # 在任何夹具写入前用真实API LOGIN核库OID和RLS；绝不SET ROLE。
    with api_connection():
        pass
    ids = {key: str(uuid4()) for key in ('org', 'other_org', 'user', 'peer', 'outsider', 'a', 'b', 'ga', 'gb', 'ua', 'ub', 'species')}
    request.node.user_properties.append(('synthetic_ids', ids))
    with owner() as connection:
        for key in ('org', 'other_org'):
            connection.execute(
                "INSERT INTO iot.organizations(organization_id,name,source_type,data_truth) "
                "VALUES(%s,'照片塘号真实API合成公司','TEST_GENERATOR','TEST_ONLY')", (ids[key],))
            connection.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (ids[key],))
        for key, org, role, scope in [('user', 'org', 'COMPANY_ADMIN', 'ALL_COMPANY'), ('peer', 'org', 'FARMER', 'SCOPED'), ('outsider', 'other_org', 'COMPANY_ADMIN', 'ALL_COMPANY')]:
            connection.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,%s)", (ids[key], '照片合成' + key))
            connection.execute(
                "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) VALUES(%s,%s,%s,%s)",
                (ids[org], ids[key], role, scope))
        for permission in ('iot.alerts.standard_configure', 'iot.alerts.species_configure'):
            connection.execute(
                "INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,allowed,updated_by) "
                "SELECT organization_id,membership_id,%s,true,%s FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s",
                (permission, ids['user'], ids['org'], ids['user']))
        for key, zone in [('a', 'Asia/Shanghai'), ('b', 'America/New_York')]:
            connection.execute(
                "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type,source_type,data_truth) "
                "VALUES(%s,%s,%s,'照片合成基地','AQUACULTURE','TEST_GENERATOR','TEST_ONLY')", (ids[key], ids['org'], 'PHOTO-' + ids[key][:8]))
            connection.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (ids[key],))
            connection.execute(
                "INSERT INTO farm.site_settings(station_id,organization_id,business_timezone) VALUES(%s,%s,%s) "
                "ON CONFLICT(station_id) DO UPDATE SET business_timezone=EXCLUDED.business_timezone", (ids[key], ids['org'], zone))
            connection.execute("INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) VALUES(%s,%s,%s,'照片合成组')", (ids['g' + key], ids['org'], ids[key]))
            connection.execute(
                "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name) VALUES(%s,%s,%s,%s,'POND','照片合成塘')",
                (ids['u' + key], ids['org'], ids[key], ids['g' + key]))
        connection.execute(
            "INSERT INTO farm.species(species_id,organization_id,category,name,code,quantity_unit) VALUES(%s,%s,'AQUACULTURE','照片合成鱼',%s,'尾')",
            (ids['species'], ids['org'], str(uuid4())))

    app = create_farm_app(api_connection, private_storage_root=tmp_path, local_test_mode=True,
                          local_profiles={key: ids[key] for key in ('user', 'peer', 'outsider')},
                          load_alert_provider_from_environment=False)
    prefix = '/api/iot/farm/v1'
    base = prefix + '/organizations/' + ids['org']
    with ExitStack() as stack:
        clients = {}
        for profile in ('user', 'peer', 'outsider'):
            client = stack.enter_context(TestClient(app))
            client.event_hooks['response'].append(lambda response: requests.append({'method': response.request.method, 'path': response.request.url.path, 'status': response.status_code}))
            login = data(client.post(prefix + '/auth/local-session', json={'profile': profile}))
            client.headers['Authorization'] = 'Bearer ' + login['access_token']
            context = data(client.post(prefix + '/auth/company-context', json={'organization_id': ids['other_org' if profile == 'outsider' else 'org']}))
            client.headers['Authorization'] = 'Bearer ' + context['access_token']
            clients[profile] = client
        admin = clients['user']

        def get(path):
            return data(admin.get(base + path))

        def post(path, body, status=201):
            return data(admin.post(base + path, json=body), status)

        def event(kind, when, unit=None, **values):
            body = {'client_command_id': str(uuid4()), 'event_type': kind, 'occurred_at': when, 'unit_id': unit or ids['ua'], **values}
            if kind == 'STOCK':
                body = {'species_id': ids['species'], 'count': '10', **body}
            return post('/production/events', body), body

        def photo(when=None):
            buffer = io.BytesIO()
            Image.new('RGB', (4, 4), 'green').save(buffer, format='PNG')
            raw = buffer.getvalue()
            ticket = post('/media/upload-tickets', {'client_asset_id': str(uuid4()), 'purpose': 'PHOTO', 'content_type': 'image/png', 'byte_size': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()})
            data(admin.put(ticket['upload_url'], content=raw, headers={'Content-Type': 'image/png'}))
            post('/media/' + ticket['asset_id'] + '/complete', {'client_command_id': str(uuid4()), 'sha256': hashlib.sha256(raw).hexdigest()}, 200)
            body = {'client_command_id': str(uuid4()), 'asset_id': ticket['asset_id'], 'capture_kind': 'ALBUM', 'capture_at': when, 'time_source': 'USER_REPORTED' if when else 'UNKNOWN', 'note': '原始说明'}
            return post('/photos', body), body, ticket['asset_id'], raw

        def correct(pid, **values):
            current = get('/photos/' + pid)
            body = {'client_command_id': str(uuid4()), 'expected_version': current['current_version'], 'expected_assignment_version': current['assignment_version'], 'reason': '核对真实拍摄信息', **values}
            result = post('/photos/' + pid + '/corrections', body, 200)
            return get('/photos/' + pid), body, result

        scene = SimpleNamespace(ids=ids, admin=admin, peer=clients['peer'], outsider=clients['outsider'], base=base,
                                get=get, post=post, event=event, photo=photo, correct=correct, owner=owner,
                                provider=SimpleNamespace(calls=0), requests=requests, storage=tmp_path)
        try:
            yield scene
        finally:
            request.node.user_properties.append(('http_requests', requests))
            request.node.user_properties.append(('api_connection_count', len(connections)))
            request.node.user_properties.append(('api_connections_closed', all(connection.closed for connection in connections)))
    assert all(connection.closed for connection in connections)


def test_unknown_empty_pond_company_share_and_original_receipt(delivery_scene):
    s = delivery_scene
    created, body, _, _ = s.photo()
    pid = created['photo_id']
    replay = s.post('/photos', body)
    assert replay['photo_id'] == pid and replay['record_id'] == created['record_id'] and replay['replayed']
    current, command, result = s.correct(pid, unit_id=s.ids['ua'])
    assert current['assignment_state'] == 'UNIT_ONLY' and current['unit_id'] == s.ids['ua'] and current['cycle_id'] is None
    assert current['capture_local_date'] is None
    replay = s.post('/photos/' + pid + '/corrections', command, 200)
    assert replay['replayed'] and replay['revision_id'] == result['revision_id']
    assert len(s.get('/photos/' + pid + '/content-history')['items']) == 2
    assert len(s.get('/photos/' + pid + '/assignment-history')['items']) == 2
    assert len(s.get('/photos/' + pid + '/capture-date-history')['items']) == 2
    original_receipt = s.get('/sync/receipts/' + body['client_command_id'])
    assert original_receipt['photo_id'] == pid and original_receipt['revision_id'] == created['revision_id'] and original_receipt['revision'] == 1
    correction_receipt = s.get('/sync/receipts/' + command['client_command_id'])
    assert correction_receipt['revision_id'] == result['revision_id'] and correction_receipt['revision'] == 2
    assert data(s.peer.get(s.base + '/photos/' + pid))['photo_id'] == pid
    assert any(row['photo_id'] == pid for row in data(s.peer.get(s.base + '/photos'))['items'])
    assert s.peer.get(s.base + '/units/' + s.ids['ua'] + '/workspace').status_code in {403, 404}
    assert s.peer.post(s.base + '/photos/' + pid + '/corrections', json={**command, 'client_command_id': str(uuid4()), 'expected_version': current['current_version']}).status_code == 403
    assert s.outsider.get(s.base + '/photos/' + pid).status_code in {403, 404}
    other_base = '/api/iot/farm/v1/organizations/' + s.ids['other_org']
    assert s.outsider.get(other_base + '/photos/' + pid).status_code == 404


def test_pond_and_time_unique_rounds_date_freeze_note_only_and_original_file(delivery_scene):
    s = delivery_scene
    a1, _ = s.event('STOCK', '2026-01-01T00:00:00Z')
    s.event('HARVEST', '2026-06-15T00:00:00Z', cycle_id=a1['cycle_id'], count='10')
    s.event('CLOSE_CYCLE', '2026-06-30T00:00:00Z', cycle_id=a1['cycle_id'])
    a2, _ = s.event('STOCK', '2026-07-01T00:00:00Z')
    b, _ = s.event('STOCK', '2026-01-01T00:00:00Z', unit=s.ids['ub'])
    at = '2026-03-15T16:30:00.123456Z'
    created, _, asset, raw = s.photo(at)
    pid = created['photo_id']
    original_capture = s.get('/photos/' + pid)['original_capture_metadata']
    assert datetime.fromisoformat(original_capture['capture_at']) == datetime.fromisoformat(at.replace('Z', '+00:00'))
    first, _, _ = s.correct(pid, unit_id=s.ids['ua'], cycle_id=a1['cycle_id'])
    assert first['cycle_id'] == a1['cycle_id'] and first['capture_local_date'] == '2026-03-16'
    original_dates = s.get('/photos/' + pid + '/capture-date-history')['items']
    moved, _, _ = s.correct(pid, unit_id=s.ids['ub'])
    assert moved['cycle_id'] == b['cycle_id'] and moved['capture_local_date'] == '2026-03-15'
    assert moved['time_zone'] == 'America/New_York'
    july = '2026-07-15T16:30:00.123456Z'
    current, _, _ = s.correct(pid, unit_id=s.ids['ua'], cycle_id=b['cycle_id'], capture_at=july, time_source='USER_REPORTED')
    assert current['cycle_id'] == a2['cycle_id'] and current['capture_local_date'] == '2026-07-16'
    current, _, _ = s.correct(pid, capture_at=at, time_source='USER_REPORTED')
    assert current['cycle_id'] == a1['cycle_id']
    current, _, _ = s.correct(pid, capture_at=None, time_source='UNKNOWN')
    assert current['assignment_state'] == 'UNIT_ONLY' and current['cycle_id'] is None and current['capture_local_date'] is None
    current, _, _ = s.correct(pid, capture_at=july, time_source='USER_REPORTED')
    assert current['cycle_id'] == a2['cycle_id']
    dates = s.get('/photos/' + pid + '/capture-date-history')['items']
    assignment = current['assignment_version']
    settings = s.get('/stations/' + s.ids['a'] + '/settings')
    data(s.admin.put(s.base + '/stations/' + s.ids['a'] + '/settings', json={'client_command_id': str(uuid4()), 'expected_version': settings['version'], 'business_timezone': 'America/Los_Angeles'}))
    assert s.get('/photos/' + pid + '/capture-date-history')['items'] == dates
    noted, _, _ = s.correct(pid, note='只更正备注，不重挂')
    assert noted['assignment_version'] == assignment and noted['cycle_id'] == a2['cycle_id']
    assert noted['capture_local_date'] == current['capture_local_date'] and noted['time_zone'] == 'Asia/Shanghai'
    assert s.get('/photos/' + pid + '/capture-date-history')['items'] == dates
    moved, _, _ = s.correct(pid, unit_id=s.ids['ub'])
    assert moved['time_zone'] == 'America/New_York' and moved['capture_local_date'] == '2026-07-15'
    final_dates = s.get('/photos/' + pid + '/capture-date-history')['items']
    assert final_dates[:len(original_dates)] == original_dates
    assert len(s.get('/photos/' + pid + '/content-history')['items']) == 9
    assert len(s.get('/photos/' + pid + '/assignment-history')['items']) == 8
    assert len(final_dates) == 8
    assert s.get('/photos/' + pid)['record_id'] == created['record_id']
    assert s.get('/photos/' + pid)['original_capture_metadata'] == original_capture
    assert (s.storage / asset).read_bytes() == raw


def test_conflicting_rounds_unit_only_and_later_created_round_does_not_rehang(delivery_scene):
    s = delivery_scene
    helper = s.post('/units', {'client_command_id': str(uuid4()), 'group_id': s.ids['ga'], 'unit_type': 'POND', 'name': '开轮更正合成塘'})['unit_id']
    original, body = s.event('STOCK', '2026-01-01T00:00:00Z')
    def stock_correct(unit):
        current = s.get('/records/' + original['record_id'])['record']
        return s.post('/records/' + original['record_id'] + '/corrections', {'client_command_id': str(uuid4()), 'expected_version': current['current_version'], 'reason': '建立真实轮次冲突反例', 'production': {**body, 'client_command_id': str(uuid4()), 'unit_id': unit}}, 200)
    stock_correct(helper)
    s.event('STOCK', '2026-07-01T00:00:00Z')
    stock_correct(s.ids['ua'])
    b, _ = s.event('STOCK', '2026-01-01T00:00:00Z', unit=s.ids['ub'])
    created, _, _, _ = s.photo('2026-08-15T16:30:00Z')
    pid = created['photo_id']
    s.correct(pid, unit_id=s.ids['ub'], cycle_id=b['cycle_id'])
    current, _, _ = s.correct(pid, unit_id=s.ids['ua'])
    assert current['assignment_state'] == 'UNIT_ONLY' and current['unit_id'] == s.ids['ua'] and current['cycle_id'] is None
    assert '冲突' in current['assignment_reason'] or '多个' in current['assignment_reason']
    before = current['assignment_version']
    current, _, _ = s.correct(pid, note='冲突时只改说明')
    assert current['assignment_version'] == before and current['assignment_state'] == 'UNIT_ONLY'
    empty = s.post('/units', {'client_command_id': str(uuid4()), 'group_id': s.ids['ga'], 'unit_type': 'POND', 'name': '原确认空塘'})['unit_id']
    created, _, _, _ = s.photo('2026-08-15T16:30:00Z')
    pid = created['photo_id']
    current, _, _ = s.correct(pid, unit_id=empty)
    assert current['assignment_state'] == 'UNIT_ONLY' and current['cycle_id'] is None
    dates = s.get('/photos/' + pid + '/capture-date-history')['items']
    s.event('STOCK', '2026-07-01T00:00:00Z', unit=empty)
    after = s.get('/photos/' + pid)
    assert after['assignment_version'] == current['assignment_version'] and after['cycle_id'] is None
    assert s.get('/photos/' + pid + '/capture-date-history')['items'] == dates
