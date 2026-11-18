"""159精确输入与分钟边界；复用显式audit150守卫，默认不连接数据库。"""

import hashlib
import json
import re
from pathlib import Path
from uuid import uuid4

import pytest
from test_history_projection_postgres import database as database
from test_history_projection_postgres import insert_sample, set_scope
from test_history_projection_postgres import scene as scene

ROOT = Path(__file__).resolve().parents[2]
ORIGINAL = ROOT / "sql/postgresql/farm/150_history_projection.sql"
MIGRATION = ROOT / "sql/postgresql/farm/159_history_projection_exact_inputs.sql"
SPECS = {
    "_history_classify_batch": (
        "uuid[]",
        "c2291a332570ec60bb5ba3cf61aaf383",
        "31e9cfcabbbf50b3b451cc4c7b354eeb",
        "dad3b2ed113463e9cb7f50f05a0b16e6",
        "fafe76f248a01f8984e2a8230645e55a",
    ),
    "_history_ready": (
        "uuid,bigint,bigint",
        "6f5f514cae76b780a3b3b38635d1f25f",
        "2006816240096f42e941e935e847fae9",
        "5bedb203943f1d01ebd9a418392b0758",
        "eedec2f072df4bf2b0a9da079491527c",
    ),
    "_history_catalog_items": (
        "uuid,bigint,bigint,uuid[],uuid[],text",
        "9e9cd06c51adc3d151b0ae4428ab718c",
        "d4e13e4a84971097d3c332b0a108a6fc",
        "b252dac4bd294d7c0acd48130d71de68",
        "bcbe6e1ad77ff0135ae8a894941415a8",
    ),
}


def original_definition(name):
    value = ORIGINAL.read_text()
    begin = value.index("CREATE FUNCTION farm." + name + "(")
    end = value.index("$$;", value.index("AS $$", begin)) + 3
    return value[begin:end]


def original_body(name):
    return original_definition(name).split("AS $$", 1)[1].rsplit("$$;", 1)[0]


def reference(c, name):
    trial = "_history159_reference" + name
    c.execute(
        original_definition(name).replace("FUNCTION farm." + name + "(", "FUNCTION farm." + trial + "(", 1)
    )
    signature = "farm." + trial + "(" + SPECS[name][0] + ")"
    c.execute("ALTER FUNCTION " + signature + " OWNER TO huahai_farm_iot_read_owner")
    c.execute("REVOKE ALL ON FUNCTION " + signature + " FROM PUBLIC")
    return trial


def nodes(plan):
    yield plan
    for child in plan.get("Plans", []):
        yield from nodes(child)


def test_159_keeps_frozen150_and_only_three_fixed_contract_changes():
    assert (
        hashlib.sha256(ORIGINAL.read_bytes()).hexdigest()
        == "1c6da5e53173cac6c956758af12e9105c5cee8f28654c0eb60d4c2914bca4283"
    )
    value = MIGRATION.read_text()
    assert value.count("UPDATE farm.history_projection_contract") == 3
    assert value.count("GET DIAGNOSTICS changed=ROW_COUNT") == 3
    assert value.count("TRUNCATE TABLE") == 1 and "CASCADE" not in value.replace("no CASCADE allowed", "")
    assert not re.search(r"\b(?:GRANT|DROP|ALTER ROLE|CREATE INDEX)\b", value)
    assert re.findall(r"TRUNCATE TABLE(.*?);", value, re.S) == [
        " farm.history_sample_projection,farm.history_source_buckets,\n"
        " farm.history_projection_tasks,farm.history_projection_coverage,farm.history_projection_heads"
    ]
    for name, (args, before, after, old_fp, new_fp) in SPECS.items():
        assert hashlib.md5(original_body(name).encode()).hexdigest() == before
        for expected in (before, after, old_fp, new_fp, "farm." + name + "(" + args + ")"):
            assert expected in value


def test_159_installed_bodies_and_explicit_fixed_fingerprints_match(scene):
    c = scene["c"]
    assert c.execute("SELECT count(*) FROM farm.history_projection_contract").fetchone()[0] == 90
    for name, (args, _, after, _, fp) in SPECS.items():
        signature = "farm." + name + "(" + args + ")"
        body, actual, expected = c.execute(
            "SELECT md5(p.prosrc),farm._history_function_fingerprint(%s),h.expected_fingerprint "
            "FROM pg_proc p JOIN farm.history_projection_contract h ON h.signature=%s "
            "WHERE p.oid=to_regprocedure(%s)",
            (signature, signature, signature),
        ).fetchone()
        assert (body, actual, expected) == (after, fp, fp)


