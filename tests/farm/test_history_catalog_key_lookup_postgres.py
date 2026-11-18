"""148计划/完整目录对照；仅显式55241独立副本，不造资料、不改原始事实。"""

import hashlib
import json
import os
import re
import stat
import time
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from uuid import UUID

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / "sql/postgresql/farm/148_history_catalog_key_lookup.sql"
SIGNATURE = "farm.screen_pond_history_channels(uuid,bigint,bigint)"
BASE_MD5 = "2f4f9d04daf052d4cacfed9d8d32c99b"
DATABASE = "huahai_pre_release_20261107"


def fragments():
    migration = MIGRATION.read_text()
    removed = migration.split("marker:=$old$", 1)[1].split("$old$;", 1)[0]
    old_join = re.search(r" marker:='([^']+)';", migration)[1]
    new_join = migration.split("fragment:=$new$", 1)[1].split("$new$;", 1)[0]
    return removed, old_join, new_join


def candidate_body(source):
    removed, old_join, new_join = fragments()
    assert hashlib.md5(source.encode()).hexdigest() == BASE_MD5
    assert source.count(removed) == source.count(old_join) == 1
    candidate = source.replace(removed, "", 1).replace(old_join, new_join, 1)
    assert candidate.count(new_join) == 1
    assert candidate.replace(new_join, "", 1) == source.replace(removed, "", 1).replace(old_join, "", 1)
    return candidate


def batch_query(source):
    marker = "\nWITH managed AS MATERIALIZED ("
    assert source.count(marker) == 1
    query = source[source.index(marker) : source.index("\n IF row_count>1000", source.index(marker))].strip()
    assert query.count(" INTO row_count,result FROM labeled;") == 1
    query = query.replace(" INTO row_count,result FROM labeled;", " FROM labeled;", 1)
    params = {"target": "$1", "selected_unit": "$2", "since_ms": "$3", "until_ms": "$4"}
    return re.sub(r"\b(" + "|".join(params) + r")\b", lambda match: params[match[0]], query)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def nodes(plan):
    yield plan
    for child in plan.get("Plans", []):
        yield from nodes(child)


def connect():
    if os.getenv("HUAI_FARM_HISTORY148_POSTGRES") != "1":
        pytest.skip("仅显式启用的55241历史目录独立副本")
    name = os.getenv("HUAI_FARM_HISTORY148_OWNER_DSN_FILE")
    assert name, "必须显式提供受保护的本机owner DSN文件"
    assert not any(os.getenv(key) for key in ("PGSERVICE", "PGSERVICEFILE", "PGOPTIONS"))
    assert os.environ.get("PGHOSTADDR") in {None, "127.0.0.1"}
    path = Path(name)
    meta = path.lstat()
    assert stat.S_ISREG(meta.st_mode) and meta.st_uid == os.geteuid() and not meta.st_mode & 0o077
    settings = conninfo_to_dict(path.read_text().strip())
    assert settings.get("host") in {"127.0.0.1", "localhost"} and settings.get("port") == "55241"
    assert settings.get("hostaddr") in {None, "127.0.0.1"}
    assert not settings.get("service") and not settings.get("options")
    settings.update(
        dbname=DATABASE,
        hostaddr="127.0.0.1",
        connect_timeout=5,
        application_name="huahai_history148_readonly_test",
    )
    connection = psycopg.connect(**settings)
    assert connection.info.dbname == DATABASE and str(connection.info.port) == "55241"
    return connection


def attributes(c):
    return c.execute(
        "SELECT oid,proowner,proacl,prosecdef,provolatile,proconfig,prolang "
        "FROM pg_proc WHERE oid=%s::regprocedure",
        (SIGNATURE,),
    ).fetchone()


