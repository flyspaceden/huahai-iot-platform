"""139真实DDL/解析器对照；仅显式审计库的新合成公司，不替换解析器为stub。"""

# ruff: noqa: F811 -- 显式导入受控fixture。

import hashlib
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_collection_postgres import collection_scene  # noqa: F401
from test_collection_reads_postgres import reads_scene, register, store  # noqa: F401
from test_legacy_pond_import_postgres import IMPORTER, document, import_scene  # noqa: F401
from test_pond_maps_postgres import guarded_connections, iam_client, isolated_scene, maps_scene  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
SIGNATURE = "farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer)"
SCREEN_SIGNATURE = "farm.screen_pond_channel_rows(uuid,bigint,bigint,boolean,uuid,text,integer)"
MIGRATION = ROOT / "sql/postgresql/farm/139_collection_read_candidates.sql"


def expected_bodies():
    source = MIGRATION.read_text()
    assert source.count("$read$") == source.count("$screen$") == 2
    return {SIGNATURE: source.split("$read$")[1], SCREEN_SIGNATURE: source.split("$screen$")[1]}


def actual_bodies(c):
    return {
        signature: c.execute(
            "SELECT prosrc FROM pg_proc WHERE oid=%s::regprocedure", (signature,)
        ).fetchone()[0]
        for signature in (SIGNATURE, SCREEN_SIGNATURE)
    }


def assert_current_bodies(c):
    assert actual_bodies(c) == expected_bodies(), "实际函数体与当前139迁移不一致，不能使用旧函数验证新候选"


@pytest.fixture(scope="module", autouse=True)
def installed_candidates():
    owner, _ = guarded_connections()
    with owner() as c:
        original = c.execute("SELECT pg_get_functiondef(%s::regprocedure)", (SIGNATURE,)).fetchone()[0]
        if actual_bodies(c) != expected_bodies():
            assert hashlib.md5(original.strip().encode()).hexdigest() == "58b595d059e55bd86d4e05c04854b946"
            screen_original = c.execute(
                "SELECT pg_get_functiondef(%s::regprocedure)", (SCREEN_SIGNATURE,)
            ).fetchone()[0]
            assert (
                hashlib.md5(screen_original.strip().encode()).hexdigest()
                == "c13a65ccda090df365ea07b6b018c8f3"
            )
            before = attributes(c)
            for signature in (SIGNATURE, SCREEN_SIGNATURE):
                name, params = signature.split("(", 1)
                definition = c.execute(
                    "SELECT pg_get_functiondef(%s::regprocedure)", (signature,)
                ).fetchone()[0]
                c.execute(
                    definition.replace("FUNCTION " + name + "(", "FUNCTION " + name + "_before_139(", 1)
                )
                c.execute(
                    "ALTER FUNCTION "
                    + name
                    + "_before_139("
                    + params
                    + " OWNER TO huahai_farm_iot_read_owner"
                )
                c.execute("REVOKE ALL ON FUNCTION " + name + "_before_139(" + params + " FROM PUBLIC")
            c.commit()
            c.execute(MIGRATION.read_text())
            assert before == attributes(c)
        assert_current_bodies(c)
        assert c.execute(
            "SELECT to_regprocedure(%s)",
            (SIGNATURE.replace("collection_channel_rows(", "collection_channel_rows_before_139("),),
        ).fetchone()[0]


def attributes(c):
    return [
        c.execute(
            "SELECT proowner,proacl,prosecdef,provolatile,proconfig,prolang "
            "FROM pg_proc WHERE oid=%s::regprocedure",
            (signature,),
        ).fetchone()
        for signature in (SIGNATURE, SCREEN_SIGNATURE)
    ]


def restore_baselines(c):
    for signature in (SIGNATURE, SCREEN_SIGNATURE):
        name, params = signature.split("(", 1)
        previous = name + "_before_139(" + params
        definition = c.execute("SELECT pg_get_functiondef(%s::regprocedure)", (previous,)).fetchone()[0]
        c.execute(definition.replace("FUNCTION " + name + "_before_139(", "FUNCTION " + name + "(", 1))


def transactional_migration():
    source = MIGRATION.read_text()
    assert source.count("\nBEGIN;\n") == source.count("\nCOMMIT;\n") == 1
    return source.replace("\nBEGIN;\n", "\n", 1).replace("\nCOMMIT;\n", "\n", 1)


