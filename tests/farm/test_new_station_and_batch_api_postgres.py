"""仅显式业务验收副本；DDL、合成资料及业务写入在同一事务内回滚。"""

import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

ROOT = Path(__file__).resolve().parents[2]


def apply(connection, name):
    source = (ROOT / "sql/postgresql/farm" / name).read_text().strip()
    source = source[source.index("BEGIN;") :]
    assert source.startswith("BEGIN;") and source.endswith("COMMIT;")
    connection.execute(source.removeprefix("BEGIN;").removesuffix("COMMIT;"), prepare=False)


@pytest.fixture
def scene():
    path = os.environ.get("HUAI_DELIVERY_OWNER_DSN_FILE")
    if not path:
        pytest.skip("需显式指定一次性业务验收副本")
    options = psycopg.conninfo.conninfo_to_dict(Path(path).read_text())
    assert options["host"] == "127.0.0.1"
    assert options["dbname"].startswith("huahai_farm_audit_photo_alias_delivery_")
    assert not options.get("service") and options.get("hostaddr") in {None, "127.0.0.1"}
    options.update(connect_timeout=5)
    with psycopg.connect(**options) as connection:
        try:
            connection.execute("SET LOCAL statement_timeout='5s'")
            connection.execute("SET LOCAL lock_timeout='1s'")
            connection.execute(
                "DROP TRIGGER IF EXISTS farm_group_station_defaults ON farm.management_groups"
            )
            apply(connection, "026_stock_summary_correction.sql")
            ids = {key: uuid4() for key in ("company", "other", "actor", "new", "configured", "inactive")}
            for key in ("company", "other"):
                connection.execute(
                    "INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'合成验收公司')",
                    (ids[key],),
                )
            connection.execute(
                "INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'合成操作人')",
                (ids["actor"],),
            )
            for key in ("new", "configured", "inactive"):
                connection.execute(
                    "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
                    "VALUES(%s,%s,%s,'合成验收基地','AQUACULTURE')",
                    (ids[key], ids["company"], "QA-" + str(uuid4())),
                )
                if key != "inactive":
                    connection.execute(
                        "UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (ids[key],)
                    )
            connection.execute(
                "INSERT INTO farm.site_settings"
                "(station_id,organization_id,business_timezone,farm_enabled_at) "
                "VALUES(%s,%s,'America/New_York','2026-01-01T00:00:00Z')",
                (ids["configured"], ids["company"]),
            )
            yield connection, ids
        finally:
            connection.rollback()


def context(connection, ids, *, company=None, actor=True, role="huahai_farm_api"):
    connection.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))
    connection.execute(
        "SELECT set_config('farm.organization_id',%s,true),set_config('farm.actor_id',%s,true)",
        (str(company or ids["company"]), str(ids["actor"]) if actor else ""),
    )
    assert connection.execute("SELECT current_user").fetchone()[0] == role


def group(connection, ids, station):
    connection.execute(
        "INSERT INTO farm.management_groups(organization_id,station_id,name) VALUES(%s,%s,'合成新管理组')",
        (ids["company"], ids[station]),
    )


def batch(connection, station):
    return connection.execute(
        "INSERT INTO iot.production_batches"
        "(station_id,batch_code,species,start_date,initial_quantity,farm_managed,status) "
        "VALUES(%s,%s,'合成罗非鱼',current_date,100,true,'ACTIVE') RETURNING batch_id",
        (station, "QA-" + str(uuid4())),
    ).fetchone()[0]


def test_first_group_initializes_timezone_and_preserves_existing_dates(scene):
    connection, ids = scene
    apply(connection, "151_new_farm_station_defaults.sql")
    context(connection, ids)
    group(connection, ids, "new")
    group(connection, ids, "new")
    row = connection.execute(
        "SELECT business_timezone,farm_enabled_at,version FROM farm.site_settings WHERE station_id=%s",
        (ids["new"],),
    ).fetchone()
    assert row[0] == "Asia/Shanghai" and row[1] is not None and row[2] == 1
    before = connection.execute(
        "SELECT business_timezone,farm_enabled_at,version FROM farm.site_settings WHERE station_id=%s",
        (ids["configured"],),
    ).fetchone()
    group(connection, ids, "configured")
    assert (
        connection.execute(
            "SELECT business_timezone,farm_enabled_at,version FROM farm.site_settings WHERE station_id=%s",
            (ids["configured"],),
        ).fetchone()
        == before
    )
    context(connection, ids, company=ids["other"])
    with pytest.raises(psycopg.errors.InsufficientPrivilege), connection.transaction():
        group(connection, ids, "inactive")


def test_api_batch_creation_red_then_fixed_without_relaxing_proofs(scene):
    connection, ids = scene
    context(connection, ids)
    with (
        pytest.raises(psycopg.errors.RaiseException, match="STATE_TRANSITION_INVALID"),
        connection.transaction(),
    ):
        batch(connection, ids["new"])
    connection.execute("RESET ROLE")
    before = connection.execute(
        "SELECT proowner,proacl,proconfig FROM pg_proc WHERE oid='iot.enforce_batch_state()'::regprocedure"
    ).fetchone()
    apply(connection, "156_farm_api_batch_state.sql")
    assert (
        connection.execute(
            "SELECT proowner,proacl,proconfig FROM pg_proc "
            "WHERE oid='iot.enforce_batch_state()'::regprocedure"
        ).fetchone()
        == before
    )
    context(connection, ids)
    identity = batch(connection, ids["new"])
    for change in ("status='COMPLETED'", "initial_quantity=200", "farm_managed=false", "species='不同来源'"):
        with pytest.raises(psycopg.errors.RaiseException), connection.transaction():
            connection.execute(
                "UPDATE iot.production_batches SET " + change + " WHERE batch_id=%s", (identity,)
            )
    for station, actor in (("inactive", True), ("new", False)):
        context(connection, ids, actor=actor)
        with (
            pytest.raises(psycopg.errors.RaiseException, match="STATE_TRANSITION_INVALID"),
            connection.transaction(),
        ):
            batch(connection, ids[station])
    context(connection, ids, company=ids["other"])
    with pytest.raises(psycopg.Error), connection.transaction():
        batch(connection, ids["new"])
    context(connection, ids, role="huahai_farm_runtime")
    assert batch(connection, ids["new"])
