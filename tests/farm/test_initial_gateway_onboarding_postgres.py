"""仅新clone合成公司，正常登录验证新增权限的本人首次接入边界；不连接设备。"""
# ruff: noqa: F401,F811
import hashlib
import importlib.util
import os
import secrets
import stat
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from threading import Barrier
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.conninfo import conninfo_to_dict
from psycopg.types.json import Jsonb
from test_pond_maps_postgres import guarded_connections, iam_client, isolated_scene, maps_scene

from huahai_iot_farm import collection_models as models, collection_repository, collection_service
from huahai_iot.app_release import ReviewedRelease
from huahai_iot_admin import AdminSettings, create_admin_app, hash_admin_password
from huahai_iot_admin.app_release_repository import AppReleaseRepository
from huahai_iot_admin.function_permissions import FunctionPermissionService, PostgresFunctionPermissionStore
from huahai_iot_admin.postgres_repository import PostgresAdminRepository

ROOT = Path(__file__).resolve().parents[2]
PREFIX = '/api/iot/admin/v1'


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def bundle_fixture(s, tmp_path, hardware='ED1-V2', vendor_firmware='2.1.6'):
    # 合成测试证据只用于本地注册校验，绝不代表现场设备/安装/发布证明。
    builder = module('initial_bundle_build', ROOT / 'scripts/build_ed1_v2_bundle.py')
    ed1 = hardware in builder.ED1_MODELS
    if not ed1:
        builder.MODEL_FILES.setdefault(hardware, ())  # 没核对过的型号也打出包，交给数据库去拒绝
    built = builder.build_bundle(tmp_path / 'bundle', version='t96-' + uuid4().hex[:12], target_hardware=hardware,
                                 vendor_firmware_min=vendor_firmware, vendor_firmware_max=vendor_firmware,
                                 config_template='config.example.py' if ed1 else 'config.v2.example.py')
    raw = built['manifest_raw']
    release = ReviewedRelease(version=built['manifest']['version'], manifest=built['manifest'], manifest_raw=raw,
        package_sha256=hashlib.sha256(raw).hexdigest(), test_evidence_sha256=hashlib.sha256(b'synthetic-local-only').hexdigest(),
        files={x['path']: (built['app_dir'] / x['path']).read_bytes() for x in built['manifest']['files']},
        artifact_directory='/private/synthetic-initial-test')

    def operator():
        c = s.owner()
        c.execute('SET ROLE huahai_release_operator')
        c.commit()
        return c

    AppReleaseRepository(operator_connect_factory=operator).register_reviewed_release(release)
    install = module('initial_install_build', ROOT / 'scripts/register_gateway_install_bundle.py')
    manifest, files, _ = install.load_bundle(tmp_path / 'bundle')
    manifest['review_evidence_sha256'] = hashlib.sha256(b'synthetic-local-review-only').hexdigest()
    with operator() as c:
        return c.execute('SELECT operator_rpc.gateway_install_bundle_register(%s,%s,true)',
                         (Jsonb(manifest), Jsonb(files))).fetchone()[0]['bundle_id']


def concurrent_restarts(s, client, query, headers):
    """同一请求编号同时发几次，都拿到同一条新会话；不同编号的只有一个成。"""
    def post(path, body, key, **extra):
        return client.post(PREFIX + '/gateway-onboardings' + path, params=query if path else None, json=body,
                           headers={**headers, 'Idempotency-Key': key, **extra})

    for same_key in (True, False):
        for _ in range(3):
            made = post('', {'station_id': s.ids['a'], 'unit_id': s.ids['ua'], 'name': '同时重开'}, uuid4().hex)
            assert made.status_code == 201, made.text
            old = made.json()['data']
            version = {'expected_version': old['version']}
            assert post('/' + old['id'] + '/cancel', version, uuid4().hex, **{'If-Match': str(old['version'])}).status_code == 200
            with s.owner() as c:  # 没发过凭据的会话，收尾只是改状态，不碰 MQTT
                c.execute("UPDATE iot.gateway_onboardings SET phase='CANCELLED' WHERE id=%s", (old['id'],))
            key, gate = uuid4().hex, Barrier(4)

            def restart(_, old=old, key=key, gate=gate):
                gate.wait()
                return post('/' + old['id'] + '/restart', {'display_name': '同时重开'}, key if same_key else uuid4().hex)

            with ThreadPoolExecutor(4) as pool:
                answers = list(pool.map(restart, range(4)))
            codes = sorted(answer.status_code for answer in answers)
            if same_key:
                assert codes == [201] * 4, [answer.text for answer in answers]
                assert len({answer.json()['data']['id'] for answer in answers}) == 1
            else:
                assert codes == [201, 409, 409, 409], [answer.text for answer in answers]
                assert {answer.json()['error']['reason_code'] for answer in answers if answer.status_code == 409} == {
                    'ONBOARDING_ALREADY_STARTED'}


