"""Disposable PostgreSQL coverage for one-step users and proved phone acceptance."""
from __future__ import annotations

import hashlib
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from huahai_iot_admin.metadata_repository import MetadataRepositoryError, WriteCommand
from huahai_iot_admin.models import AdminSession, SecurityAuditEvent, SystemRole
from huahai_iot_admin.phone_auth import MemoryPhoneStore, PhoneAuthError, PhoneAuthService, UnavailableSmsSender
from huahai_iot_admin.phone_iam import PhoneIamService, PostgresPhoneIdentityStore
from huahai_iot_admin.postgres_repository import PostgresAdminRepository
from huahai_iot_admin.security import generate_totp, hash_admin_password

ROOT = Path(__file__).resolve().parents[2]


def sql_file(path):
    return '\n'.join(line for line in path.read_text().splitlines() if not line.lstrip().startswith('\\'))


@pytest.fixture(scope='module')
def database():
    psycopg = pytest.importorskip('psycopg')
    from psycopg import sql
    dsn = os.environ.get('HUAI_ADMIN_DIRECT_ROLE_TEST_DSN')
    prerequisite = os.environ.get('HUAI_ADMIN_SELF_APPROVAL_MIGRATION')
    if not dsn or not prerequisite:
        pytest.skip('explicit disposable PostgreSQL DSN and pinned deployed 023 migration required')
    settings = psycopg.conninfo.conninfo_to_dict(dsn)
    assert settings.get('host') in ('127.0.0.1', 'localhost')
    assert settings.get('dbname', '').startswith('huahai_admin_adapter_test_')
    prior = Path(prerequisite)
    assert hashlib.sha256(prior.read_bytes()).hexdigest() == '23f855a01391a0d7c4e158f240e472ffc9fd30fcd301046cf6755405c7de8493'
    name = 'huahai_admin_adapter_test_onboard_' + uuid4().hex[:10]
    with psycopg.connect(dsn, autocommit=True) as control:
        control.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
    settings['dbname'] = name
    test_dsn = psycopg.conninfo.make_conninfo(**settings)
    migrations = [ROOT / 'sql/postgresql/001_schema.sql']
    for number, suffix in [(4,'admin_foundation'),(5,'admin_rpc_rls'),(6,'admin_phase3_rpc'),(7,'admin_phase4_rpc'),(8,'admin_phase5_rpc'),(9,'admin_iam_management'),(10,'admin_operations_readonly'),(11,'admin_mfa_lifecycle'),(12,'admin_calibration_write'),(13,'admin_operations_bounded'),(14,'admin_ingest_scope_projection'),(15,'admin_password_change')]:
        migrations.append(ROOT / f'sql/postgresql/migrations/{number:03d}_{suffix}.sql')
    migrations += [prior, ROOT/'sql/postgresql/phone_auth/001_phone_auth.sql', ROOT/'sql/postgresql/screens/000_iam_isolation.sql', ROOT/'sql/postgresql/migrations/027_admin_direct_role_assignment.sql', ROOT/'sql/postgresql/migrations/028_unified_user_onboarding.sql']
    try:
        with psycopg.connect(test_dsn, autocommit=True) as owner:
            for path in migrations:
                owner.execute(sql_file(path))
            org, other_org, station, other_station, admin, other_admin = [str(uuid4()) for _ in range(6)]
            for oid in (org, other_org):
                owner.execute("INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'Synthetic company')", (oid,))
            for sid, oid in ((station, org), (other_station, other_org)):
                owner.execute("INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) VALUES(%s,%s,%s,'Synthetic base','CROP')", (sid, oid, sid))
            for uid, login in ((admin, 'admin'), (other_admin, 'other-admin')):
                owner.execute("INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status,mfa_status) VALUES(%s,%s,%s,%s,'ACTIVE','ENROLLED')", (uid,login,login,hash_admin_password('fixture-password')))
                owner.execute("INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,confirmed_at) VALUES(%s,%s,'test',now())", (uid,b'JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP'))
                owner.execute("INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles WHERE role_code='PLATFORM_SUPER_ADMIN'", (uid,))
        yield test_dsn, org, station, other_station, admin, other_admin
    finally:
        with psycopg.connect(dsn, autocommit=True) as control:
            control.execute(sql.SQL('DROP DATABASE {} WITH (FORCE)').format(sql.Identifier(name)))


