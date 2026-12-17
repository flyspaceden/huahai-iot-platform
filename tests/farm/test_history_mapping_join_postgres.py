"""143真实权限/映射/读取函数对照，仅55239显式审计库的新合成资料；不使用stub。"""

# ruff: noqa: F811 -- 显式导入受控fixture。

import hashlib
import json
import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_collection_postgres import collection_scene  # noqa: F401
from test_collection_read_candidates_postgres import bulk, context, imported
from test_collection_reads_postgres import reads_scene, register, store  # noqa: F401
from test_legacy_pond_import_postgres import import_scene  # noqa: F401
from test_pond_maps_postgres import guarded_connections, iam_client, isolated_scene, maps_scene  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / "sql/postgresql/farm/143_history_mapping_join.sql"
SIGNATURE = "farm.screen_pond_channel_rows(uuid,bigint,bigint,boolean,uuid,text,integer)"
BEFORE = SIGNATURE.replace("(", "_before_143(", 1)


def attributes(c):
    return c.execute(
        "SELECT proowner,proacl,prosecdef,provolatile,proconfig,prolang FROM pg_proc "
        "WHERE oid=%s::regprocedure",
        (SIGNATURE,),
    ).fetchone()


@pytest.fixture(scope="module", autouse=True)
def installed_join():
    owner, _ = guarded_connections()
    with owner() as c:
        assert str(c.info.port) == "55239" and c.info.dbname.startswith("huahai_farm_audit_collection139_")
        definition, body = c.execute(
            "SELECT pg_get_functiondef(oid),prosrc FROM pg_proc WHERE oid=%s::regprocedure",
            (SIGNATURE,),
        ).fetchone()
        assert hashlib.md5(body.encode()).hexdigest() == "cbeb23c487d164dd8f245a8efce31208"
        before = attributes(c)
        name = SIGNATURE.split("(", 1)[0]
        c.execute(definition.replace("FUNCTION " + name + "(", "FUNCTION " + name + "_before_143(", 1))
        c.execute("ALTER FUNCTION " + BEFORE + " OWNER TO huahai_farm_iot_read_owner")
        c.execute("REVOKE ALL ON FUNCTION " + BEFORE + " FROM PUBLIC")
        c.commit()
        try:
            c.execute(MIGRATION.read_text())
            assert attributes(c) == before
            c.commit()
            yield
        finally:
            c.rollback()
            c.execute(definition)
            c.execute("DROP FUNCTION " + BEFORE)
            c.commit()


def read(c, unit, start, end, *, before=False, latest=False):
    name = (BEFORE if before else SIGNATURE).split("(", 1)[0]
    return [
        row[0]
        for row in c.execute(
            "SELECT to_jsonb(r) FROM " + name + "(%s,%s,%s,%s,NULL,NULL,NULL) r ORDER BY event_id",
            (unit, start, end, latest),
        )
    ]


def facts(c, gateway):
    return c.execute(
        "SELECT md5(string_agg(to_jsonb(e)::text,'' ORDER BY event_id)) FROM iot.channel_ingest e "
        "WHERE gateway_id=%s",
        (gateway,),
    ).fetchone()[0]


def calls(c, name):
    return c.execute(
        "SELECT coalesce(sum(calls),0) FROM pg_stat_xact_user_functions WHERE schemaname='farm' "
        "AND funcname=%s",
        (name,),
    ).fetchone()[0]


def mapping_scans(c):
    body = c.execute("SELECT prosrc FROM pg_proc WHERE oid=%s::regprocedure", (SIGNATURE,)).fetchone()[0]
    query = body.split(" RETURN QUERY\n", 1)[1].rsplit("END", 1)[0].strip().rstrip(";")
    params = dict(
        zip(
            [
                "target",
                "selected_unit",
                "since_ms",
                "until_ms",
                "latest_only",
                "selected_gateway",
                "selected_channel",
                "selected_metric",
            ],
            [
                "$1::uuid",
                "$2::uuid",
                "$3::bigint",
                "$4::bigint",
                "$5::boolean",
                "$6::uuid",
                "$7::text",
                "$8::integer",
            ],
            strict=True,
        )
    )
    query = re.sub(r"\b(" + "|".join(params) + r")\b", lambda match: params[match[0]], query)
    plan = c.execute("EXPLAIN (GENERIC_PLAN,FORMAT JSON) " + query).fetchone()[0][0]["Plan"]

    def nodes(node):
        yield node
        for child in node.get("Plans", []):
            yield from nodes(child)

    return [node for node in nodes(plan) if node.get("Relation Name") == "legacy_pond_import_items"]


