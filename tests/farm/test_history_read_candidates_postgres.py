"""141真实SQL泛型计划/边界/归属回归，仅显式隔离审计库的合成资料。"""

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
from psycopg import sql
from test_collection_postgres import collection_scene  # noqa: F401
from test_collection_read_candidates_postgres import bulk, context, imported
from test_collection_reads_postgres import reads_scene, register, store  # noqa: F401
from test_legacy_pond_import_postgres import import_scene  # noqa: F401
from test_pond_maps_postgres import guarded_connections, iam_client, isolated_scene, maps_scene  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / "sql/postgresql/farm/141_history_read_candidates.sql"
SIGNATURES = {
    "collection": "farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer)",
    "screen": "farm.screen_pond_channel_rows(uuid,bigint,bigint,boolean,uuid,text,integer)",
    "quality": "farm.quality_report_channel_rows(uuid,uuid,uuid,bigint,bigint)",
}
BASE_HASHES = (
    "5531a523076fce523567ce6e99b8a543",
    "bf24573ec8905b4fdbb88244c56be0e3",
    "6b8c2cac9ed2646848a6af8c2de11139",
)


def bodies(c):
    return [
        c.execute("SELECT prosrc FROM pg_proc WHERE oid=%s::regprocedure", (signature,)).fetchone()[0]
        for signature in SIGNATURES.values()
    ]


def attributes(c):
    return [
        c.execute(
            "SELECT proowner,proacl,prosecdef,provolatile,proconfig,prolang FROM pg_proc "
            "WHERE oid=%s::regprocedure",
            (signature,),
        ).fetchone()
        for signature in SIGNATURES.values()
    ]


def transactional_source():
    text = MIGRATION.read_text()
    assert text.count("\nBEGIN;\n") == text.count("\nCOMMIT;\n") == 1
    return text.replace("\nBEGIN;\n", "\n", 1).replace("\nCOMMIT;\n", "\n", 1)


@pytest.fixture(scope="module", autouse=True)
def installed_history_candidates():
    owner, _ = guarded_connections()
    with owner() as c:
        original = bodies(c)
        original_hashes = tuple(hashlib.md5(value.encode()).hexdigest() for value in original)
        if original_hashes == BASE_HASHES:
            before = attributes(c)
            for signature in SIGNATURES.values():
                name, args = signature.split("(", 1)
                definition = c.execute(
                    "SELECT pg_get_functiondef(%s::regprocedure)", (signature,)
                ).fetchone()[0]
                c.execute(
                    definition.replace("FUNCTION " + name + "(", "FUNCTION " + name + "_before_141(", 1)
                )
                c.execute(
                    "ALTER FUNCTION " + name + "_before_141(" + args + " OWNER TO huahai_farm_iot_read_owner"
                )
                c.execute("REVOKE ALL ON FUNCTION " + name + "_before_141(" + args + " FROM PUBLIC")
            c.commit()
            c.execute(MIGRATION.read_text())
            assert before == attributes(c)
        else:
            # 每次由当前迁移在回滚事务内求出应安装的源码，不能用旧候选验证新文件。
            with c.transaction(force_rollback=True):
                for signature, expected in zip(SIGNATURES.values(), BASE_HASHES, strict=True):
                    name, args = signature.split("(", 1)
                    old = name + "_before_141(" + args
                    definition, source = c.execute(
                        "SELECT pg_get_functiondef(oid),prosrc FROM pg_proc WHERE oid=%s::regprocedure",
                        (old,),
                    ).fetchone()
                    assert hashlib.md5(source.encode()).hexdigest() == expected
                    c.execute(
                        definition.replace("FUNCTION " + name + "_before_141(", "FUNCTION " + name + "(", 1)
                    )
                before = attributes(c)
                c.execute(transactional_source())
                expected = bodies(c)
                assert before == attributes(c)
            assert original == expected, "当前库与本次141源码不一致，请显式更新独立测试库"