def test_exact_batch_has_only_requested_events_across_hours_and_matches_original(scene):
    c = scene["c"]
    old = reference(c, "_history_classify_batch")
    hours = c.execute(
        "SELECT floor(observed_at_ms::numeric/3600000)::bigint h FROM farm.history_sample_projection "
        "WHERE unit_id=%s AND state='RESOLVED' AND source_type='DEVICE' GROUP BY h "
        "HAVING count(*)>=16 ORDER BY h DESC LIMIT 2",
        (scene["unit"],),
    ).fetchall()
    assert len(hours) == 2
    ids = []
    for (hour,) in hours:
        ids.extend(
            row[0]
            for row in c.execute(
                "SELECT event_id FROM farm.history_sample_projection WHERE unit_id=%s AND state='RESOLVED' "
                "AND source_type='DEVICE' AND observed_at_ms>=%s AND observed_at_ms<%s "
                "ORDER BY observed_at_ms,event_id LIMIT 16",
                (scene["unit"], hour * 3600000, (hour + 1) * 3600000),
            )
        )
    assert len(ids) == 32
    for selected in (ids, ids[::2], ids[:1]):
        expected = c.execute("SELECT farm." + old + "(%s)", (selected,)).fetchone()[0]
        actual = c.execute("SELECT farm._history_classify_batch(%s)", (selected,)).fetchone()[0]
        assert actual == expected and set(actual) == {str(event) for event in selected}
        assert all(value["state"] == "RESOLVED" for value in actual.values())
    set_scope(c, scene, company=uuid4())
    assert (
        c.execute("SELECT farm._history_classify_batch(%s)", (ids[:1],)).fetchone()[0]
        == c.execute("SELECT farm." + old + "(%s)", (ids[:1],)).fetchone()[0]
    )


@pytest.mark.parametrize("kind", ["BAD", "UNVERIFIED", "NOT_STORED", "TECH_INVALID", "CONFIG_MISSING"])
def test_exact_batch_keeps_quality_and_negative_identity_results(scene, kind):
    c = scene["c"]
    old = reference(c, "_history_classify_batch")
    row = insert_sample(
        scene,
        quality=kind if kind in {"BAD", "UNVERIFIED"} else None,
        state="DEAD" if kind == "NOT_STORED" else "STORED",
    )
    # Raw identity is immutable after INSERT; construct invalid technical input before insertion.
    if kind in {"TECH_INVALID", "CONFIG_MISSING"}:
        from copy import deepcopy

        from psycopg.types.json import Jsonb

        row = deepcopy(scene["template"])
        row.update(
            event_id=str(uuid4()),
            message_id="159-negative-" + str(uuid4()),
            storage_ts_ms=row["storage_ts_ms"] + 1,
        )
        row["frozen"]["source_type"] = "TEST_GENERATOR"
        row["frozen"]["node_id" if kind == "TECH_INVALID" else "config_revision"] = (
            "wrong-node" if kind == "TECH_INVALID" else "999999"
        )
        c.execute(
            "INSERT INTO iot.channel_ingest SELECT(jsonb_populate_record(NULL::iot.channel_ingest,%s)).*",
            (Jsonb(row),),
        )
    selected = [row["event_id"]]
    actual = c.execute("SELECT farm._history_classify_batch(%s::uuid[])", (selected,)).fetchone()[0]
    assert actual == c.execute("SELECT farm." + old + "(%s::uuid[])", (selected,)).fetchone()[0]
    expected = {
        "BAD": "RESOLVED",
        "UNVERIFIED": "RESOLVED",
        "NOT_STORED": "NOT_STORED",
        "TECH_INVALID": "TECH_INVALID",
        "CONFIG_MISSING": "UNPROVEN",
    }[kind]
    assert actual[str(row["event_id"])]["state"] == expected