def test_dense_import_preserves_all_rows_and_removes_repeated_mapping_permissions(import_scene):
    scene, now = import_scene, datetime.now(UTC)
    start = int((now - timedelta(days=2)).timestamp() * 1000)
    with scene.s.owner() as c:
        context(c, scene)
        bulk(scene, c, start, 1500)
    root = imported(scene)
    with scene.s.owner() as c:
        context(c, scene)
        c.execute("SET LOCAL track_functions='all'")
        assert any("resource_id" in scan.get("Index Cond", "") for scan in mapping_scans(c))
        original = facts(c, scene.gateways[0])
        count = calls(c, "legacy_pond_target")
        began = time.monotonic()
        expected = read(c, root["unit_id"], start, start + 1501 * 30000, before=True)
        old_seconds = time.monotonic() - began
        old_calls = calls(c, "legacy_pond_target") - count
        count = calls(c, "legacy_pond_target")
        began = time.monotonic()
        actual = read(c, root["unit_id"], start, start + 1501 * 30000)
        new_seconds = time.monotonic() - began
        new_calls = calls(c, "legacy_pond_target") - count
        assert actual == expected and len(actual) == 1500
        assert old_calls >= 1500 and new_calls == 0
        assert all(row["provenance"]["basis"] == "LEGACY_CONFIRMED" for row in actual)
        assert facts(c, scene.gateways[0]) == original
        # 实时专用分支不改，完整JSON保持一致。
        assert read(c, root["unit_id"], None, None, latest=True) == read(
            c,
            root["unit_id"],
            None,
            None,
            before=True,
            latest=True,
        )
        print(
            json.dumps(
                {
                    "rows": len(actual),
                    "old_seconds": old_seconds,
                    "new_seconds": new_seconds,
                    "old_mapping_calls": int(old_calls),
                    "new_mapping_calls": int(new_calls),
                }
            )
        )


def map_sample(c, scene, event, target, cutoff, fault):
    organization, station = c.execute(
        "SELECT organization_id,station_id FROM farm.production_units WHERE unit_id=%s",
        (target,),
    ).fetchone()
    identity = c.execute("SELECT farm.screen_pond_channel_identity(%s)", (event,)).fetchone()[0]
    if fault == "identity":
        identity["event_id"] = str(uuid4())
    digest = c.execute(
        "SELECT encode(public.digest(convert_to(%s::jsonb::text,'UTF8'),'sha256'),'hex')",
        (Jsonb(identity),),
    ).fetchone()[0]
    actor = c.execute(
        "SELECT created_by FROM iot.sensor_configuration_versions WHERE gateway_id=%s AND revision=1",
        (scene.gateways[0],),
    ).fetchone()[0]
    manifest = uuid4()
    c.execute(
        "INSERT INTO farm.legacy_pond_imports(manifest_id,organization_id,station_id,unit_id,cutoff_at,"
        "manifest_hash,manifest,imported_by_admin_id,reason) VALUES(%s,%s,%s,%s,%s,%s,'[]',%s,'143合成边界')",
        (manifest, organization, station, target, cutoff, uuid4().hex * 2, actor),
    )
    c.execute(
        "INSERT INTO farm.legacy_pond_import_items(manifest_id,organization_id,station_id,unit_id,"
        "kind,resource_id,original_identity_hash,original_identity) "
        "VALUES(%s,%s,%s,%s,'CHANNEL_EVENT',%s,%s,%s)",
        (
            manifest,
            organization,
            station,
            target,
            event,
            "0" * 64 if fault == "hash" else digest,
            Jsonb(identity),
        ),
    )