def command(actor, route):
    now = datetime.now(UTC)
    return WriteCommand(actor, route, uuid4().hex*2, SecurityAuditEvent(str(uuid4()),str(uuid4()),actor,route,'synthetic','SUCCESS','ONBOARDING_TEST',now), uuid4().hex*2)


def repository(database, actor=None):
    import psycopg
    dsn, _, _, _, admin, _ = database
    actor = actor or admin
    settings = psycopg.conninfo.conninfo_to_dict(dsn)
    settings['user'] = 'huahai_admin_login'
    connect = lambda: psycopg.connect(psycopg.conninfo.make_conninfo(**settings))
    repo = PostgresAdminRepository(connect_factory=connect, totp_decryptor=lambda ciphertext, _version: ciphertext.decode())
    with psycopg.connect(dsn) as owner:
        version = owner.execute('SELECT version FROM iam.admin_users WHERE user_id=%s',(actor,)).fetchone()[0]
    now = datetime.now(UTC)
    session = AdminSession(str(uuid4()),str(uuid4()),actor,version,uuid4().hex*2,uuid4().hex*2,now,now,now+timedelta(hours=1),now+timedelta(hours=8),now,True)
    repo.create_session(session)
    assert repo.resolve_session(session.token_hash, now).state.value == 'ACTIVE'
    return repo, connect


@pytest.mark.parametrize(('signature','expected_owner'), [
    ('named_admin_role_target(uuid,boolean,boolean)','huahai_admin_rpc_owner'),
    ('rebind_named_admin_phone_mfa(uuid,jsonb)','huahai_admin_data_rpc_owner'),
    ('complete_named_admin_role_request(uuid,timestamptz,jsonb)','huahai_admin_data_rpc_owner'),
    ('activate_named_admin_phone_user(uuid,uuid,jsonb)','huahai_admin_data_rpc_owner'),
])
def test_internal_helpers_are_not_superuser_or_public(database, signature, expected_owner):
    import psycopg
    with psycopg.connect(database[0]) as owner:
        name, superuser, login, exposed = owner.execute("SELECT r.rolname,r.rolsuper,r.rolcanlogin,EXISTS(SELECT 1 FROM aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a WHERE a.grantee=0 AND a.privilege_type='EXECUTE') FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner WHERE p.oid=%s::regprocedure",('admin_rpc.'+signature,)).fetchone()
        assert (name,superuser,login,exposed)==(expected_owner,False,False,False)
        assert not owner.execute("SELECT has_function_privilege('huahai_admin_login',%s,'EXECUTE')",('admin_rpc.'+signature,)).fetchone()[0]
        assert not owner.execute("SELECT has_table_privilege('huahai_admin_login','iam.admin_users','UPDATE')").fetchone()[0]


def test_password_account_role_and_activation_are_atomic_and_replayable(database):
    import psycopg
    repo, _ = repository(database)
    dsn, org, station, other_station, admin, _ = database
    cmd = command(admin, 'iam.user.onboard|test')
    args = dict(actor_id=admin,login_name='viewer-'+uuid4().hex[:8],display_name='Synthetic viewer',password_hash=hash_admin_password('123456'),role=SystemRole.VIEWER,organization_ids=frozenset({org}),station_ids=frozenset({station}),reason='Synthetic screen access',valid_until=None,command=cmd)
    first = repo.create_user_with_role(**args)
    assert first.value['user']['status'] == 'ACTIVE'
    assert first.value['user']['roles'] == ['VIEWER']
    assert first.value['user']['station_scopes'] == [station]
    assert first.value['role_assignment']['status'] == 'APPLIED'
    assert repo.create_user_with_role(**args).replayed
    bad_login = 'invalid-'+uuid4().hex[:8]
    with pytest.raises(MetadataRepositoryError):
        repo.create_user_with_role(**dict(args,login_name=bad_login,station_ids=frozenset({other_station}),command=command(admin,'iam.user.onboard|bad')))
    with psycopg.connect(dsn) as owner:
        assert owner.execute('SELECT count(*) FROM iam.admin_users WHERE login_name=%s',(bad_login,)).fetchone()[0] == 0