def read(c, kind, scene, unit, start, end, *, before=False, latest=False, job=None, token=None):
    name = SIGNATURES[kind].split("(", 1)[0] + ("_before_141" if before else "")
    args = (unit, start, end, latest, None, None, None)
    if kind == "collection":
        args = (scene.s.ids["a"],) + args
    elif kind == "quality":
        args = (job, token, unit, start, end)
    return [
        row[0]
        for row in c.execute(
            "SELECT to_jsonb(r) FROM " + name + "(" + ",".join(["%s"] * len(args)) + ") r ORDER BY event_id",
            args,
        )
    ]


def report_job(c, scene, unit, start, end):
    report, job, token = uuid4(), uuid4(), uuid4()
    c.execute(
        "INSERT INTO farm.quality_reports(organization_id,report_id,report_type,unit_id,unit_ids,title,"
        "date_from,date_to,time_from,time_to,time_zone,created_by) "
        "VALUES(%s,%s,'POND_PERIOD',%s,%s::uuid[],'本机141合成报告',%s,%s,%s,%s,'UTC',%s)",
        (scene.s.ids["org"], report, unit, [unit], start.date(), end.date(), start, end, scene.s.ids["user"]),
    )
    c.execute(
        "INSERT INTO farm.quality_report_jobs(organization_id,job_id,report_id,target_generation,"
        "data_cutoff_at,status,created_by,lease_token,lease_until,reason) "
        "VALUES(%s,%s,%s,1,clock_timestamp(),'RUNNING',%s,%s,"
        "clock_timestamp()+interval '1 hour','合成候选验证')",
        (scene.s.ids["org"], job, report, scene.s.ids["user"], token),
    )
    return job, token


def query_source(c, kind, before=False):
    signature = SIGNATURES[kind]
    if before:
        signature = signature.replace("(", "_before_141(", 1)
    source = c.execute("SELECT prosrc FROM pg_proc WHERE oid=%s::regprocedure", (signature,)).fetchone()[0]
    if kind != "collection":
        source = source.split(" RETURN QUERY\n", 1)[1].rsplit("END", 1)[0].strip().rstrip(";")
    names = [
        "target",
        "selected_unit",
        "since_ms",
        "until_ms",
        "latest_only",
        "selected_gateway",
        "selected_channel",
        "selected_metric",
        "selected_job",
        "selected_token",
    ]
    for index, name in enumerate(names, 1):
        source = re.sub(r"\b" + name + r"\b", "$" + str(index), source)
    return source


def explain(c, kind, scene, unit, start, end, *, job=None, token=None, before=False):
    name = "history_" + kind + ("_before" if before else "_after")
    c.execute(
        "PREPARE "
        + name
        + "(uuid,uuid,bigint,bigint,boolean,uuid,text,integer,uuid,uuid) AS "
        + query_source(c, kind, before)
    )
    args = (scene.s.ids["a"], unit, start, end, False, None, None, None, job, token)
    query = sql.SQL("EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) EXECUTE {} ({})").format(
        sql.Identifier(name), sql.SQL(",").join(sql.Literal(value) for value in args)
    )
    plan = c.execute(query).fetchone()[0][0]
    c.execute("DEALLOCATE " + name)
    return plan


def nodes(plan):
    yield plan
    for child in plan.get("Plans", []):
        yield from nodes(child)


def test_bigint_and_null_bounds_preserve_original_exclusive_range():
    owner, _ = guarded_connections()
    values = [-(2**63), -(2**63) + 1, -1, 0, 1, 2**63 - 2, 2**63 - 1]
    with owner() as c:
        mismatches = c.execute(
            "WITH samples AS(SELECT unnest(%s::bigint[]) e),bounds AS(SELECT unnest(%s::bigint[]) b) "
            "SELECT count(*) FROM samples CROSS JOIN bounds lo CROSS JOIN bounds hi WHERE "
            "((lo.b IS NULL OR e>=lo.b) AND (hi.b IS NULL OR e<hi.b)) IS DISTINCT FROM "
            "((lo.b IS NULL OR e>=lo.b) AND (hi.b IS NULL OR e<hi.b) "
            "AND e>=coalesce(lo.b,'-9223372036854775808'::bigint) "
            "AND e<=coalesce(hi.b,'9223372036854775807'::bigint))",
            (values, values + [None]),
        ).fetchone()[0]
        assert mismatches == 0


