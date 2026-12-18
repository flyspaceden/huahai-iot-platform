"""144真实DDL/权限/原目录对照；仅55239隔离库的合成资料，不使用stub或R3。"""

# ruff: noqa: F811 -- 显式导入受控fixture。

import hashlib
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from test_collection_postgres import collection_scene  # noqa: F401
from test_collection_read_candidates_postgres import bulk, context, imported
from test_collection_reads_postgres import reads_scene, register, store  # noqa: F401
from test_history_mapping_join_postgres import map_sample
from test_legacy_pond_import_postgres import import_scene  # noqa: F401
from test_pond_maps_postgres import guarded_connections, iam_client, isolated_scene, maps_scene  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / "sql/postgresql/farm/144_history_catalog_batch.sql"
SIGNATURE = "farm.screen_pond_history_channels(uuid,bigint,bigint)"
ROW_SIGNATURE = "farm.screen_pond_channel_rows(uuid,bigint,bigint,boolean,uuid,text,integer)"
BEFORE = "farm.screen_pond_history_channels_before_144(uuid,bigint,bigint)"


def attrs(c):
    return c.execute(
        "SELECT proowner,proacl,prosecdef,provolatile,proconfig,prolang FROM pg_proc "
        "WHERE oid=%s::regprocedure",
        (SIGNATURE,),
    ).fetchone()


@pytest.fixture(scope="module", autouse=True)
def installed_batch():
    owner, _ = guarded_connections()
    with owner() as c:
        assert str(c.info.port) == "55239" and c.info.dbname.startswith("huahai_farm_audit_collection139_")
        row_definition, row_hash = c.execute(
            "SELECT pg_get_functiondef(oid),md5(prosrc) FROM pg_proc WHERE oid=%s::regprocedure",
            (ROW_SIGNATURE,),
        ).fetchone()
        assert row_hash in {"cbeb23c487d164dd8f245a8efce31208", "b18c97ebb991d12c463a8017497bccc7"}
        definition, body = c.execute(
            "SELECT pg_get_functiondef(oid),prosrc FROM pg_proc WHERE oid=%s::regprocedure",
            (SIGNATURE,),
        ).fetchone()
        assert hashlib.md5(body.encode()).hexdigest() == "8cf48a6c808b1a09a6d7ed3b1750a3c7"
        before = attrs(c)
        name = SIGNATURE.split("(", 1)[0]
        c.execute(definition.replace("FUNCTION " + name + "(", "FUNCTION " + name + "_before_144(", 1))
        c.execute("ALTER FUNCTION " + BEFORE + " OWNER TO huahai_farm_iot_read_owner")
        c.execute("REVOKE ALL ON FUNCTION " + BEFORE + " FROM PUBLIC")
        c.commit()
        try:
            if row_hash == "cbeb23c487d164dd8f245a8efce31208":
                c.execute((ROOT / "sql/postgresql/farm/143_history_mapping_join.sql").read_text())
            c.execute(MIGRATION.read_text())
            assert attrs(c) == before
            c.commit()
            yield
        finally:
            c.rollback()
            c.execute(definition)
            c.execute(row_definition)
            c.execute("DROP FUNCTION " + BEFORE)
            c.commit()


def read(c, unit, start, end, *, before=False):
    name = (BEFORE if before else SIGNATURE).split("(", 1)[0]
    return c.execute("SELECT " + name + "(%s,%s,%s)", (unit, start, end)).fetchone()[0]


def normalize(rows):
    return sorted(json.dumps(row, sort_keys=True) for row in rows)


def calls(c, name):
    return c.execute(
        "SELECT coalesce(sum(calls),0) FROM pg_stat_xact_user_functions "
        "WHERE schemaname='farm' AND funcname=%s",
        (name,),
    ).fetchone()[0]