def test_pending_probe_uses_existing_partial_index_without_global_pk_sort(scene):
    c = scene["c"]
    until = c.execute(
        "SELECT max(observed_at_ms)+1 FROM farm.history_sample_projection WHERE unit_id=%s "
        "AND state='RESOLVED' AND source_type='DEVICE'",
        (scene["unit"],),
    ).fetchone()[0]
    since = until - 7 * 86400000
    ids = [
        row[0]
        for row in c.execute(
            "SELECT event_id FROM farm.history_projection_tasks WHERE organization_id=%s AND gateway_id=%s "
            "AND kind='EVENT' AND phase='DONE' AND since_ms>=%s AND since_ms<%s "
            "ORDER BY task_id DESC LIMIT 1000",
            (scene["org"], scene["template"]["gateway_id"], since, until),
        )
    ]
    assert len(ids) == 1000
    c.execute("UPDATE farm.history_projection_tasks SET phase='PENDING' WHERE event_id=ANY(%s)", (ids,))
    c.execute("SET LOCAL ROLE huahai_farm_iot_read_owner")
    plan = c.execute(
        "EXPLAIN(ANALYZE,FORMAT JSON,TIMING OFF,BUFFERS) SELECT event_id FROM farm.history_projection_tasks "
        "WHERE organization_id=%s AND gateway_id=ANY(%s::uuid[]) AND kind='EVENT' AND phase<>'DONE' "
        "AND since_ms>=%s AND since_ms<%s LIMIT 33",
        (scene["org"], [scene["template"]["gateway_id"]], since, until),
    ).fetchone()[0][0]["Plan"]
    scanned = list(nodes(plan))
    print("159_pending_probe_plan=" + json.dumps(plan))
    assert plan["Actual Rows"] == 33
    assert not any(
        node.get("Index Name") == "history_projection_tasks_pkey" or node["Node Type"] == "Sort"
        for node in scanned
    )
    partial = {
        name
        for name, predicate in c.execute(
            "SELECT indexrelid::regclass::text,pg_get_expr(indpred,indrelid) FROM pg_index "
            "WHERE indrelid='farm.history_projection_tasks'::regclass AND indpred IS NOT NULL"
        )
        if "phase" in predicate and "DONE" in predicate
    }
    probes = [node for node in scanned if node.get("Index Name") and "farm." + node["Index Name"] in partial]
    assert probes, plan
    assert sum(node["Actual Rows"] * node["Actual Loops"] for node in probes) <= 66, plan
    assert sum(node.get("Rows Removed by Filter", 0) * node["Actual Loops"] for node in scanned) <= 33, plan


