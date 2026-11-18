"""173当前读取早停：真实IAM/归属管线，限显式本机审计库。"""
# ruff: noqa: F811,F401 -- 复用同一受控数据库场景。
from pathlib import Path
from datetime import timedelta
import hashlib
import json
import time

import pytest
from psycopg.types.json import Jsonb
from uuid import uuid4
import test_pond_latest_admin_postgres as baseline
from test_pond_latest_admin_postgres import (
    current_scene, collection_scene, maps_scene, isolated_scene, store,
    installed_latest as installed_172,
)
from test_pond_maps_postgres import guarded_connections

ROOT = Path(__file__).resolve().parents[2]
ART = ROOT / '.local/latest-early-stop-20261111'
RPC = 'admin_rpc.pond_channel_latest_telemetry(uuid,uuid,text,integer)'
HELPER = 'farm.collection_current_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer)'
UP = ROOT / 'sql/postgresql/farm/173_current_channel_early_stop.sql'
DOWN = ROOT / 'sql/postgresql/farm/rollback/173_current_channel_early_stop.sql'


@pytest.fixture(scope='module', autouse=True)
def installed_173(installed_172):
    owner, _ = guarded_connections()
    with owner() as c:
        before = c.execute('SELECT pg_get_functiondef(%s::regprocedure),proowner,proacl::text,proconfig FROM pg_proc WHERE oid=%s::regprocedure', (RPC, RPC)).fetchone()
        history = c.execute('SELECT farm._history_contract_ok(),farm._history_contract_hash()').fetchone()
    applied = False
    try:
        with owner() as c:
            c.execute(UP.read_text())
            applied = True
            assert c.execute('SELECT farm._history_contract_ok(),farm._history_contract_hash()').fetchone() == history
            assert c.execute('SELECT proowner,proacl::text,proconfig FROM pg_proc WHERE oid=%s::regprocedure', (RPC,)).fetchone() == before[1:]
            props = c.execute('SELECT proowner::regrole::text,prosecdef,provolatile,proconfig FROM pg_proc WHERE oid=%s::regprocedure', (HELPER,)).fetchone()
            assert props == ('huahai_farm_iot_read_owner', True, 's', ['search_path=pg_catalog, farm, iot', 'plan_cache_mode=force_generic_plan', 'jit=off'])
            assert c.execute("SELECT has_function_privilege('huahai_admin_data_rpc_owner',%s,'EXECUTE'),has_function_privilege('huahai_admin_login',%s,'EXECUTE'),has_function_privilege('huahai_farm_runtime',%s,'EXECUTE')", (HELPER, HELPER, HELPER)).fetchone() == (True, False, False)
            after = c.execute('SELECT pg_get_functiondef(%s::regprocedure)', (RPC,)).fetchone()[0]
        yield before[0], after
    finally:
        if applied:
            with owner() as c:
                c.execute(DOWN.read_text())
                assert c.execute('SELECT pg_get_functiondef(%s::regprocedure),proowner,proacl::text,proconfig FROM pg_proc WHERE oid=%s::regprocedure', (RPC, RPC)).fetchone() == before
                assert c.execute('SELECT to_regprocedure(%s) IS NULL', (HELPER,)).fetchone()[0]
                assert c.execute('SELECT farm._history_contract_ok(),farm._history_contract_hash()').fetchone() == history


@pytest.mark.parametrize('check', [
    baseline.test_latest_matches_current_selector_preserves_bad_suspect_and_skips_wrong_binding,
    baseline.test_desired_not_applied_uses_reported_then_no_new_sample_is_not_zero,
    baseline.test_new_physical_asset_same_channel_cannot_reuse_old_probe,
    baseline.test_move_preserves_technical_identity_and_denies_old_or_foreign_pond,
])
def test_original_current_semantics(current_scene, check):
    check(current_scene)


def test_invalid_newer_events_do_not_hide_latest_bad_value(current_scene):
    s = current_scene
    valid = store(s, s.now-timedelta(minutes=2), None, quality='BAD')
    for i in range(30):
        store(s, s.now-timedelta(seconds=10+i), 999, binding=999)
    rows = baseline.read(s)
    assert len(rows) == 1 and rows[0]['event_id'] == valid
    assert rows[0]['value'] is None and rows[0]['quality'] == 'BAD'