@pytest.mark.parametrize("per_channel", [1, 512, 513, 1200])
def test_complete_results_and_1024_boundary_with_shared_proof_inputs(import_scene, per_channel):
    scene, now = import_scene, datetime.now(UTC)
    start = int((now - timedelta(days=2)).timestamp() * 1000)
    end = start + (per_channel + 1) * 30000
    with scene.s.owner() as c:
        context(c, scene)
        for index in (0, 1):
            bulk(scene, c, start, per_channel, index)
    root = imported(scene)
    with scene.s.owner() as c:
        context(c, scene)
        c.execute("SET LOCAL track_functions='all'")
        original = c.execute(
            "SELECT md5(string_agg(to_jsonb(e)::text,'' ORDER BY event_id)) FROM iot.channel_ingest e "
            "WHERE gateway_id=%s",
            (scene.gateways[0],),
        ).fetchone()[0]
        started = time.monotonic()
        expected = read(c, root["unit_id"], start, end, before=True)
        old_seconds = time.monotonic() - started
        identity_before = calls(c, "screen_pond_channel_identity")
        proof_before = calls(c, "collection_pond_target")
        started = time.monotonic()
        actual = read(c, root["unit_id"], start, end)
        new_seconds = time.monotonic() - started
        identities = calls(c, "screen_pond_channel_identity") - identity_before
        proofs = calls(c, "collection_pond_target") - proof_before
        assert normalize(actual) == normalize(expected) and len(actual) == 2
        assert all(row["read_only"] and row["physical_asset_id"] is None for row in actual)
        if per_channel * 2 <= 1024:
            assert identities == per_channel * 2
        else:
            assert identities == 0 and proofs == per_channel
        assert (
            c.execute(
                "SELECT md5(string_agg(to_jsonb(e)::text,'' ORDER BY event_id)) FROM iot.channel_ingest e "
                "WHERE gateway_id=%s",
                (scene.gateways[0],),
            ).fetchone()[0]
            == original
        )
        print(
            json.dumps(
                {
                    "events": per_channel * 2,
                    "old_seconds": old_seconds,
                    "new_seconds": new_seconds,
                    "identity_calls": int(identities),
                    "proof_calls": int(proofs),
                }
            )
        )


@pytest.mark.parametrize("fault", [None, "hash", "identity", "cutoff", "other_unit", "missing", "binding"])
def test_batch_keeps_identity_cutoff_scope_and_unmapped_explicit_binding(import_scene, fault):
    scene, now = import_scene, datetime.now(UTC)
    start = int((now - timedelta(days=2)).timestamp() * 1000)
    end = start + 1101 * 30000
    with scene.s.owner() as c:
        context(c, scene)
        bulk(scene, c, start, 1100)
        event = c.execute(
            "SELECT event_id::text FROM iot.channel_ingest WHERE gateway_id=%s "
            "ORDER BY observed_at_ms LIMIT 1",
            (scene.gateways[0],),
        ).fetchone()[0]
        if fault not in {"missing", "binding"}:
            map_sample(
                c,
                scene,
                event,
                scene.s.ids["ub" if fault == "other_unit" else "ua"],
                now - timedelta(days=3) if fault == "cutoff" else now,
                fault,
            )
        if fault == "binding":
            point = scene.payloads[scene.gateways[0]]["config"]["devices"][0]["point_id"]
            c.execute(
                "INSERT INTO farm.unit_point_bindings"
                "(organization_id,station_id,unit_id,point_id,valid_from) "
                "VALUES(%s,%s,%s,%s,%s)",
                (scene.s.ids["org"], scene.s.ids["a"], scene.s.ids["ua"], point, now - timedelta(days=3)),
            )
        expected = read(c, scene.s.ids["ua"], start, end, before=True)
        assert normalize(read(c, scene.s.ids["ua"], start, end)) == normalize(expected)
        assert len(expected) == (1 if fault in {None, "binding"} else 0)
        c.rollback()