def test_catalog_nonempty_edges_and_changed_hours_keep_original_full_json(scene):
    c = scene["c"]
    old = reference(c, "_history_catalog_items")
    hour = (
        c.execute(
            "SELECT floor(observed_at_ms::numeric/3600000)::bigint h FROM farm.history_sample_projection "
            "WHERE unit_id=%s AND state='RESOLVED' AND source_type='DEVICE' GROUP BY h "
            "HAVING count(*)>=32 ORDER BY h DESC LIMIT 1",
            (scene["unit"],),
        ).fetchone()[0]
        * 3600000
    )
    event, observed, gateway = c.execute(
        "SELECT event_id,observed_at_ms,gateway_id FROM farm.history_sample_projection WHERE unit_id=%s "
        "AND state='RESOLVED' AND source_type='DEVICE' AND observed_at_ms>=%s AND observed_at_ms<%s "
        "ORDER BY observed_at_ms,event_id LIMIT 1",
        (scene["unit"], hour, hour + 3600000),
    ).fetchone()
    ids = [
        row[0]
        for row in c.execute(
            "SELECT event_id FROM farm.history_sample_projection WHERE unit_id=%s AND state='RESOLVED' "
            "AND observed_at_ms>=%s AND observed_at_ms<%s ORDER BY observed_at_ms DESC,event_id LIMIT 32",
            (scene["unit"], hour, hour + 3600000),
        )
    ]
    assert len(ids) == 32
    windows = [
        ("1ms", observed, observed + 1),
        ("same_minute", observed, min(observed + 10000, (observed // 60000 + 1) * 60000)),
        ("cross_minute", observed - 60001, observed + 1),
        ("cross_hour", hour - 1, observed + 1),
        ("right_excluded", observed - 1, observed),
        ("exact_hour", hour, hour + 3600000),
        ("day", observed + 1 - 86400000, observed + 1),
        ("week", observed + 1 - 7 * 86400000, observed + 1),
    ]
    approved = c.execute("SELECT farm._history_contract_hash()").fetchone()[0]
    for size in (0, 1, 32):
        if size:
            c.execute(
                "UPDATE farm.history_projection_tasks SET phase='PENDING' WHERE event_id=ANY(%s)",
                (ids[:size],),
            )
        for label, first, last in windows:
            selected = [
                row[0]
                for row in c.execute(
                    "SELECT event_id FROM farm.history_projection_tasks WHERE event_id=ANY(%s::uuid[]) "
                    "AND since_ms>=%s AND since_ms<%s",
                    (ids[:size], first, last),
                )
            ]
            args = (scene["unit"], first, last, [gateway], selected, approved)
            expected = c.execute("SELECT farm." + old + "(%s,%s,%s,%s,%s,%s)", args).fetchone()[0]
            actual = c.execute("SELECT farm._history_catalog_items(%s,%s,%s,%s,%s,%s)", args).fetchone()[0]
            assert actual == expected, (size, label)
            if label in {"1ms", "same_minute", "cross_minute", "cross_hour", "right_excluded"}:
                direct = c.execute(
                    "SELECT farm.screen_pond_history_channels(%s,%s,%s)", (scene["unit"], first, last)
                ).fetchone()[0]
                assert actual == direct, (size, label)
                assert actual or label == "right_excluded"
                count = c.execute(
                    "SELECT count(*) FROM farm.screen_pond_channel_rows(%s,%s,%s,false,NULL,NULL,NULL) "
                    "WHERE event_id=%s",
                    (scene["unit"], first, last, event),
                ).fetchone()[0]
                assert count == (0 if label == "right_excluded" else 1)
        # A private inconsistent pending set must not widen the selected gateway ceiling.
        for gateways in ([], [gateway]):
            args = (scene["unit"], observed + 1 - 7 * 86400000, observed + 1, gateways, ids[:size], approved)
            expected = c.execute("SELECT farm." + old + "(%s,%s,%s,%s,%s,%s)", args).fetchone()[0]
            actual = c.execute("SELECT farm._history_catalog_items(%s,%s,%s,%s,%s,%s)", args).fetchone()[0]
            assert actual == expected, ("gateway_ceiling", size, gateways)


def test_catalog_keeps_mixed_device_and_test_source_types_for_same_identity(scene):
    c = scene["c"]
    old = reference(c, "_history_catalog_items")
    row = c.execute(
        "SELECT to_jsonb(e) FROM farm.history_sample_projection p JOIN iot.channel_ingest e USING(event_id) "
        "WHERE p.unit_id=%s AND p.state='RESOLVED' AND p.source_type='DEVICE' "
        "AND p.physical_asset_id IS NOT NULL ORDER BY p.observed_at_ms DESC,p.event_id LIMIT 1",
        (scene["unit"],),
    ).fetchone()[0]
    # The original DEVICE stays intact; the new synthetic observation is explicitly TEST_GENERATOR.
    synthetic = insert_sample({**scene, "template": row}, observed=row["observed_at_ms"] + 1)
    args = (
        scene["unit"],
        row["observed_at_ms"],
        row["observed_at_ms"] + 2,
        [row["gateway_id"]],
        [synthetic["event_id"]],
        c.execute("SELECT farm._history_contract_hash()").fetchone()[0],
    )
    expected = c.execute("SELECT farm." + old + "(%s,%s,%s,%s::uuid[],%s::uuid[],%s)", args).fetchone()[0]
    actual = c.execute(
        "SELECT farm._history_catalog_items(%s,%s,%s,%s::uuid[],%s::uuid[],%s)", args
    ).fetchone()[0]
    direct = c.execute(
        "SELECT farm.screen_pond_history_channels(%s,%s,%s)",
        (scene["unit"], row["observed_at_ms"], row["observed_at_ms"] + 2),
    ).fetchone()[0]
    assert actual == expected == direct
    assert any(set(item["source_types"]) == {"DEVICE", "TEST_GENERATOR"} for item in actual)


def test_159_transaction_updates_three_contract_entries_and_discards_only_derived_cache(scene):
    c = scene["c"]
    before_raw = c.execute("SELECT count(*) FROM iot.channel_ingest").fetchone()[0]
    before = dict(c.execute("SELECT signature,expected_fingerprint FROM farm.history_projection_contract"))
    for name, (args, _, _, old_fp, _) in SPECS.items():
        signature = "farm." + name + "(" + args + ")"
        body, definition = c.execute(
            "SELECT prosrc,pg_get_functiondef(oid) FROM pg_proc WHERE oid=to_regprocedure(%s)", (signature,)
        ).fetchone()
        c.execute(definition.replace(body, original_body(name), 1))
        c.execute(
            "UPDATE farm.history_projection_contract SET expected_fingerprint=%s WHERE signature=%s",
            (old_fp, signature),
        )
    assert c.execute("SELECT farm._history_contract_ok()").fetchone()[0]
    value = MIGRATION.read_text()
    assert value.count("\nBEGIN;\n") == value.count("\nCOMMIT;\n") == 1
    value = value.replace("\nBEGIN;\n", "\n", 1).removesuffix("COMMIT;\n")
    c.execute(value, prepare=False)
    assert c.execute("SELECT farm._history_contract_ok()").fetchone()[0]
    assert (
        dict(c.execute("SELECT signature,expected_fingerprint FROM farm.history_projection_contract"))
        == before
    )
    assert c.execute("SELECT count(*) FROM iot.channel_ingest").fetchone()[0] == before_raw
    for name in (
        "sample_projection",
        "source_buckets",
        "projection_tasks",
        "projection_coverage",
        "projection_heads",
    ):
        assert c.execute("SELECT count(*) FROM farm.history_" + name).fetchone()[0] == 0