@pytest.mark.parametrize("signature", [SIGNATURE, SCREEN_SIGNATURE])
def test_installed_marker_cannot_accept_stale_function_body(signature):
    owner, _ = guarded_connections()
    with owner() as c, c.transaction(force_rollback=True):
        definition = c.execute("SELECT pg_get_functiondef(%s::regprocedure)", (signature,)).fetchone()[0]
        c.execute(definition.replace("AS $function$\n", "AS $function$\n-- stale candidate\n", 1))
        assert "gateway_bounds AS MATERIALIZED" in actual_bodies(c)[SIGNATURE]
        with pytest.raises(AssertionError, match="实际函数体与当前139迁移不一致"):
            assert_current_bodies(c)


@pytest.mark.parametrize("prebuilt", [True, False])
def test_exact_prebuilt_index_is_reused_and_offline_missing_index_is_created(prebuilt):
    owner, _ = guarded_connections()
    with owner() as c, c.transaction(force_rollback=True):
        original_oid = c.execute(
            "SELECT 'iot.collection_channel_latest_verified_scan'::regclass::oid"
        ).fetchone()[0]
        before = attributes(c)
        restore_baselines(c)
        if not prebuilt:
            c.execute("DROP INDEX iot.collection_channel_latest_verified_scan")
        c.execute(transactional_migration())
        result_oid = c.execute(
            "SELECT 'iot.collection_channel_latest_verified_scan'::regclass::oid"
        ).fetchone()[0]
        assert (result_oid == original_oid) is prebuilt
        assert before == attributes(c)
        assert_current_bodies(c)


@pytest.mark.parametrize(
    "fault",
    ["wrong_table", "wrong_order", "wrong_direction", "wrong_predicate", "unique", "include", "not_index"],
)
def test_wrong_same_name_index_is_rejected_without_replacing_functions(fault):
    owner, _ = guarded_connections()
    with owner() as c, c.transaction(force_rollback=True):
        restore_baselines(c)
        previous = actual_bodies(c)
        c.execute("DROP INDEX iot.collection_channel_latest_verified_scan")
        table = "iot.channel_ingest"
        columns = (
            "gateway_id,(frozen->>'channel_id'),(frozen->>'config_revision'),"
            "observed_at_ms DESC,event_id DESC"
        )
        predicate = "state='STORED' AND stored_at IS NOT NULL"
        if fault == "not_index":
            c.execute("CREATE TABLE iot.collection_channel_latest_verified_scan(id integer)")
        else:
            if fault == "wrong_table":
                c.execute("CREATE TABLE iot.collection139_index_fixture(LIKE iot.channel_ingest)")
                table = "iot.collection139_index_fixture"
            elif fault == "wrong_order":
                columns = (
                    "gateway_id,(frozen->>'config_revision'),(frozen->>'channel_id'),"
                    "observed_at_ms DESC,event_id DESC"
                )
            elif fault == "wrong_direction":
                columns = columns.replace("observed_at_ms DESC", "observed_at_ms ASC")
            elif fault == "wrong_predicate":
                predicate = "state='STORED'"
            c.execute(
                "CREATE "
                + ("UNIQUE " if fault == "unique" else "")
                + "INDEX collection_channel_latest_verified_scan ON "
                + table
                + " ("
                + columns
                + ")"
                + (" INCLUDE(station_id)" if fault == "include" else "")
                + " WHERE "
                + predicate
            )
        existing_oid = c.execute(
            "SELECT 'iot.collection_channel_latest_verified_scan'::regclass::oid"
        ).fetchone()[0]
        with pytest.raises(psycopg.errors.RaiseException, match="同名预建索引"), c.transaction():
            c.execute(transactional_migration())
        assert actual_bodies(c) == previous
        assert (
            c.execute("SELECT 'iot.collection_channel_latest_verified_scan'::regclass::oid").fetchone()[0]
            == existing_oid
        )


def context(c, scene):
    c.execute(
        "SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true)",
        (scene.s.ids["user"], scene.s.ids["org"]),
    )


def rows(c, scene, *, before=False, screen=False, latest=True, unit=None, start=None, end=None, metric=41206):
    name = "screen_pond_channel_rows" if screen else "collection_channel_rows"
    if before:
        name += "_before_139"
    args = (unit or scene.s.ids["ua"], start, end, latest, None, None, metric)
    if not screen:
        args = (scene.s.ids["a"],) + args
    query = (
        "SELECT to_jsonb(r) FROM farm." + name + "(" + ",".join(["%s"] * len(args)) + ") r ORDER BY event_id"
    )
    return [row[0] for row in c.execute(query, args)]