def test_complete_plan_stops_after_valid_events(current_scene, installed_173):
    s = current_scene
    scene = s.scene
    gw = scene.gateways[0]
    expected = [store(s, s.now-timedelta(seconds=20), 6.6), store(s, s.now-timedelta(seconds=20), None, channel=1, quality='BAD')]
    store(s, s.now-timedelta(seconds=5), 999, binding=999)
    with scene.s.owner() as c:
        frozen = c.execute('SELECT frozen FROM iot.channel_ingest WHERE event_id=ANY(%s::uuid[]) ORDER BY event_id', (expected,)).fetchall()
        values = []
        for (base,) in frozen:
            for n in range(1500):
                event = str(uuid4())
                ms = int((s.now-timedelta(seconds=30+n)).timestamp()*1000)
                values.append((event, gw, scene.s.ids['a'], event, 'a'*64, Jsonb({**base, 'value': n/100}), 'early-stop-'+event, ms, ms))
        with c.cursor() as cur:
            cur.executemany("INSERT INTO iot.channel_ingest(event_id,gateway_id,station_id,message_id,payload_hash,canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state,stored_at) VALUES(%s,%s,%s,%s,%s,'{}',%s,%s,%s,%s,'STORED',now())", values)
    plans = []
    def notice(diagnostic):
        text = diagnostic.message_primary
        if '{' not in text:
            return
        plan = json.loads(text[text.index('{'):])
        if 'WITH gateway_scope' in plan.get('Query Text', ''):
            plans.append(plan)
    def nodes(node):
        yield node
        for child in node.get('Plans', []):
            yield from nodes(child)
    results = []
    with scene.s.owner() as c:
        try:
            history = c.execute('SELECT farm._history_contract_ok(),farm._history_contract_hash()').fetchone()
            c.execute("LOAD 'auto_explain'")
            c.add_notice_handler(notice)
            for setting in ("auto_explain.log_min_duration=0", "auto_explain.log_analyze=on", "auto_explain.log_timing=off", "auto_explain.log_nested_statements=on", "auto_explain.log_buffers=on", "auto_explain.log_format=json", "auto_explain.log_level=notice", "log_min_messages=warning", "statement_timeout='6000ms'", "jit=off"):
                c.execute('SET LOCAL '+setting)
            for variant, definition in zip(('before', 'after'), installed_173):
                c.execute('SET LOCAL SESSION AUTHORIZATION DEFAULT')
                c.execute(definition)
                c.execute('SET LOCAL SESSION AUTHORIZATION huahai_admin_login')
                c.execute("SELECT iam.authorize_request(%s,'telemetry.read',NULL,NULL)", (s.repo._current_token_hash.get(),))
                plans.clear()
                started = time.monotonic()
                rows = c.execute('SELECT admin_rpc.pond_channel_latest_telemetry(%s,%s,NULL,200)', (scene.s.ids['ua'], gw)).fetchone()[0]
                seconds = time.monotonic()-started
                assert len(plans) == 1
                all_nodes = list(nodes(plans[0]['Plan']))
                scans = [{k: n.get(k) for k in ('Actual Rows', 'Actual Loops', 'Shared Hit Blocks', 'Shared Read Blocks')} for n in all_nodes if n.get('Index Name') == 'collection_channel_latest_verified_scan']
                sorts = [n['Node Type'] for n in all_nodes if n.get('Node Type') in ('Sort', 'Incremental Sort') and n.get('Actual Loops', 0)>0]
                results.append(dict(variant=variant, seconds=round(seconds, 4), rows=rows, scans=scans, sorts=sorts))
                (ART/('173-'+variant+'-plan.json')).write_text(json.dumps(plans[0], indent=2)+'\n')
            assert results[0]['rows'] == results[1]['rows']
            assert {r['event_id'] for r in results[1]['rows']} == set(expected)
            assert max(n['Actual Rows'] for n in results[0]['scans'])>1000
            assert max(n['Actual Rows'] for n in results[1]['scans'])<8
            assert results[1]['sorts'] == []
            c.execute('SET LOCAL SESSION AUTHORIZATION DEFAULT')
            assert c.execute('SELECT farm._history_contract_ok(),farm._history_contract_hash()').fetchone() == history
            for result in results:
                result['data_sha'] = hashlib.sha256(json.dumps(result.pop('rows'), sort_keys=True).encode()).hexdigest()
            (ART/'173-performance.json').write_text(json.dumps(results, indent=2)+'\n')
        finally:
            c.rollback()
