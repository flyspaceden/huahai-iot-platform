"""Isolated rehearsal for station-scoped, fixed-template automatic initialization."""
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

from huahai_iot_admin.models import AdminSession
from huahai_iot_admin.postgres_repository import PostgresAdminRepository
from huahai_iot_admin.water_monitor import PostgresMonitorStore
from test_disease_demo_postgres import read_sql, test_water_monitor_migration_scope_cas_and_config_history as rehearse_prior

ROOT = Path(__file__).resolve().parents[2]


def test_defaults_initialize_own_channels_once_and_keep_manual_rules():
    dsn = os.environ.get('WATER_MONITOR_TEST_DSN')
    if not dsn:
        pytest.skip('isolated WATER_MONITOR_TEST_DSN required')
    assert conninfo_to_dict(dsn)['dbname'].startswith('huahai_disease_demo_test_water_')
    rehearse_prior()
    with psycopg.connect(dsn, autocommit=True) as db:
        org, original = db.execute("SELECT organization_id,station_id FROM iot.stations WHERE station_code='aquaculture_station_01'").fetchone()
        actor = db.execute("SELECT user_id FROM iam.admin_users WHERE login_name='disease-demo-manager'").fetchone()[0]
        new = db.execute("INSERT INTO iot.stations(organization_id,station_code,name,station_type,status,source_type) VALUES(%s,%s,'New water base','AQUACULTURE','INACTIVE','DEVICE') RETURNING station_id", (org, uuid4().hex)).fetchone()[0]
        db.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (new,))
        gateway = db.execute("INSERT INTO iot.gateways(station_id,gateway_code,node_id,serial_no,auth_status) VALUES(%s,%s,%s,%s,'PENDING') RETURNING gateway_id", (new, uuid4().hex, uuid4().hex, uuid4().hex)).fetchone()[0]
        # Only the catalog adapter is stubbed; permissions and all initializer SQL are real.
        db.execute('CREATE TABLE public.water_default_catalog(station_id uuid PRIMARY KEY, channels jsonb)')
        db.execute("CREATE FUNCTION admin_rpc.screen_channels(target uuid) RETURNS jsonb LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $$ SELECT coalesce((SELECT channels FROM public.water_default_catalog WHERE station_id=target),'[]'::jsonb) $$")
        db.execute('GRANT EXECUTE ON FUNCTION admin_rpc.screen_channels(uuid) TO huahai_admin_data_rpc_owner')
        channels = [{ 'channel_id': str(uuid4()), 'gateway_id': str(gateway), 'metric_code': code, 'unit': unit, 'config_revision': 1, 'binding_revision': 1} for code, unit in [(41201, '℃'), (41202, '—'), (41204, 'μS/cm'), (41206, 'mg/L')]]
        db.execute('INSERT INTO public.water_default_catalog VALUES(%s,%s)', (new, Jsonb(channels)))
        sql = read_sql(ROOT/'sql/postgresql/migrations/025_water_monitor_defaults.sql')
        db.execute(sql); db.execute(sql)
    parsed = conninfo_to_dict(dsn)
    login = make_conninfo(**{**parsed, 'user': 'huahai_admin_login', 'password': 'disease-demo-test-only'})
    repo = PostgresAdminRepository(connect_factory=lambda: psycopg.connect(login))
    now = datetime.now(UTC)
    token = uuid4().hex * 2
    repo.create_session(AdminSession(session_id=str(uuid4()),family_id=str(uuid4()),user_id=str(actor),user_version=1,token_hash=token,csrf_hash='c'*64,issued_at=now,last_seen_at=now,idle_expires_at=now+timedelta(minutes=15),absolute_expires_at=now+timedelta(hours=8),auth_time=now,mfa_assurance=True))
    repo.resolve_session(token, now)
    store = PostgresMonitorStore(repo)
    station = SimpleNamespace(station_id=str(new), organization_id=str(org))
    initial = store.initialize(station)
    assert initial['version'] == 1 and len(initial['config']['rules']) == 4
    rules = {r['metric_code']: r for r in initial['config']['rules']}
    assert rules[41202]['minimum'] == 6.5 and rules[41202]['maximum'] == 8.5
    assert rules[41206]['minimum'] == 5 and rules[41204]['maximum'] is None
    assert all(r['binding']['gateway_id'] == str(gateway) for r in rules.values())
    assert store.initialize(station) == initial
    original_station = SimpleNamespace(station_id=str(original), organization_id=str(org))
    saved = store.read(original_station)
    assert saved['config']['enabled'] is False
    assert store.initialize(original_station) == saved
    # A foreign gateway or ambiguous measurement must never be chosen automatically.
    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute('DELETE FROM iot.water_monitor_commissioning WHERE station_id=%s', (new,))
        foreign_gateway = db.execute('SELECT gateway_id FROM iot.gateways WHERE station_id=%s LIMIT 1', (original,)).fetchone()[0]
        changed = [*channels, {**channels[1], 'channel_id': str(uuid4())}]
        changed[0] = {**changed[0], 'gateway_id': str(foreign_gateway)}
        changed[2] = {**changed[2], 'unit': 'mS/cm'}
        db.execute('UPDATE public.water_default_catalog SET channels=%s WHERE station_id=%s', (Jsonb(changed), new))
    filtered = store.initialize(station)
    assert [r['metric_code'] for r in filtered['config']['rules']] == [41206]
    # Without a capability context the login role cannot initialize anything.
    with psycopg.connect(login, autocommit=True) as db:
        with pytest.raises(psycopg.Error):
            db.execute('SELECT admin_rpc.water_monitor_initialize(%s)', (new,))