@pytest.fixture(scope="module")
def scene():
    with connect() as c:
        c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        c.execute("SET LOCAL statement_timeout='180s'")
        c.execute("SET LOCAL lock_timeout='3s'")
        chosen = os.getenv("HUAI_FARM_HISTORY148_UNIT_ID")
        chosen = UUID(chosen) if chosen else None
        rows = c.execute(
            """SELECT u.organization_id,u.station_id,u.unit_id
FROM farm.production_units u WHERE (%s::uuid IS NULL OR u.unit_id=%s::uuid)
AND EXISTS(SELECT 1 FROM farm.legacy_pond_import_items i
 WHERE i.organization_id=u.organization_id AND i.station_id=u.station_id AND i.unit_id=u.unit_id
 AND i.kind='CHANNEL_EVENT') ORDER BY u.unit_id""",
            (chosen, chosen),
        ).fetchall()
        assert len(rows) == 1, "副本须有唯一指定的真实映射塘，禁止测试自动造资料"
        org, station, unit = rows[0]
        source = c.execute("SELECT prosrc FROM pg_proc WHERE oid=%s::regprocedure", (SIGNATURE,)).fetchone()[
            0
        ]
        candidate = candidate_body(source)
        end = c.execute(
            "SELECT max(observed_at_ms)+1 FROM iot.channel_ingest "
            "WHERE station_id=%s AND state='STORED' AND stored_at IS NOT NULL",
            (station,),
        ).fetchone()[0]
        assert end is not None
        actors = c.execute(
            "SELECT m.user_id,u.linked_admin_user_id FROM farm.company_memberships m "
            "JOIN farm.business_users u USING(user_id) WHERE m.organization_id=%s "
            "AND m.status='ACTIVE' AND u.status='ACTIVE' "
            "ORDER BY (m.scope_mode='ALL_COMPANY') DESC,m.user_id",
            (org,),
        ).fetchall()
        c.execute("SET LOCAL ROLE huahai_farm_iot_read_owner")
        c.execute("SET LOCAL search_path=pg_catalog,farm,iot")
        c.execute("SET LOCAL jit=off")
        c.execute("SET LOCAL plan_cache_mode=force_generic_plan")
        actor = None
        for user, admin in actors:
            for key, value in (
                ("farm.organization_id", org),
                ("farm.actor_id", user),
                ("farm.admin_id", admin or ""),
            ):
                c.execute("SELECT set_config(%s,%s,true)", (key, str(value)))
            if c.execute("SELECT farm.can_read_unit(%s)", (unit,)).fetchone()[0] is True:
                actor = user
                break
        assert actor is not None, "副本缺少真实有效且可读该塘的fixture member"
        assert c.execute("SHOW transaction_read_only").fetchone()[0] == "on"
        for name, body in (("before", source), ("candidate", candidate)):
            c.execute("PREPARE history148_" + name + "(uuid,uuid,bigint,bigint) AS " + batch_query(body))
        try:
            yield dict(
                c=c, org=org, station=station, unit=unit, end=end, source=source, actor=actor, admin=admin
            )
        finally:
            c.rollback()


def statement(scene, name, hours):
    return sql.SQL("EXECUTE {}({})").format(
        sql.Identifier("history148_" + name),
        sql.SQL(",").join(
            sql.Literal(value)
            for value in (scene["station"], scene["unit"], scene["end"] - hours * 3600000, scene["end"])
        ),
    )


def test_migration_is_in_existing_install_order_without_runtime_changes():
    spec = spec_from_file_location("history148_local_runner", ROOT / "scripts/farm/run_local.py")
    runner = module_from_spec(spec)
    spec.loader.exec_module(runner)
    base = ROOT / "sql/postgresql"
    plan = runner.local_migration_plan(base)
    names = [str(path.relative_to(base)) for path in plan]
    selected = "farm/148_history_catalog_key_lookup.sql"
    assert names.count(selected) == 1 and names.index("farm/144_history_catalog_batch.sql") < names.index(
        selected
    )
    index = names.index(selected)
    assert runner.local_migration_plan(base, set(names[:index]))[0] == MIGRATION


@pytest.mark.parametrize("hours", [1, 6, 24])
def test_full_directory_and_every_identity_are_equal_in_one_readonly_snapshot(scene, hours):
    c = scene["c"]
    with c.transaction():
        receipts = {}
        for name in ("before", "candidate"):
            began = time.monotonic()
            count, rows = c.execute(statement(scene, name, hours)).fetchone()
            assert count == len(rows) <= 1000 and rows
            complete = sorted(canonical(row) for row in rows)
            identity_keys = (
                "gateway_id",
                "channel_id",
                "point_id",
                "metric_code",
                "unit",
                "physical_asset_id",
                "asset_id",
            )
            receipts[name] = {
                "rows": complete,
                "sources": count,
                "seconds": time.monotonic() - began,
                "full_sha256": hashlib.sha256(canonical(complete).encode()).hexdigest(),
                "identities": [
                    hashlib.sha256(
                        canonical({key: row.get(key) for key in identity_keys}).encode()
                    ).hexdigest()
                    for row in rows
                ],
            }
        assert receipts["before"]["rows"] == receipts["candidate"]["rows"]
        assert sorted(receipts["before"]["identities"]) == sorted(receipts["candidate"]["identities"])
        assert c.execute("SHOW transaction_read_only").fetchone()[0] == "on"
        for receipt in receipts.values():
            del receipt["rows"]
        print(json.dumps({"hours": hours, "receipts": receipts}))


def test_generic_plan_looks_up_each_exact_event_and_has_no_mapping_cte_rescan(scene):
    c = scene["c"]
    plan = c.execute(
        sql.SQL("EXPLAIN (VERBOSE,SETTINGS,FORMAT JSON) ") + statement(scene, "candidate", 6)
    ).fetchone()[0]
    scans = [
        node for node in nodes(plan[0]["Plan"]) if node.get("Relation Name") == "legacy_pond_import_items"
    ]
    assert scans and all("resource_id" in node.get("Index Cond", "") for node in scans)
    assert all(
        "organization_id" in node.get("Index Cond", "") and "kind" in node.get("Index Cond", "")
        for node in scans
    )
    assert not any(node.get("CTE Name") in {"mapping", "event_keys"} for node in nodes(plan[0]["Plan"]))
    print(json.dumps({"generic_mapping_scans": scans}))


