"""Real protected-RPC V2 latest/history and station scope regression."""
from datetime import UTC,datetime,timedelta
from uuid import uuid4
import time

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_screen_auto_publication import accepted as accepted, sample
from test_gateway_onboarding import setup as setup
from test_mqtt_admin_postgres import db as db

from huahai_iot_admin.models import AdminSession
from huahai_iot_admin.postgres_repository import PostgresAdminRepository
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.security import hash_admin_password

@pytest.fixture
def reader(db,accepted,request):
    with psycopg.connect(db[0]) as connection:
        station=accepted[0]
        organization=connection.execute('SELECT organization_id FROM iot.stations WHERE station_id=%s',(station,)).fetchone()[0]
        uid=connection.execute("INSERT INTO iam.admin_users(login_name,display_name,password_hash,status,mfa_status) VALUES(%s,'Scoped telemetry viewer',%s,'ACTIVE','NOT_ENROLLED') RETURNING user_id",('reader-'+uuid4().hex,hash_admin_password('test-only-unified-read'))).fetchone()[0]
        connection.execute("INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles WHERE role_code='VIEWER'",(uid,))
        connection.execute('INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)',(uid,organization))
        connection.execute('INSERT INTO iam.user_station_scopes(user_id,station_id) VALUES(%s,%s)',(uid,station))
        if getattr(request, 'param', False):
            other, other_org = connection.execute(
                "SELECT station_id,organization_id FROM iot.stations WHERE station_id<>%s AND status='ACTIVE' LIMIT 1",
                (station,),
            ).fetchone()
            connection.execute('INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s) ON CONFLICT DO NOTHING', (uid, other_org))
            connection.execute('INSERT INTO iam.user_station_scopes(user_id,station_id) VALUES(%s,%s)', (uid, other))
        version=connection.execute('SELECT version FROM iam.admin_users WHERE user_id=%s',(uid,)).fetchone()[0]
    repo=PostgresAdminRepository(connect_factory=lambda:psycopg.connect(db[1]))
    now=datetime.now(UTC)
    session=AdminSession(session_id=str(uuid4()),family_id=str(uuid4()),user_id=str(uid),user_version=version,
        token_hash=uuid4().hex*2,csrf_hash=uuid4().hex*2,issued_at=now,last_seen_at=now,
        idle_expires_at=now+timedelta(hours=1),absolute_expires_at=now+timedelta(hours=2),auth_time=now,mfa_assurance=False)
    repo.create_session(session)
    repo._current_token_hash.set(session.token_hash)
    return repo,str(organization),str(uid)

def query(reader,accepted,*,target=None,latest=True,metric=41206,gateway=None,channel=None):
    repo,organization,_=reader
    since=int((datetime.now(UTC)-timedelta(hours=1)).timestamp()*1000)
    until=int((datetime.now(UTC)+timedelta(minutes=1)).timestamp()*1000)
    return repo._protected_rpc('telemetry.read','SELECT admin_rpc.telemetry_channel_query(%s::uuid,%s,%s,%s,%s,%s::uuid,%s)',
        (target or accepted[0],metric,None if latest else since,None if latest else until,latest,gateway,channel),
        organization_id=organization,station_id=accepted[0])

def test_v2_latest_and_history_expose_real_values_without_fake_sensor_identity(db,accepted,reader):
    sample(db,accepted)
    assert query(reader,accepted)==[]
    first=sample(db,accepted,state='STORED')
    sample(db,accepted,state='STORED')
    rows=query(reader,accepted)
    assert len(rows)==1 and rows[0]['original']['value_text']=='4.19'
    assert rows[0]['sensor_id'] is None and rows[0]['observation_event_id'] is None
    assert rows[0]['correction_eligible'] is False and rows[0]['storage_source']=='CHANNEL_DURABLE_PROJECTION'
    assert rows[0]['channel_id']==accepted[4] and rows[0]['modbus_address']==1
    assert 'raw_frame_hex' not in rows[0] and 'message_id' not in rows[0]
    assert rows[0]['original']['quality']=='SUSPECT'
    history=query(reader,accepted,latest=False,gateway=accepted[1],channel=accepted[4])
    assert len(history)==2 and all(row['station_id']==accepted[0] for row in history)

def test_query_plan_setting_is_rpc_scoped_and_does_not_grant_table_access(db,accepted,reader):
    with psycopg.connect(db[0]) as c:
        setting=c.execute("SELECT proconfig FROM pg_proc WHERE oid='admin_rpc.telemetry_channel_query(uuid,integer,bigint,bigint,boolean,uuid,text)'::regprocedure").fetchone()[0]
        assert 'plan_cache_mode=force_generic_plan' in setting
        assert 'jit=off' in setting
        oid=c.execute("SELECT 'iot.channel_ingest'::regclass::oid").fetchone()[0]
    with psycopg.connect(db[1]) as c:
        assert c.execute("SELECT current_setting('plan_cache_mode')").fetchone()[0]=='auto'
        assert c.execute("SELECT has_table_privilege(current_user,%s,'SELECT')",(oid,)).fetchone()[0] is False
    sample(db,accepted,state='STORED')
    assert len(query(reader,accepted))==1

