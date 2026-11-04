"""媒体授权只经请求头传递；当前身份及原用途权限每次复验。"""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from huahai_iot_farm import api as farm_api
from huahai_iot_farm.api import PREFIX, install_farm_routes
from huahai_iot_farm.repository import fail
from huahai_iot_farm.service import FarmService


@pytest.fixture
def scene(tmp_path):
    org, asset, user, sid, admin, admin_sid = (str(uuid4()) for _ in range(6))
    state = SimpleNamespace(
        org=org, asset=asset, user=user, sid=sid, admin=admin, admin_sid=admin_sid,
        member=True, session_valid_in_read=True, codes={'iot.alert_imports.read'}, revoked=set(),
        asset_reads=0, memberships=0, now=2_000_000_000,
    )
    actors = {
        'first': {'user_id': user, 'session_id': sid, 'organization_id': org, 'scope_kind': 'COMPANY'},
        'second': {'user_id': user, 'session_id': str(uuid4()),
                   'organization_id': org, 'scope_kind': 'COMPANY'},
        'other': {'user_id': str(uuid4()), 'session_id': str(uuid4()),
                  'organization_id': org, 'scope_kind': 'COMPANY'},
    }

    class Tx:
        def __init__(self, actor, company):
            self.actor, self.org = actor, company

        def membership(self):
            state.memberships += 1
            if not state.member:
                fail('SCOPE_FORBIDDEN', '公司成员权限已撤销', 403)
            return {'status': 'ACTIVE'}

        def permissions(self):
            return state.codes

        def one(self, sql, params=()):
            if 'FROM farm.company_memberships' in sql and sql.endswith('FOR SHARE'):
                assert tuple(map(str, params)) == (str(self.org), str(self.actor))
                return {'ok': 1} if state.member else None
            if 'FROM farm.app_sessions' in sql:
                return {'ok': 1} if state.session_valid_in_read else None
            if 'FROM farm.media_assets' in sql:
                state.asset_reads += 1
                if str(params[0]) == org and str(params[1]) == asset:
                    return {'content_type': 'application/pdf', 'upload_purpose': 'ALERT_RULE_IMPORT'}
                return None
            raise AssertionError('非预期文件查询')

    class Repository:
        def authenticate(self, token):
            if token not in actors or token in state.revoked:
                fail('AUTH_REQUIRED', '请重新登录', 401)
            return dict(actors[token])

        def run(self, actor, company, operation, **_kwargs):
            return operation(Tx(actor, company))

        def linked_actor(self, _admin):
            return {'user_id': user}

    def iam(request, _write):
        cookie = request.cookies.get('admin_session')
        if cookie not in {'first', 'second'} or cookie in state.revoked:
            return None
        return {'admin_user_id': admin, 'admin_session_id': admin_sid if cookie == 'first' else 'new-session',
                'organization_ids': [org], 'station_ids': None}

    service = FarmService(Repository(), private_storage_root=tmp_path, iam_authenticator=iam,
                          load_alert_provider_from_environment=False)
    raw = b'%PDF-1.4\nlocal private bytes\n'
    (tmp_path / asset).write_bytes(raw)
    state.client = TestClient(install_farm_routes(FastAPI(), service=service))
    state.path = f'{PREFIX}/organizations/{org}/media/{asset}'
    state.raw, state.actors = raw, actors
    return state


def mint(scene, *, token='first', cookie=None):
    auth = {'Authorization': f'Bearer {token}'} if cookie is None else {}
    if cookie is not None:
        scene.client.cookies.set('admin_session', cookie)
    response = scene.client.post(scene.path + '/access-url', headers=auth, json={'purpose': 'VIEW'})
    assert response.status_code == 200, response.text
    return response.json()['data']


def get(scene, lease, *, token='first', grant=True, cookie=None, url=None):
    headers = dict(lease['headers']) if grant else {}
    if cookie is None:
        if token is not None:
            headers['Authorization'] = f'Bearer {token}'
    else:
        scene.client.cookies.set('admin_session', cookie)
    return scene.client.get(url or lease['url'], headers=headers)