def test_other_super_admin_still_creates_a_draft(database):
    repo, _ = repository(database, database[-1])
    _, org, station, _, _, actor = database
    result = repo.create_user_with_role(actor_id=actor,login_name='ordinary-'+uuid4().hex[:8],display_name='Ordinary',password_hash=hash_admin_password('123456'),role=SystemRole.VIEWER,organization_ids=frozenset({org}),station_ids=frozenset({station}),reason='normal review',valid_until=None,command=command(actor,'iam.user.onboard|ordinary'))
    assert result.value['role_assignment']['status'] == 'DRAFT'
    assert result.value['user']['status'] == 'PENDING'
    assert result.value['user']['roles'] == []


class TestEnvelope:
    def encrypt(self, secret): return secret.encode(), 'synthetic-only'
    def __call__(self, ciphertext, _version): return ciphertext.decode()


def phone_fixture(database, role=SystemRole.VIEWER, *, phone=None, station_id=None, valid_until=None):
    import psycopg
    from psycopg.types.json import Jsonb
    repo, connect = repository(database)
    dsn, org, station, _, admin, _ = database
    otp = PhoneAuthService(MemoryPhoneStore(),UnavailableSmsSender(),b'synthetic-only-phone-key-00000000')
    store = PostgresPhoneIdentityStore(connect,TestEnvelope(),repo)
    service = PhoneIamService(repo,store,otp,lambda:datetime.now(UTC))
    phone = phone or '138'+str(int(uuid4().hex[:12],16)).zfill(12)[-8:]
    service.test_phone = phone
    invited = service.invite(actor_id=admin,phone=phone,display_name='Synthetic phone member',organization_id=org,station_ids=[station_id or station],role=role.value,reason='proof-bound test',valid_until=valid_until,command_factory=lambda route,_body,_target:command(admin,route+'|phone-test'))
    binding = 'b'*32
    with psycopg.connect(dsn) as owner:
        proof = owner.execute("INSERT INTO iam.phone_proofs(phone_hash,purpose,browser_hash) VALUES(%s,'LOGIN',%s) RETURNING proof_id",(otp.phone_hash(phone),otp.digest('browser',binding))).fetchone()[0]
    begin = service.begin(otp.phone_hash(phone),binding,proof_id=str(proof))
    return service,repo,invited,begin['token'],binding


def test_phone_holder_confirmation_grants_only_the_invited_base(database):
    import psycopg
    service,repo,invited,token,binding = phone_fixture(database)
    assert invited['authorization_mode'] == 'AFTER_PHONE_VERIFICATION'
    with pytest.raises(PhoneAuthError,match='ONBOARDING_REQUIRED'):
        service.complete(token,binding)
    state = service.accept(token,binding,invited['invitation_id'])
    assert state['status'] == 'READY', {'state': state, 'request_status': repo.get_change_request(invited['change_request_id']).status.value, 'user_status':repo.get_user(invited['user_id']).status.value, 'roles':[r.value for r in repo.get_user(invited['user_id']).roles]}
    assert repo.get_user(invited['user_id']).station_scopes == frozenset({database[2]})
    assert service.complete(token,binding).roles == frozenset({SystemRole.VIEWER})
    with psycopg.connect(database[0]) as owner:
        assert owner.execute("SELECT count(*) FROM iot.audit_logs WHERE object_id=%s AND action='iam.phone.activate.direct'",(invited['user_id'],)).fetchone()[0] == 1


def test_high_phone_role_requires_confirmed_mfa_before_activation(database):
    service,repo,invited,token,binding = phone_fixture(database,SystemRole.ORG_ADMIN)
    state=service.accept(token,binding,invited['invitation_id'])
    assert state['status']=='ONBOARDING_REQUIRED' and state['mfa_enrollment_required']
    assert not repo.get_user(invited['user_id']).roles
    secret=service.mfa_start(token,binding)['secret']
    state=service.mfa_confirm(token,binding,generate_totp(secret,at=service.clock()))
    assert state['status']=='READY'
    assert service.complete(token,binding).roles==frozenset({SystemRole.ORG_ADMIN})