def test_create_only_initial_session_uses_normal_auth_and_cannot_reinitialize_existing_boxes(maps_scene, tmp_path):
    guarded_connections()
    path = os.environ.get('HUAI_FARM_REHEARSAL_ADMIN_DSN_FILE')
    if not path:
        pytest.skip('需要显式新clone管理员连接文件')
    info = Path(path).lstat()
    assert stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077
    dsn = Path(path).read_text().strip()
    target = conninfo_to_dict(dsn)
    s = maps_scene
    with s.owner() as c:  # 必须和另外两个连接文件指向同一个本机审计库
        assert (target.get('host'), target.get('port'), target.get('dbname')) == ('127.0.0.1', str(c.info.port), c.info.dbname)
    assert target.get('dbname', '').startswith('huahai_farm_audit_') and target.get('user') == 'huahai_admin_login'
    for code in ('collection.read', 'collection.deploy'):
        s.grant(s.ids['user'], code, True)
    actor, business, login = map(str, (uuid4(), uuid4(), uuid4()))
    password = secrets.token_urlsafe(32)
    with s.owner() as c:
        c.execute("INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status,mfa_status) VALUES(%s,%s,'首次接入合成账号',%s,'ACTIVE','NOT_ENROLLED')", (actor, login, hash_admin_password(password)))
        c.execute("INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles WHERE role_code='VIEWER'", (actor,))
        c.execute('INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)', (actor, s.ids['org']))
        c.execute('INSERT INTO iam.user_station_scopes(user_id,station_id) VALUES(%s,%s)', (actor, s.ids['a']))
        c.execute('INSERT INTO farm.business_users(user_id,display_name,linked_admin_user_id) VALUES(%s,%s,%s)', (business, '首次接入合成账号', actor))
        member = c.execute("INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) VALUES(%s,%s,'FARMER','SCOPED') RETURNING membership_id", (s.ids['org'], business)).fetchone()[0]
        c.execute('INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) VALUES(%s,%s,%s,%s)', (s.ids['org'], member, s.ids['ua'], s.ids['user']))
        grants = [{'permission_code': code, 'allowed': allowed} for code, allowed in
                  [('surface.backend.access', True), ('gateway:read', False), ('gateway:update', False), ('gateway:create', True), ('sensor:create', False), ('station:read', False)]]
        c.execute('INSERT INTO iam.function_permission_sets(user_id,organization_id,grants,updated_by) VALUES(%s,%s,%s,%s)', (actor, s.ids['org'], Jsonb(grants), actor))
    other_actor, other_session, other_gateway, old_session, old_gateway = [str(uuid4()) for _ in range(5)]
    with s.owner() as c:
        c.execute("INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status,mfa_status) VALUES(%s,%s,'他人首次接入夹具','$argon2id$synthetic-only','ACTIVE','NOT_ENROLLED')", (other_actor, 'other-' + other_actor))
        for g, session, creator in [(other_gateway, other_session, other_actor), (old_gateway, old_session, actor)]:
            c.execute("INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,auth_status) VALUES(%s,%s,%s,%s,'PENDING')", (g, s.ids['a'], 'INITIAL-BOUNDARY-' + g, 'initial-boundary-' + g))
            c.execute("INSERT INTO iot.gateway_onboardings(id,gateway_id,station_id,actor_id,key_hash) VALUES(%s,%s,%s,%s,%s)", (session, g, s.ids['a'], creator, hashlib.sha256(session.encode()).hexdigest()))
        c.execute("INSERT INTO farm.gateway_pond_targets(organization_id,station_id,unit_id,gateway_id,recorded_by,onboarding_id) VALUES(%s,%s,%s,%s,%s,%s)", (s.ids['org'], s.ids['a'], s.ids['ua'], other_gateway, other_actor, other_session))
    with psycopg.connect(dsn) as c:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute('SELECT admin_rpc.gateway_initial_onboarding_actor(%s,false)', (other_session,))
    bid = bundle_fixture(s, tmp_path)
    repo = PostgresAdminRepository(connect_factory=lambda: psycopg.connect(dsn))
    functions = FunctionPermissionService(repo, PostgresFunctionPermissionStore(repo))
    origin = 'https://initial-onboarding.test'
    app = create_admin_app(repository=repo, farm_service=s.service, function_permission_service=functions,
        settings=AdminSettings(allowed_origins=frozenset({origin}), gateway_onboarding_enabled=True, require_login_mfa=False))
    with TestClient(app, base_url=origin) as client:
        login_result = client.post(PREFIX + '/auth/login', json={'login_name': login, 'password': password}, headers={'Origin': origin})
        assert login_result.status_code == 200
        options = client.get(PREFIX + '/resource-options/stations', params={'for_permission': 'gateway:create'})
        assert options.status_code == 200, options.text
        option_rows = options.json()['data']['items']
        assert [row['station_id'] for row in option_rows] == [s.ids['a']]
        assert set(option_rows[0]) == {'station_id','organization_id','name','station_type','source_type','data_truth','status'}
        assert client.get(PREFIX + '/stations').status_code == 403
        assert client.get(PREFIX + '/resource-options/stations', params={'for_permission': 'sensor:create'}).status_code == 403
        csrf = login_result.json()['data']['csrf_token']
        headers = {'Origin': origin, 'X-CSRF-Token': csrf, 'Idempotency-Key': 'initial-' + uuid4().hex}
        body = {'station_id': s.ids['a'], 'unit_id': s.ids['ua'], 'name': '首次接入测试盒子'}
        response = client.post(PREFIX + '/gateway-onboardings', json=body, headers=headers)
        assert response.status_code == 201, response.text
        state = response.json()['data']
        sid, gateway = state['id'], state['gateway_id']
        query = {'unit_id': s.ids['ua'], 'initial': 'true'}
        response = client.get(PREFIX + '/gateway-onboardings', params={'station_id': s.ids['a'], **query})
        assert response.status_code == 200 and [v['id'] for v in response.json()['data']] == [sid]
        assert client.get(PREFIX + '/gateway-onboardings/' + sid, params={'unit_id': s.ids['ua']}).status_code == 403
        response = client.get(PREFIX + '/gateway-onboardings/' + sid, params=query)
        assert response.status_code == 200 and response.json()['data']['initial_access'] is True
        response = client.get(PREFIX + '/gateway-install-bundles', params={**query, 'session_id': sid})
        assert response.status_code == 200 and any(v['bundle_id'] == bid for v in response.json()['data'])
        assert client.get(PREFIX + '/gateway-install-bundles').status_code == 403
        probe = {'expected_version': state['version'], 'hardware': 'ED1-V2', 'vendor_firmware': '2.1.6',
                 'uid': uuid4().hex, 'free_bytes': 1000000, 'existing_identity': False}
        h = {**headers, 'Idempotency-Key': 'probe-' + uuid4().hex, 'If-Match': str(state['version'])}
        assert client.post(PREFIX + '/gateway-onboardings/' + sid + '/probe', params=query, json=probe,
                           headers={k: v for k, v in h.items() if k != 'X-CSRF-Token'}).status_code == 403
        response = client.post(PREFIX + '/gateway-onboardings/' + sid + '/probe', params=query, json=probe, headers=h)
        assert response.status_code == 200, response.text
        state = response.json()['data']
        h = {**headers, 'Idempotency-Key': 'prepare-' + uuid4().hex, 'If-Match': str(state['version'])}
        response = client.post(PREFIX + '/gateway-onboardings/' + sid + '/prepare', params=query,
                               json={'expected_version': state['version'], 'bundle_id': bid}, headers=h)
        assert response.status_code == 200, response.text
        state = response.json()['data']
        assert state['phase'] == 'PROVISIONING'
        with s.owner() as c:
            request = c.execute("SELECT status,coalesce(to_jsonb(q)->>'review_policy','DUAL'),coalesce(to_jsonb(q)->>'source_policy','TEST_ONLY') FROM iot.mqtt_admin_requests q WHERE id=(SELECT mqtt_request_id FROM iot.gateway_onboardings WHERE id=%s)", (sid,)).fetchone()
            assert request == ('PENDING_REVIEW', 'DUAL', 'TEST_ONLY')
            assert not c.execute('SELECT 1 FROM farm.gateway_deployment_periods WHERE gateway_id=%s', (gateway,)).fetchone()
            # 仅构造终态边界夹具；不制造DEVICE签名/READY验收证明。
            c.execute("UPDATE iot.gateway_onboardings SET phase='READY',ready_at=now() WHERE id=%s", (sid,))
        assert client.get(PREFIX + '/gateway-onboardings/' + sid, params=query).status_code == 200
        response = client.post(PREFIX + '/gateway-onboardings/' + sid + '/cancel', params=query,
            json={'expected_version': state['version']}, headers={**h, 'If-Match': str(state['version']), 'Idempotency-Key': 'closed-' + uuid4().hex})
        assert response.status_code == 409 and response.json()['error']['reason_code'] == 'ONBOARDING_SESSION_CLOSED'
        def move(tx):
            body = models.DeploymentMove(client_command_id=uuid4(), reason='仅本地合成换塘边界',
                expected=collection_repository.expected(tx, {('GATEWAY', gateway)}), target_unit_id=UUID(s.ids['ub']),
                occurred_at=datetime.now(UTC))
            return collection_service.deploy(tx, gateway, body)
        with pytest.MonkeyPatch.context() as patch:  # 造以前的跨基地历史
            patch.setattr(collection_service, '_require_same_base', lambda *_: None)
            s.service.repository.run(UUID(s.ids['user']), UUID(s.ids['org']), move)
        with s.owner() as c:
            c.execute("UPDATE iot.gateways SET display_name='B塘当前盒子名字' WHERE gateway_id=%s", (gateway,))
        response = client.get(PREFIX + '/gateway-onboardings/' + sid, params=query)
        assert response.status_code == 200 and response.json()['data']['name'] == body['name']
        assert 'B塘当前盒子名字' not in response.text
        response = client.get(PREFIX + '/gateway-onboardings', params={'station_id': s.ids['a'], **query})
        assert response.status_code == 200 and [v['id'] for v in response.json()['data']] == [sid]
        assert client.post(PREFIX + '/gateway-onboardings', json={'gateway_id': gateway, 'unit_id': s.ids['ua'], 'name': '旧盒重开'}, headers=headers).status_code == 403
        for inaccessible in [other_session, old_session, str(uuid4())]:
            assert client.get(PREFIX + '/gateway-onboardings/' + inaccessible, params=query).status_code == 404
            assert client.get(PREFIX + '/gateway-install-bundles', params={**query, 'session_id': inaccessible}).status_code == 404
        concurrent_restarts(s, client, query, headers)
        with s.owner() as c:
            sensor_only = [{'permission_code': code, 'allowed': allowed} for code, allowed in
                           [('surface.backend.access', True), ('gateway:read', False), ('gateway:update', False), ('gateway:create', False),
                            ('sensor:create', True), ('station:read', False)]]
            c.execute('UPDATE iam.function_permission_sets SET grants=%s WHERE user_id=%s AND organization_id=%s',
                      (Jsonb(sensor_only), actor, s.ids['org']))
        options = client.get(PREFIX + '/resource-options/stations', params={'for_permission': 'sensor:create'})
        assert options.status_code == 200 and [row['station_id'] for row in options.json()['data']['items']] == [s.ids['a']]
        assert client.get(PREFIX + '/resource-options/stations', params={'for_permission': 'gateway:create'}).status_code == 403
        assert client.get(PREFIX + '/stations').status_code == 403