def test_url_has_only_nonsecret_resource_ids_and_download_reuses_import_permission(scene):
    lease = mint(scene)
    assert lease['url'] == lease['access_url'] == scene.path + '/download'
    assert set(lease['headers']) == {'X-Farm-Media-Grant'}
    assert lease['headers']['X-Farm-Media-Grant'] not in lease['url']
    assert '?' not in lease['url'] and '#' not in lease['url']
    response = get(scene, lease)
    assert response.status_code == 200 and response.content == scene.raw
    assert response.headers['cache-control'] == 'private, no-store'
    assert response.headers['referrer-policy'] == 'no-referrer'
    assert 'photos.read' not in scene.codes


@pytest.mark.parametrize('token,grant,status,code', [
    (None, False, 401, 'AUTH_REQUIRED'), (None, True, 401, 'AUTH_REQUIRED'),
    ('first', False, 403, 'MEDIA_ACCESS_INVALID'), ('second', True, 403, 'MEDIA_ACCESS_INVALID'),
    ('other', True, 403, 'MEDIA_ACCESS_INVALID'),
])
def test_copied_url_or_header_cannot_rebuild_identity_or_change_session(scene, token, grant, status, code):
    lease = mint(scene)
    response = get(scene, lease, token=token, grant=grant)
    assert response.status_code == status and response.json()['error']['reason_code'] == code
    assert response.content != scene.raw


@pytest.mark.parametrize('change', ['asset', 'company', 'signature'])
def test_grant_is_bound_to_exact_resource_and_company(scene, change):
    lease = mint(scene)
    url = lease['url']
    if change == 'signature':
        token = lease['headers']['X-Farm-Media-Grant']
        lease['headers']['X-Farm-Media-Grant'] = token[:-1] + ('1' if token[-1] != '1' else '2')
    else:
        url = url.replace(scene.asset if change == 'asset' else scene.org, str(uuid4()))
    response = get(scene, lease, url=url)
    assert response.status_code == 403 and response.content != scene.raw


def test_expiry_is_120_seconds_and_does_not_invalidate_login(scene, monkeypatch):
    now = [scene.now]
    monkeypatch.setattr(farm_api.time, 'time', lambda: now[0])
    lease = mint(scene)
    now[0] += 119
    assert get(scene, lease).status_code == 200
    now[0] += 1
    expired = get(scene, lease)
    assert expired.status_code == 410 and expired.json()['error']['reason_code'] == 'MEDIA_ACCESS_EXPIRED'
    assert get(scene, mint(scene)).status_code == 200


@pytest.mark.parametrize('revocation', ['session', 'read_session', 'membership', 'permission'])
def test_current_identity_membership_and_media_purpose_are_rechecked(scene, revocation):
    lease = mint(scene)
    if revocation == 'session':
        scene.revoked.add('first')
    elif revocation == 'read_session':
        scene.session_valid_in_read = False
    elif revocation == 'membership':
        scene.member = False
    else:
        scene.codes.clear()
    response = get(scene, lease)
    assert response.status_code == (401 if revocation in {'session', 'read_session'} else 403)
    assert response.content != scene.raw


def test_iam_cookie_and_exact_iam_session_are_required(scene):
    lease = mint(scene, cookie='first')
    assert get(scene, lease, cookie='first').status_code == 200
    scene.client.cookies.clear()
    assert get(scene, lease, token=None).status_code == 401
    assert get(scene, lease, cookie='second').status_code == 403
    assert get(scene, mint(scene, cookie='second'), cookie='second').status_code == 200
    scene.revoked.add('second')
    assert get(scene, lease, cookie='second').status_code == 401


@pytest.mark.parametrize('bad', ['', 'malformed', 'a.b.c', 'x' * 4097, b'f.\xff'])
def test_invalid_header_fails_closed_without_returning_private_bytes(scene, bad):
    lease = mint(scene)
    lease['headers']['X-Farm-Media-Grant'] = bad
    response = get(scene, lease)
    assert response.status_code == 403 and response.json()['error']['reason_code'] == 'MEDIA_ACCESS_INVALID'


def test_old_url_route_is_retired_even_with_current_login_and_valid_header(scene):
    lease = mint(scene)
    old = PREFIX + '/media/private/' + lease['headers']['X-Farm-Media-Grant']
    for token in [None, 'first']:
        response = get(scene, lease, url=old, token=token)
        assert response.status_code == 410 and response.json()['error']['reason_code'] == 'MEDIA_LINK_RETIRED'