def test_managed_current_history_invalid_newest_and_pre_plan_actual_history_match_baseline(reads_scene):
    scene, now = reads_scene, datetime.now(UTC)
    register(scene, now - timedelta(days=7))
    store(scene, now - timedelta(days=6), 3.2)
    store(scene, now - timedelta(days=1), 6.4)
    store(scene, now - timedelta(seconds=10), 9.9, binding=999)
    with scene.s.owner() as c:
        context(c, scene)
        author = c.execute(
            "SELECT created_by FROM iot.sensor_configuration_versions WHERE gateway_id=%s AND revision=1",
            (scene.gateways[0],),
        ).fetchone()[0]
        c.execute(
            "INSERT INTO farm.gateway_pond_targets(organization_id,station_id,unit_id,gateway_id,"
            "recorded_at,recorded_by) VALUES(%s,%s,%s,%s,%s,%s)",
            (
                scene.s.ids["org"],
                scene.s.ids["a"],
                scene.s.ids["ua"],
                scene.gateways[0],
                now - timedelta(days=2),
                author,
            ),
        )
        for latest in (True, False):
            options = {
                "latest": latest,
                "start": int((now - timedelta(days=8)).timestamp() * 1000),
                "end": int(now.timestamp() * 1000),
            }
            expected = rows(c, scene, before=True, **options)
            assert rows(c, scene, **options) == expected
            if latest:
                assert [row["frozen"]["value"] for row in expected] == [6.4]
            else:
                assert sorted(row["frozen"]["value"] for row in expected) == [3.2, 6.4]
            assert all(row["frozen"]["control_eligible"] is False for row in expected)
        c.rollback()


def test_managed_return_without_new_sample_and_history_are_unchanged(reads_scene):
    scene, now = reads_scene, datetime.now(UTC)
    register(scene, now - timedelta(days=7))
    store(scene, now - timedelta(days=6), 3.2)
    scene.deploy(scene.gateways[0], scene.s.ids["ua2"], now - timedelta(days=4))
    scene.deploy(scene.gateways[0], scene.s.ids["ua"], now - timedelta(days=2))
    with scene.s.owner() as c:
        context(c, scene)
        assert rows(c, scene) == rows(c, scene, before=True) == []
        options = {
            "latest": False,
            "start": int((now - timedelta(days=8)).timestamp() * 1000),
            "end": int(now.timestamp() * 1000),
        }
        assert rows(c, scene, **options) == rows(c, scene, before=True, **options)
        assert len(rows(c, scene, **options)) == 1


def bulk(scene, c, start, count, channel_index=0, epoch=1):
    device = scene.payloads[scene.gateways[0]]["config"]["devices"][0]
    channel = device["channels"][channel_index]
    output = device["template"]["outputs"][channel_index]
    body = {
        "gateway_id": scene.gateways[0],
        "station_id": scene.s.ids["a"],
        "node_id": scene.payloads[scene.gateways[0]]["config"]["node_id"],
        "config_epoch": epoch,
        "config_revision": 1,
        "binding_revision": 1,
        "asset_id": device["asset_id"],
        "point_id": device["point_id"],
        "channel_id": channel["channel_id"],
        "metric_code": output["metric_code"],
        "unit": output["unit"],
        "quality": "SUSPECT",
        "source_type": "TEST_GENERATOR",
        "calibration_state": "UNVERIFIED",
        "control_eligible": False,
        "interval_seconds": 30,
    }
    prefix = uuid4().hex
    c.execute(
        "INSERT INTO iot.channel_ingest(event_id,gateway_id,station_id,message_id,payload_hash,"
        "canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state,stored_at) "
        "SELECT gen_random_uuid(),%s,%s,%s||n::text,%s,'{}',%s::jsonb||jsonb_build_object('value',n,"
        "'observed_at_ms',%s+n*30000),%s,%s+n*30000,%s+n*30000,'STORED',now() "
        "FROM generate_series(1,%s) n",
        (
            scene.gateways[0],
            scene.s.ids["a"],
            prefix,
            "a" * 64,
            Jsonb(body),
            start,
            hashlib.sha256(prefix.encode()).hexdigest(),
            start,
            start,
            count,
        ),
    )