def test_generic_history_candidates_are_bounded_before_json_and_preserve_report_proof(import_scene):
    scene, now = import_scene, datetime.now(UTC)
    start = int((now - timedelta(days=3)).timestamp() * 1000)
    with scene.s.owner() as c:
        context(c, scene)
        bulk(scene, c, start, 3000)
        c.execute("ANALYZE iot.channel_ingest")
    root = imported(scene)
    since, until = start + 2900 * 30000, start + 3001 * 30000
    with scene.s.owner() as c:
        context(c, scene)
        c.execute("SET LOCAL plan_cache_mode=force_generic_plan; SET LOCAL jit=off")
        job, token = report_job(
            c,
            scene,
            root["unit_id"],
            datetime.fromtimestamp(since / 1000, UTC),
            datetime.fromtimestamp(until / 1000, UTC),
        )
        for kind in SIGNATURES:
            args = {"job": job, "token": token} if kind == "quality" else {}
            expected = read(c, kind, scene, root["unit_id"], since, until, before=True, **args)
            actual = read(c, kind, scene, root["unit_id"], since, until, **args)
            assert actual == expected and len(actual) == (0 if kind == "collection" else 101)
            plan = explain(c, kind, scene, root["unit_id"], since, until, job=job, token=token)
            scans = [
                node
                for node in nodes(plan["Plan"])
                if node.get("Relation Name") == "channel_ingest" and node.get("Actual Loops", 0) > 0
            ]
            assert scans
            assert any(
                "observed_at_ms >=" in node.get("Index Cond", "")
                and "observed_at_ms <=" in node.get("Index Cond", "")
                and "COALESCE" in node.get("Index Cond", "")
                for node in scans
            )
            assert all(node["Actual Rows"] + node.get("Rows Removed by Filter", 0) <= 102 for node in scans)
            print(
                json.dumps(
                    {
                        "kind": kind,
                        "execution_ms": plan["Execution Time"],
                        "scan_rows": [node["Actual Rows"] for node in scans],
                    }
                )
            )
        for before in (False, True):
            with pytest.raises(psycopg.errors.RaiseException, match="RESOURCE_NOT_FOUND"), c.transaction():
                read(
                    c, "quality", scene, root["unit_id"], since, until, before=before, job=job, token=uuid4()
                )
        c.rollback()


def stat(c):
    return c.execute(
        "SELECT coalesce(sum(calls),0) FROM pg_stat_xact_user_functions "
        "WHERE funcname='resolve_collection_source'"
    ).fetchone()[0]


def test_dense_a_b_a_without_new_samples_does_not_resolve_all_old_rows(reads_scene):
    scene, now = reads_scene, datetime.now(UTC)
    register(scene, now - timedelta(days=7))
    scene.deploy(scene.gateways[0], scene.s.ids["ua2"], now - timedelta(days=4))
    scene.deploy(scene.gateways[0], scene.s.ids["ua"], now - timedelta(days=2))
    with scene.s.owner() as c:
        context(c, scene)
        bulk(scene, c, int((now - timedelta(days=6)).timestamp() * 1000), 3000)
        c.execute("SET LOCAL track_functions='all'")
        before = stat(c)
        began = time.monotonic()
        old = read(c, "collection", scene, scene.s.ids["ua"], None, None, before=True, latest=True)
        old_seconds = time.monotonic() - began
        old_calls = stat(c) - before
        before = stat(c)
        began = time.monotonic()
        current = read(c, "collection", scene, scene.s.ids["ua"], None, None, latest=True)
        new_seconds = time.monotonic() - began
        new_calls = stat(c) - before
        assert old == current == [] and old_calls >= 3000 and new_calls <= 2
        since = int((now - timedelta(days=8)).timestamp() * 1000)
        until = int(now.timestamp() * 1000)
        assert read(c, "collection", scene, scene.s.ids["ua"], since, until) == read(
            c, "collection", scene, scene.s.ids["ua"], since, until, before=True
        )
        print(
            json.dumps(
                {
                    "aba_old_seconds": old_seconds,
                    "aba_new_seconds": new_seconds,
                    "old_resolver_calls": int(old_calls),
                    "new_resolver_calls": int(new_calls),
                }
            )
        )
        c.rollback()