def test_existing_applied_phone_identity_keeps_original_mfa_confirmation(database):
    service,repo,invited,token,binding=phone_fixture(database)
    assert service.accept(token,binding,invited['invitation_id'])['status']=='READY'
    secret='JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP'
    service.store.enroll(service._credential(token,binding),secret)
    state=service.mfa_confirm(token,binding,generate_totp(secret,at=service.clock()))
    assert state['status']=='READY' and repo.get_user(invited['user_id']).mfa_enabled


def test_target_change_rejects_acceptance_without_partial_role_grant(database):
    import psycopg
    service,repo,invited,token,binding=phone_fixture(database)
    with psycopg.connect(database[0]) as owner:
        owner.execute("UPDATE iam.admin_users SET display_name='Changed since invitation' WHERE user_id=%s",(invited['user_id'],))
    with pytest.raises(MetadataRepositoryError):
        service.accept(token,binding,invited['invitation_id'])
    assert not repo.get_user(invited['user_id']).roles
    with psycopg.connect(database[0]) as owner:
        assert owner.execute('SELECT accepted_at FROM iam.phone_invitations WHERE invitation_id=%s',(invited['invitation_id'],)).fetchone()[0] is None


def test_expired_phone_base_is_not_restored_when_reinvited_to_another_base(database):
    import time
    import psycopg
    service,repo,invited,token,binding = phone_fixture(database,valid_until=datetime.now(UTC)+timedelta(seconds=2))
    assert service.accept(token,binding,invited['invitation_id'])['status']=='READY'
    time.sleep(2.1)
    assert not repo.get_user(invited['user_id']).station_scopes
    next_base=str(uuid4())
    with psycopg.connect(database[0]) as owner:
        owner.execute("INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) VALUES(%s,%s,%s,'Later base','CROP')",(next_base,database[1],next_base))
    later,later_repo,later_invite,later_token,later_binding = phone_fixture(database,phone=service.test_phone,station_id=next_base)
    assert later.accept(later_token,later_binding,later_invite['invitation_id'])['status']=='READY'
    assert later_repo.get_user(later_invite['user_id']).station_scopes==frozenset({next_base})


def test_preserving_rollback_and_reapplication(database):
    import psycopg
    with psycopg.connect(database[0],autocommit=True) as owner:
        count=owner.execute('SELECT count(*) FROM iam.user_roles').fetchone()[0]
        for name in ('028_unified_user_onboarding_rollback.sql','027_admin_direct_role_assignment_rollback.sql'):
            owner.execute(sql_file(ROOT/'sql/postgresql/migrations'/name))
        assert owner.execute("SELECT status FROM iam.schema_migrations WHERE migration_key='027_admin_direct_role_assignment'").fetchone()[0]=='ROLLED_BACK_PRESERVED'
        assert owner.execute('SELECT count(*) FROM iam.user_roles').fetchone()[0]==count
        assert not owner.execute("SELECT has_column_privilege('huahai_admin_rpc_owner','iam.admin_users','status','UPDATE')").fetchone()[0]
        for name in ('027_admin_direct_role_assignment.sql','028_unified_user_onboarding.sql'):
            owner.execute(sql_file(ROOT/'sql/postgresql/migrations'/name))
        assert not owner.execute("SELECT has_function_privilege('huahai_admin_login','admin_rpc.complete_named_admin_role_request(uuid,timestamptz,jsonb)','EXECUTE')").fetchone()[0]


def test_concurrent_holder_acceptance_applies_one_role_binding(database):
    from concurrent.futures import ThreadPoolExecutor
    import psycopg
    service,repo,invited,token,binding=phone_fixture(database)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda _:service.accept(token,binding,invited['invitation_id']),range(2)))
    assert all(result['status']=='READY' for result in results)
    with psycopg.connect(database[0]) as owner:
        assert owner.execute('SELECT count(*) FROM iam.change_request_applications WHERE request_id=%s',(invited['change_request_id'],)).fetchone()[0]==1
        assert owner.execute('SELECT count(*) FROM iam.user_roles WHERE user_id=%s',(invited['user_id'],)).fetchone()[0]==1