def calls(c):
    return c.execute(
        "SELECT coalesce(sum(calls),0) FROM pg_stat_xact_user_functions "
        "WHERE funcname='resolve_collection_source'"
    ).fetchone()[0]


def scanned(plan):
    count = 0
    if plan.get("Relation Name") == "channel_ingest":
        count += plan["Actual Rows"] + plan.get("Rows Removed by Filter", 0)
    return count + sum(scanned(child) for child in plan.get("Plans", []))


def test_current_managed_stream_stops_after_complete_proof_without_resolving_all_history(reads_scene):
    scene, now = reads_scene, datetime.now(UTC)
    register(scene, now - timedelta(days=7))
    with scene.s.owner() as c:
        context(c, scene)
        bulk(scene, c, int((now - timedelta(days=6)).timestamp() * 1000), 1500)
        bulk(scene, c, int((now - timedelta(days=3)).timestamp() * 1000), 1500, 1)
        c.execute("ANALYZE iot.channel_ingest")
        c.execute("SET LOCAL track_functions='all'")
        old_count = calls(c)
        started = time.monotonic()
        expected = rows(c, scene, before=True, metric=None)
        baseline_seconds = time.monotonic() - started
        baseline_calls = calls(c) - old_count
        old_count = calls(c)
        started = time.monotonic()
        actual = rows(c, scene, metric=None)
        optimized_seconds = time.monotonic() - started
        optimized_calls = calls(c) - old_count
        assert actual == expected and len(actual) == 2
        assert baseline_calls >= 3000
        assert optimized_calls <= 4
        device = scene.payloads[scene.gateways[0]]["config"]["devices"][0]
        query = (
            "EXPLAIN (ANALYZE,FORMAT JSON) SELECT event_id FROM iot.channel_ingest "
            "WHERE gateway_id=%s AND frozen->>'channel_id'=%s AND frozen->>'config_revision'='1' "
            "AND state='STORED' AND stored_at IS NOT NULL "
            "ORDER BY observed_at_ms DESC,event_id DESC LIMIT 1"
        )
        params = (scene.gateways[0], device["channels"][0]["channel_id"])
        indexed = c.execute(query, params).fetchone()[0][0]["Plan"]
        # 只在本合成审计事务暂时撤掉新索引，回滚savepoint后立即恢复；保留全部原索引。
        with c.transaction(force_rollback=True):
            c.execute("DROP INDEX iot.collection_channel_latest_verified_scan")
            previous_indexes = c.execute(query, params).fetchone()[0][0]["Plan"]
        assert scanned(indexed) <= 2 and scanned(previous_indexes) >= 1500
        print(
            json.dumps(
                {
                    "baseline_seconds": baseline_seconds,
                    "optimized_seconds": optimized_seconds,
                    "baseline_resolver_calls": int(baseline_calls),
                    "optimized_resolver_calls": int(optimized_calls),
                    "previous_index_scanned": scanned(previous_indexes),
                    "new_index_scanned": scanned(indexed),
                }
            )
        )
        c.rollback()


def test_latest_checks_full_proof_before_limit_and_uses_uuid_for_same_time(reads_scene):
    scene, now = reads_scene, datetime.now(UTC)
    register(scene, now - timedelta(days=7))
    first = store(scene, now - timedelta(days=4), 5.6)
    with scene.s.owner() as c:
        context(c, scene)
        second = str(uuid4())
        c.execute(
            "INSERT INTO iot.channel_ingest(event_id,gateway_id,station_id,message_id,payload_hash,"
            "canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state,stored_at) "
            "SELECT %s,gateway_id,station_id,%s,payload_hash,canonical_payload,frozen,stream_key,"
            "storage_ts_ms+1,observed_at_ms,state,stored_at FROM iot.channel_ingest WHERE event_id=%s",
            (second, second, first),
        )
        bulk(scene, c, int((now - timedelta(days=2)).timestamp() * 1000), 12, epoch=0)
        expected = rows(c, scene, before=True)
        assert rows(c, scene) == expected
        assert [row["event_id"] for row in expected] == [max(first, second)]
        c.rollback()


def imported(scene):
    with scene.s.owner() as c:
        root = document(c, scene)
        IMPORTER.apply(c, root, IMPORTER.canonical_json_hash(root))
    return root