@pytest.mark.parametrize("fault", [None, "hash", "identity", "cutoff", "other_unit", "missing"])
def test_exact_mapping_identity_digest_cutoff_and_unit_are_still_required(import_scene, fault):
    scene, now = import_scene, datetime.now(UTC)
    event = store(scene, now - timedelta(days=1), 3.1)
    with scene.s.owner() as c:
        context(c, scene)
        if fault != "missing":
            map_sample(
                c,
                scene,
                event,
                scene.s.ids["ub" if fault == "other_unit" else "ua"],
                now - timedelta(days=2) if fault == "cutoff" else now,
                fault,
            )
        start, end = int((now - timedelta(days=3)).timestamp() * 1000), int(now.timestamp() * 1000)
        expected = read(c, scene.s.ids["ua"], start, end, before=True)
        assert read(c, scene.s.ids["ua"], start, end) == expected
        assert len(expected) == (1 if fault is None else 0)
        c.rollback()


def test_actual_deployment_history_still_dominates_and_latest_does_not_revive(reads_scene):
    scene, now = reads_scene, datetime.now(UTC)
    register(scene, now - timedelta(days=6))
    store(scene, now - timedelta(days=5), 3.1)
    scene.deploy(scene.gateways[0], scene.s.ids["ua2"], now - timedelta(days=4))
    store(scene, now - timedelta(days=3), 4.2)
    scene.deploy(scene.gateways[0], scene.s.ids["ua"], now - timedelta(days=2))
    with scene.s.owner() as c:
        context(c, scene)
        start, end = int((now - timedelta(days=7)).timestamp() * 1000), int(now.timestamp() * 1000)
        for unit in (scene.s.ids["ua"], scene.s.ids["ua2"]):
            assert read(c, unit, start, end) == read(c, unit, start, end, before=True)
            assert (
                read(c, unit, None, None, latest=True)
                == read(c, unit, None, None, before=True, latest=True)
                == []
            )


def test_runtime_entry_and_private_permissions_remain_closed(import_scene):
    scene, now = import_scene, datetime.now(UTC)
    store(scene, now - timedelta(days=1), 3.1)
    root = imported(scene)
    _, runtime = guarded_connections()
    with runtime() as c:
        context(c, scene)
        start, end = int((now - timedelta(days=2)).timestamp() * 1000), int(now.timestamp() * 1000)
        assert (
            len(
                c.execute(
                    "SELECT farm.screen_pond_history_channels(%s,%s,%s)", (root["unit_id"], start, end)
                ).fetchone()[0]
            )
            == 1
        )
        for query, args in [
            ("SELECT * FROM farm.screen_pond_channel_rows(%s,%s,%s,false)", (root["unit_id"], start, end)),
            ("SELECT * FROM farm.legacy_pond_import_items", ()),
        ]:
            with pytest.raises(psycopg.errors.InsufficientPrivilege), c.transaction():
                c.execute(query, args)
        with pytest.raises(psycopg.errors.RaiseException, match="RESOURCE_NOT_FOUND"), c.transaction():
            c.execute("SELECT farm.screen_pond_history_channels(%s,%s,%s)", (uuid4(), start, end))
        with pytest.raises(psycopg.errors.RaiseException, match="RESOURCE_NOT_FOUND"), c.transaction():
            c.execute("SELECT set_config('farm.organization_id',%s,true)", (str(uuid4()),))
            c.execute("SELECT farm.screen_pond_history_channels(%s,%s,%s)", (root["unit_id"], start, end))


def test_migration_refuses_unknown_body_without_changing_attributes():
    owner, _ = guarded_connections()
    with owner() as c:
        before = attributes(c)
        source = MIGRATION.read_text().replace("\nBEGIN;\n", "\n", 1).replace("\nCOMMIT;\n", "\n", 1)
        with pytest.raises(psycopg.errors.RaiseException, match="基线不匹配"), c.transaction():
            c.execute(source)
        assert attributes(c) == before