def test_no_cross_station_query_even_when_other_uuid_is_supplied(db,accepted,reader):
    sample(db,accepted,state='STORED')
    with psycopg.connect(db[0]) as connection:
        other=connection.execute('SELECT station_id FROM iot.stations WHERE station_id<>%s LIMIT 1',(accepted[0],)).fetchone()[0]
    with pytest.raises(MetadataRepositoryError) as error:
        query(reader,accepted,target=str(other))
    assert error.value.reason_code=='RESOURCE_NOT_FOUND'

def test_expired_station_scope_fails_closed(db,accepted,reader):
    sample(db,accepted,state='STORED')
    with psycopg.connect(db[0]) as connection:
        connection.execute("UPDATE iam.user_station_scopes SET valid_until=now()+interval '1 second' WHERE user_id=%s",(reader[2],))
    time.sleep(1.1)
    with pytest.raises(MetadataRepositoryError):
        query(reader,accepted)

def test_metric_and_wrong_gateway_filters_do_not_leak_other_rows(db,accepted,reader):
    sample(db,accepted,state='STORED')
    assert query(reader,accepted,metric=41301)==[]
    with pytest.raises(MetadataRepositoryError) as error:
        query(reader,accepted,latest=False,gateway=str(uuid4()),channel=accepted[4])
    assert error.value.reason_code=='RESOURCE_NOT_FOUND'

def test_pending_new_config_does_not_hide_reported_old_binding(db,accepted,reader):
    sample(db,accepted,state='STORED')
    with psycopg.connect(db[0]) as connection:
        connection.execute("UPDATE iot.sensor_configuration_state SET desired_revision=2,sync_status='WAITING_DEVICE' WHERE gateway_id=%s",(accepted[1],))
    assert len(query(reader,accepted))==1


def test_batched_latest_keeps_real_rpc_station_isolation(db, accepted, reader):
    from types import SimpleNamespace
    from huahai_iot_admin.tdengine_repository import PostgresTdengineAdminRepository
    sample(db, accepted, state='STORED')
    repo = PostgresTdengineAdminRepository(tdengine_query=None, connect_factory=reader[0]._connect)
    repo._current_token_hash.set(reader[0]._current_token_hash.get())
    stations = {accepted[0]: SimpleNamespace(organization_id=reader[1])}
    assert repo._channel_project(stations) == query(reader, accepted)
    with psycopg.connect(db[0]) as c:
        other = str(c.execute('SELECT station_id FROM iot.stations WHERE station_id<>%s LIMIT 1', (accepted[0],)).fetchone()[0])
    stations[other] = SimpleNamespace(organization_id=reader[1])
    with pytest.raises(MetadataRepositoryError) as error:
        repo._channel_project(stations)
    assert error.value.reason_code == 'RESOURCE_NOT_FOUND'


@pytest.mark.parametrize('reader', [True], indirect=True)
def test_batch_matches_individual_queries_for_two_authorized_stations(db, accepted, reader):
    from huahai_iot_admin.tdengine_repository import PostgresTdengineAdminRepository
    sample(db, accepted, state='STORED')
    original = reader[0]
    stations = {row.station_id: row for row in original.list_stations()}
    assert len(stations) == 2
    repo = PostgresTdengineAdminRepository(tdengine_query=None, connect_factory=original._connect)
    repo._current_token_hash.set(original._current_token_hash.get())
    expected = []
    for sid, station in sorted(stations.items()):
        expected.extend(original._protected_rpc(
            'telemetry.read', 'SELECT admin_rpc.telemetry_channel_query(%s::uuid,NULL,NULL,NULL,true,NULL,NULL)',
            (sid,), organization_id=station.organization_id, station_id=sid,
        ))
    assert repo._channel_project(stations) == expected


@pytest.mark.parametrize('reader', [True], indirect=True)
def test_catalog_batches_each_original_scope_check_and_rejects_foreign_station(db, accepted, reader):
    from types import SimpleNamespace
    from huahai_iot_admin.tdengine_repository import PostgresTdengineAdminRepository
    original = reader[0]
    repo = PostgresTdengineAdminRepository(tdengine_query=None, connect_factory=original._connect)
    repo._current_token_hash.set(original._current_token_hash.get())
    allowed = original.list_stations()
    ids = frozenset(row.station_id for row in allowed)
    assert len(ids) == 2
    assert set(repo._authorized_catalog(ids)[0]) == ids
    with psycopg.connect(db[0]) as c:
        other, org = c.execute(
            'SELECT station_id,organization_id FROM iot.stations WHERE NOT station_id=ANY(%s::uuid[]) LIMIT 1',
            (list(ids),),
        ).fetchone()
    repo.list_stations = lambda: allowed + [SimpleNamespace(station_id=str(other), organization_id=str(org))]
    with pytest.raises(MetadataRepositoryError) as error:
        repo._authorized_catalog(ids | {str(other)})
    assert error.value.reason_code == 'SCOPE_FORBIDDEN'