def test_existing_out_of_window_mapping_cannot_change_the_window(scene):
    c = scene["c"]
    with c.transaction():
        outside = c.execute(
            "SELECT event_id FROM iot.channel_ingest WHERE station_id=%s "
            "AND state='STORED' AND stored_at IS NOT NULL AND observed_at_ms<%s "
            "ORDER BY observed_at_ms DESC,event_id DESC LIMIT 1",
            (scene["station"], scene["end"] - 24 * 3600000),
        ).fetchone()[0]
        original_hash = c.execute(
            "SELECT original_identity_hash FROM farm.legacy_pond_import_items "
            "WHERE organization_id=%s AND kind='CHANNEL_EVENT' AND resource_id=%s",
            (scene["org"], str(outside)),
        ).fetchone()[0]
        query = batch_query(candidate_body(scene["source"]))
        marker = "AND i.kind='CHANNEL_EVENT' AND i.resource_id=e.event_id::text OFFSET 0"
        assert query.count(marker) == 1
        query = query.replace(marker, marker.replace(" OFFSET 0", " AND i.resource_id<>$5 OFFSET 0"), 1)
        c.execute("PREPARE history148_without_outside(uuid,uuid,bigint,bigint,text) AS " + query)
        expected = c.execute(statement(scene, "candidate", 6)).fetchone()
        parameters = (scene["station"], scene["unit"], scene["end"] - 6 * 3600000, scene["end"], str(outside))
        actual = c.execute(
            sql.SQL("EXECUTE history148_without_outside({})").format(
                sql.SQL(",").join(sql.Literal(value) for value in parameters)
            )
        ).fetchone()
        assert actual[0] == expected[0]
        assert sorted(canonical(row) for row in actual[1]) == sorted(canonical(row) for row in expected[1])
        assert (
            c.execute(
                "SELECT original_identity_hash FROM farm.legacy_pond_import_items "
                "WHERE organization_id=%s AND kind='CHANNEL_EVENT' AND resource_id=%s",
                (scene["org"], str(outside)),
            ).fetchone()[0]
            == original_hash
        )
        c.execute("DEALLOCATE history148_without_outside")


def migration_statement():
    text = MIGRATION.read_text()
    assert text.count("\nBEGIN;\n") == text.count("\nCOMMIT;\n") == 1
    return text.replace("\nBEGIN;\n", "\n", 1).replace("\nCOMMIT;\n", "\n", 1)


def test_forward_ddl_preserves_oid_security_and_every_other_body_byte_then_rolls_back(scene):
    with connect() as c:
        try:
            c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            c.execute("SET LOCAL statement_timeout='180s'")
            before = attributes(c)
            source = c.execute(
                "SELECT prosrc FROM pg_proc WHERE oid=%s::regprocedure", (SIGNATURE,)
            ).fetchone()[0]
            expected = candidate_body(source)
            for key, value in (
                ("farm.organization_id", scene["org"]),
                ("farm.actor_id", scene["actor"]),
                ("farm.admin_id", scene["admin"] or ""),
            ):
                c.execute("SELECT set_config(%s,%s,true)", (key, str(value)))
            args = (scene["unit"], scene["end"] - 6 * 3600000, scene["end"])
            c.execute("SET LOCAL ROLE huahai_farm_api")
            original = c.execute("SELECT farm.screen_pond_history_channels(%s,%s,%s)", args).fetchone()[0]
            c.execute("SET LOCAL ROLE NONE")
            c.execute(migration_statement())
            actual = c.execute(
                "SELECT prosrc FROM pg_proc WHERE oid=%s::regprocedure", (SIGNATURE,)
            ).fetchone()[0]
            assert actual == expected and attributes(c) == before
            c.execute("SET LOCAL ROLE huahai_farm_api")
            current = c.execute("SELECT farm.screen_pond_history_channels(%s,%s,%s)", args).fetchone()[0]
            assert sorted(canonical(row) for row in current) == sorted(canonical(row) for row in original)
            c.execute("SET LOCAL ROLE NONE")
        finally:
            c.rollback()
        assert attributes(c) == before
        assert (
            c.execute("SELECT md5(prosrc) FROM pg_proc WHERE oid=%s::regprocedure", (SIGNATURE,)).fetchone()[
                0
            ]
            == BASE_MD5
        )
        c.rollback()


def test_forward_ddl_rejects_unexpected_function_config_without_persisting_changes():
    with connect() as c:
        try:
            before = attributes(c)
            c.execute("ALTER FUNCTION " + SIGNATURE + " SET jit=on")
            changed = attributes(c)
            with pytest.raises(psycopg.errors.RaiseException, match="148 历史目录"), c.transaction():
                c.execute(migration_statement())
            assert attributes(c) == changed
        finally:
            c.rollback()
        assert attributes(c) == before
        c.rollback()