def test_legacy_current_is_unique_and_does_not_revive_after_a_b_a_without_new_samples(import_scene):
    scene, now = import_scene, datetime.now(UTC)
    old_event = store(scene, now - timedelta(days=1), 3.1)
    root = imported(scene)
    options = {"screen": True, "unit": root["unit_id"]}
    with scene.s.owner() as c:
        context(c, scene)
        assert rows(c, scene, **options) == rows(c, scene, before=True, **options)
        assert len(rows(c, scene, **options)) == 1
    new_event = store(scene, datetime.now(UTC), 6.7)
    with scene.s.owner() as c:
        context(c, scene)
        baseline = rows(c, scene, before=True, **options)
        assert {item["event_id"] for item in baseline} == {old_event, new_event}
        current = rows(c, scene, **options)
        assert [item["event_id"] for item in current] == [new_event]
        assert current[0]["frozen"]["control_eligible"] is False
    scene.deploy(scene.gateways[0], scene.s.ids["ua2"], datetime.now(UTC))
    scene.deploy(scene.gateways[0], root["unit_id"], datetime.now(UTC))
    with scene.s.owner() as c:
        context(c, scene)
        assert [item["event_id"] for item in rows(c, scene, before=True, **options)] == [old_event]
        assert rows(c, scene, **options) == []
        history = options | {
            "latest": False,
            "start": int((now - timedelta(days=2)).timestamp() * 1000),
            "end": int(datetime.now(UTC).timestamp() * 1000) + 1,
        }
        assert rows(c, scene, **history) == rows(c, scene, before=True, **history)
        assert {item["event_id"] for item in rows(c, scene, **history)} == {old_event, new_event}


def identity_calls(c):
    return c.execute(
        "SELECT coalesce(sum(calls),0) FROM pg_stat_xact_user_functions "
        "WHERE funcname='screen_pond_channel_identity'"
    ).fetchone()[0]


def test_legacy_current_stream_stops_after_full_identity_validation(import_scene):
    scene, now = import_scene, datetime.now(UTC)
    with scene.s.owner() as c:
        context(c, scene)
        bulk(scene, c, int((now - timedelta(days=3)).timestamp() * 1000), 1500)
        c.execute("ANALYZE iot.channel_ingest")
    root = imported(scene)
    options = {"screen": True, "unit": root["unit_id"]}
    with scene.s.owner() as c:
        context(c, scene)
        c.execute("SET LOCAL track_functions='all'")
        old_count = identity_calls(c)
        started = time.monotonic()
        expected = rows(c, scene, before=True, **options)
        baseline_seconds = time.monotonic() - started
        baseline_calls = identity_calls(c) - old_count
        old_count = identity_calls(c)
        started = time.monotonic()
        actual = rows(c, scene, **options)
        optimized_seconds = time.monotonic() - started
        optimized_calls = identity_calls(c) - old_count
        assert actual == expected and len(actual) == 1
        assert baseline_calls >= 1500 and optimized_calls <= 2
        print(
            json.dumps(
                {
                    "legacy_baseline_seconds": baseline_seconds,
                    "legacy_optimized_seconds": optimized_seconds,
                    "baseline_identity_calls": int(baseline_calls),
                    "optimized_identity_calls": int(optimized_calls),
                }
            )
        )


def test_no_plan_explicit_point_binding_keeps_legacy_current_and_history(import_scene):
    scene, now = import_scene, datetime.now(UTC)
    device = scene.payloads[scene.gateways[0]]["config"]["devices"][0]
    event = store(scene, now - timedelta(days=1), 4.4)
    with scene.s.owner() as c:
        context(c, scene)
        c.execute(
            "INSERT INTO farm.unit_point_bindings(organization_id,station_id,unit_id,point_id,valid_from) "
            "VALUES(%s,%s,%s,%s,%s)",
            (
                scene.s.ids["org"],
                scene.s.ids["a"],
                scene.s.ids["ua"],
                device["point_id"],
                now - timedelta(days=2),
            ),
        )
        assert not c.execute(
            "SELECT 1 FROM farm.gateway_pond_targets WHERE gateway_id=%s", (scene.gateways[0],)
        ).fetchone()
        for latest in (True, False):
            options = {
                "screen": True,
                "latest": latest,
                "start": int((now - timedelta(days=3)).timestamp() * 1000),
                "end": int(now.timestamp() * 1000),
            }
            actual = rows(c, scene, **options)
            assert actual == rows(c, scene, before=True, **options)
            assert [item["event_id"] for item in actual] == [event]
            assert actual[0]["provenance"]["basis"] == "EXPLICIT_POINT_BINDING"
        c.rollback()