def test_runtime_scope_empty_window_private_acl_and_original_range_boundary(import_scene):
    scene, now = import_scene, datetime.now(UTC)
    _, runtime = guarded_connections()
    start, end = int((now - timedelta(days=1)).timestamp() * 1000), int(now.timestamp() * 1000)
    with runtime() as c:
        context(c, scene)
        assert read(c, scene.s.ids["ua"], start, end) == []
        for query in [
            "SELECT * FROM farm.legacy_pond_import_items",
            "SELECT * FROM farm.screen_pond_channel_rows(%s,%s,%s,false)",
        ]:
            with pytest.raises(psycopg.errors.InsufficientPrivilege), c.transaction():
                c.execute(query, (scene.s.ids["ua"], start, end) if "%s" in query else ())
        with pytest.raises(psycopg.errors.RaiseException, match="RESOURCE_NOT_FOUND"), c.transaction():
            read(c, str(uuid4()), start, end)
        with pytest.raises(psycopg.errors.RaiseException, match="RESOURCE_NOT_FOUND"), c.transaction():
            c.execute("SELECT set_config('farm.organization_id',%s,true)", (str(uuid4()),))
            read(c, scene.s.ids["ua"], start, end)
        for lo, hi in [(None, end), (start, None), (end, start), (start, start + 2678400001), (-1, end)]:
            with pytest.raises(psycopg.errors.RaiseException, match="VALIDATION_FAILED"), c.transaction():
                read(c, scene.s.ids["ua"], lo, hi)


def test_managed_move_history_and_legacy_exclusion_match_original_catalog(reads_scene):
    scene, now = reads_scene, datetime.now(UTC)
    register(scene, now - timedelta(days=7))
    start = int((now - timedelta(days=6)).timestamp() * 1000)
    with scene.s.owner() as c:
        context(c, scene)
        bulk(scene, c, start, 1100)
    scene.deploy(scene.gateways[0], scene.s.ids["ua2"], now - timedelta(days=4))
    store(scene, now - timedelta(days=3), 4.2)
    scene.deploy(scene.gateways[0], scene.s.ids["ua"], now - timedelta(days=2))
    with scene.s.owner() as c:
        context(c, scene)
        end = int(now.timestamp() * 1000)
        for unit in (scene.s.ids["ua"], scene.s.ids["ua2"]):
            actual = read(c, unit, start, end)
            assert normalize(actual) == normalize(read(c, unit, start, end, before=True))
            assert actual and all(row["physical_asset_id"] for row in actual)


def test_record_extraction_preserves_json_types_precision_and_nonobject_behavior():
    owner, _ = guarded_connections()
    with owner() as c:
        assert c.execute("""
        WITH cases(v) AS(VALUES ('{}'::jsonb),
         ('{"node_id":"01","metric_code":0.123456789012345678901}'::jsonb),
         ('{"node_id":42,"metric_code":"41206"}'::jsonb),
         ('{"node_id":{"a":1},"metric_code":null}'::jsonb),('[]'::jsonb),('null'::jsonb),('3'::jsonb))
        SELECT bool_and((v->>'node_id') IS NOT DISTINCT FROM f.node_id),
         bool_and(jsonb_build_object('metric_code',v->'metric_code')=jsonb_build_object('metric_code',f.metric_code)),
         bool_and((v->>'metric_code') IS NOT DISTINCT FROM (f.metric_code#>>'{}'))
        FROM cases CROSS JOIN LATERAL jsonb_to_record(CASE WHEN jsonb_typeof(v)='object'
          THEN v ELSE '{}'::jsonb END) f(node_id text,metric_code jsonb)
        """).fetchone() == (True, True, True)


def test_unknown_baseline_is_rejected_without_changing_attributes():
    owner, _ = guarded_connections()
    with owner() as c:
        before = attrs(c)
        source = MIGRATION.read_text().replace("\nBEGIN;\n", "\n", 1).replace("\nCOMMIT;\n", "\n", 1)
        with pytest.raises(psycopg.errors.RaiseException, match="基线不匹配"), c.transaction():
            c.execute(source)
        assert attrs(c) == before
