"""150真实PG合同；仅显式独立audit库，默认零连接。每个写场景全部回滚。"""

import json
import os
import re
import stat
import time
from copy import deepcopy
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from psycopg.types.json import Jsonb

REDIRECTS = ("PGHOST", "PGPORT", "PGDATABASE", "PGUSER", "PGSERVICE", "PGSERVICEFILE", "PGOPTIONS")
CHANNEL_ROWS = "farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer)"


class ProtectedSettings(dict):
    def __repr__(self):
        return "ProtectedDatabaseSettings()"


def private_file(path):
    meta = path.lstat()
    assert stat.S_ISREG(meta.st_mode) and meta.st_uid == os.geteuid() and not meta.st_mode & 0o077
    return path.read_text()


def guarded_settings():
    assert not any(os.getenv(key) for key in REDIRECTS), "拒绝PG环境重定向"
    assert os.getenv("PGHOSTADDR") in {None, "127.0.0.1"}
    target = json.loads(private_file(Path(os.environ["HUAI_HISTORY150_TARGET_FILE"])))
    assert target["state"] == "READY" and target["source"] == "huahai_pre_release_20261107"
    assert target["source_never_modified"] is True
    assert target["host"] == "127.0.0.1" and type(target["port"]) is int and target["port"] == 55241
    assert type(target["database_oid"]) is int and target["database_oid"] > 0
    assert re.fullmatch(r"huahai_farm_audit_history150_[0-9a-f]{8}", target["target"])
    assert target["target"] != target["source"]
    settings = []
    for key, user in (("OWNER", "huahai_owner"), ("INDEXER", "huahai_history_indexer")):
        value = conninfo_to_dict(private_file(Path(os.environ[f"HUAI_HISTORY150_{key}_DSN_FILE"])))
        assert value.get("host") in {"localhost", "127.0.0.1"} and value.get("port") == "55241"
        assert value.get("hostaddr") in {None, "127.0.0.1"} and value.get("user") == user
        assert not value.get("service") and not value.get("options")
        if key == "INDEXER":
            assert value.get("dbname") == target["target"]
        value.update(
            dbname=target["target"],
            hostaddr="127.0.0.1",
            connect_timeout=5,
            application_name="huahai_history150_audit_test",
        )
        settings.append(ProtectedSettings(value))
    unit = UUID(os.environ["HUAI_HISTORY150_UNIT_ID"])
    return target, unit, *settings


@pytest.fixture
def guard_files(tmp_path, monkeypatch):
    for key in (*REDIRECTS, "PGHOSTADDR"):
        monkeypatch.delenv(key, raising=False)
    target = dict(
        state="READY",
        source="huahai_pre_release_20261107",
        source_never_modified=True,
        host="127.0.0.1",
        port=55241,
        database_oid=1,
        target="huahai_farm_audit_history150_0123abcd",
    )
    target_path = tmp_path / "target.json"
    target_path.write_text(json.dumps(target))
    target_path.chmod(0o600)
    monkeypatch.setenv("HUAI_HISTORY150_TARGET_FILE", str(target_path))
    for key, user in (("OWNER", "huahai_owner"), ("INDEXER", "huahai_history_indexer")):
        path = tmp_path / (key + ".dsn")
        path.write_text(f"host=127.0.0.1 port=55241 dbname={target['target']} user={user}")
        path.chmod(0o600)
        monkeypatch.setenv(f"HUAI_HISTORY150_{key}_DSN_FILE", str(path))
    monkeypatch.setenv("HUAI_HISTORY150_UNIT_ID", str(uuid4()))
    return target_path, target


def test_guard_validation_is_zero_network_and_pins_explicit_audit_target(guard_files):
    target, unit, owner, indexer = guarded_settings()
    assert target["target"] == owner["dbname"] == indexer["dbname"]
    assert owner["hostaddr"] == indexer["hostaddr"] == "127.0.0.1"
    assert isinstance(unit, UUID)


@pytest.mark.parametrize(
    "key,value", [(key, "forbidden") for key in REDIRECTS] + [("PGHOSTADDR", "192.0.2.1")]
)
def test_guard_rejects_environment_before_reading_any_dsn(monkeypatch, key, value):
    for name in (*REDIRECTS, "PGHOSTADDR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HUAI_HISTORY150_TARGET_FILE", "/must-not-read-history150-target")
    monkeypatch.setenv(key, value)
    with pytest.raises(AssertionError):
        guarded_settings()


@pytest.mark.parametrize(
    "key,value",
    [
        ("host", "192.0.2.1"),
        ("port", True),
        ("database_oid", True),
        ("source_never_modified", False),
        ("target", "huahai_pre_release_20261107"),
        ("target", "huahai_farm_audit_history150_BAD"),
    ],
)
def test_guard_rejects_inexact_or_original_database(guard_files, key, value):
    path, target = guard_files
    path.write_text(json.dumps({**target, key: value}))
    with pytest.raises(AssertionError):
        guarded_settings()


@pytest.mark.parametrize(
    "change",
    [
        "host=192.0.2.1",
        "hostaddr=192.0.2.1",
        "service=remote",
        "options='-c role=owner'",
    ],
)
def test_guard_rejects_libpq_redirects_without_a_connection(guard_files, change):
    path = Path(os.environ["HUAI_HISTORY150_OWNER_DSN_FILE"])
    path.write_text(path.read_text() + " " + change)
    with pytest.raises(AssertionError):
        guarded_settings()


@pytest.fixture(scope="module")
def database():
    if os.getenv("HUAI_HISTORY150_POSTGRES") != "1":
        pytest.skip("须显式启用独立history150 audit库")
    target, unit, owner, indexer = guarded_settings()
    with psycopg.connect(**owner) as c:
        assert (
            c.execute("SELECT oid FROM pg_database WHERE datname=current_database()").fetchone()[0]
            == target["database_oid"]
        )
        assert c.execute("SELECT farm._history_contract_ok()").fetchone()[0]
        org, station = c.execute(
            "SELECT organization_id,station_id FROM farm.production_units WHERE unit_id=%s", (unit,)
        ).fetchone()
        actor, admin = c.execute(
            "SELECT m.user_id,u.linked_admin_user_id FROM farm.company_memberships m "
            "JOIN farm.business_users u USING(user_id) WHERE m.organization_id=%s "
            "AND m.status='ACTIVE' AND u.status='ACTIVE' "
            "ORDER BY (m.scope_mode='ALL_COMPANY') DESC,m.user_id LIMIT 1",
            (org,),
        ).fetchone()
        template = c.execute(
            "SELECT to_jsonb(e) FROM iot.channel_ingest e "
            "JOIN farm.history_sample_projection p USING(event_id) "
            "WHERE p.unit_id=%s AND p.state='RESOLVED' AND p.physical_asset_id IS NOT NULL "
            "ORDER BY p.observed_at_ms DESC,p.event_id DESC LIMIT 1",
            (unit,),
        ).fetchone()[0]
    return dict(
        target=target,
        unit=unit,
        org=org,
        station=station,
        actor=actor,
        admin=admin,
        owner=owner,
        indexer=indexer,
        template=template,
    )


def set_scope(c, scene, *, actor=None, company=None):
    for key, value in (
        ("farm.organization_id", company or scene["org"]),
        ("farm.actor_id", actor or scene["actor"]),
        ("farm.admin_id", scene["admin"] if actor is None else ""),
    ):
        c.execute("SELECT set_config(%s,%s,true)", (key, str(value or "")))


@pytest.fixture
def scene(database):
    with psycopg.connect(**database["owner"]) as c:
        c.execute("SET LOCAL lock_timeout='2s'")
        c.execute("SET LOCAL statement_timeout='10s'")
        set_scope(c, database)
        try:
            yield {**database, "c": c}
        finally:
            c.rollback()


def insert_sample(scene, *, observed=None, quality=None, state="STORED"):
    row = deepcopy(scene["template"])
    row.update(
        event_id=str(uuid4()),
        message_id="history150-pg-" + str(uuid4()),
        storage_ts_ms=time.time_ns() // 1000,
        state=state,
        attempts=0,
        lease_until=None,
    )
    row["observed_at_ms"] = observed if observed is not None else row["observed_at_ms"] + 100
    row["frozen"]["source_type"] = "TEST_GENERATOR"
    if state != "STORED":
        row["stored_at"] = None
    if quality is not None:
        row["frozen"]["quality"] = quality
    scene["c"].execute(
        "INSERT INTO iot.channel_ingest SELECT (jsonb_populate_record(NULL::iot.channel_ingest,%s)).*",
        (Jsonb(row),),
    )
    return row


def catalog(scene, first, last):
    return (
        scene["c"]
        .execute("SELECT farm.history_index_catalog(%s,%s,%s)", (scene["unit"], first, last))
        .fetchone()[0]
    )


def test_normal_login_cannot_read_or_write_derived_tables_or_private_helpers(database):
    with psycopg.connect(**database["indexer"], autocommit=True) as c:
        assert c.execute("SELECT session_user,current_user").fetchone() == (
            "huahai_history_indexer",
            "huahai_history_indexer",
        )
        for query in (
            "SELECT * FROM farm.history_sample_projection LIMIT 1",
            "SELECT farm._history_classify_event(NULL)",
            "SELECT farm._history_enqueue_event(NULL,NULL,NULL,0)",
            "SELECT farm.history_request_window(NULL,0,1)",
            "SELECT farm._history_selected_rows(NULL,NULL,NULL,false,NULL,NULL,NULL,NULL)",
            "SELECT farm._history_selected_collection_rows(NULL,NULL,NULL,NULL,false,NULL,NULL,NULL,NULL)",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                c.execute(query)


def test_all_thirteen_producers_and_seven_original_immutable_guards_are_attached(scene):
    c = scene["c"]
    rows = c.execute(
        "SELECT signature FROM farm.history_projection_contract WHERE signature LIKE 'trigger:%%'"
    ).fetchall()
    assert len(rows) == 20
    assert sum(".history_" in signature for (signature,) in rows) == 13
    for (signature,) in rows:
        assert c.execute("SELECT farm._history_contract_entry_fingerprint(%s)", (signature,)).fetchone()[0]
    assert c.execute(
        "SELECT count(*)=min(expected_count) AND count(*)=max(expected_count) "
        "FROM farm.history_projection_contract"
    ).fetchone()[0]


@pytest.mark.parametrize(
    "mutation",
    [
        "ALTER TABLE iot.channel_ingest DISABLE TRIGGER history_stored_outbox",
        "DROP TRIGGER history_collection_dirty ON farm.collection_changes",
        f"ALTER FUNCTION {CHANNEL_ROWS} SET jit='on'",
        "GRANT EXECUTE ON FUNCTION farm._history_classify_event(uuid) TO huahai_farm_runtime",
        "ALTER FUNCTION farm._history_selected_rows(uuid,bigint,bigint,boolean,uuid,text,integer,uuid[]) "
        "SET jit='on'",
        "DROP FUNCTION farm._history_selected_collection_rows"
        "(uuid,uuid,bigint,bigint,boolean,uuid,text,integer,uuid[])",
        "ALTER TABLE iot.channel_ingest DISABLE TRIGGER channel_ingest_identity_guard",
        "GRANT UPDATE(canonical_payload) ON iot.sensor_configuration_versions TO huahai_farm_runtime",
        f"ALTER FUNCTION {CHANNEL_ROWS} STRICT",
    ],
)
def test_contract_drift_blocks_fast_reader_and_builder(scene, mutation):
    c = scene["c"]
    first = scene["template"]["observed_at_ms"]
    c.execute(mutation)
    assert c.execute("SELECT farm._history_contract_ok()").fetchone()[0] is False
    assert catalog(scene, first, first + 1)["state"] == "CONTRACT_MISMATCH"
    assert c.execute("SELECT farm.history_process_batch(32)").fetchone()[0]["state"] == "CONTRACT_MISMATCH"


@pytest.mark.parametrize("quality", ["BAD", "UNVERIFIED"])
def test_quality_does_not_discard_source_or_change_canonical_value(scene, quality):
    row = insert_sample(scene, quality=quality)
    value = scene["c"].execute("SELECT farm._history_classify_event(%s)", (row["event_id"],)).fetchone()[0]
    assert value["state"] == "RESOLVED" and value["unit_id"] == str(scene["unit"])
    expected = (
        scene["c"]
        .execute(
            "SELECT to_jsonb(r) FROM farm.screen_pond_channel_rows(%s,%s,%s,false,%s,%s,%s) r "
            "WHERE event_id=%s",
            (
                scene["unit"],
                row["observed_at_ms"],
                row["observed_at_ms"] + 1,
                row["gateway_id"],
                row["frozen"]["channel_id"],
                int(row["frozen"]["metric_code"]),
                row["event_id"],
            ),
        )
        .fetchone()[0]
    )
    assert value["row"] == {**expected, "resolved_unit_id": str(scene["unit"])}
    assert (
        scene["c"]
        .execute("SELECT frozen FROM iot.channel_ingest WHERE event_id=%s", (row["event_id"],))
        .fetchone()[0]
        == row["frozen"]
    )
    assert value["row"]["frozen"]["quality"] == quality


def test_up_to_32_pending_samples_fold_but_33_do_not_claim_complete(scene):
    first = scene["template"]["observed_at_ms"] + 100
    for _ in range(32):
        insert_sample(scene, observed=first)
    actual = catalog(scene, first, first + 1)
    assert actual["state"] == "READY", actual
    expected = (
        scene["c"]
        .execute("SELECT farm.screen_pond_history_channels(%s,%s,%s)", (scene["unit"], first, first + 1))
        .fetchone()[0]
    )
    assert actual["items"] == expected
    insert_sample(scene, observed=first)
    actual = catalog(scene, first, first + 1)
    assert (
        actual["state"] == "BUILDING"
        and actual["reason_code"] == "HISTORY_INDEX_BACKLOG"
        and actual["items"] == []
    )


@pytest.mark.parametrize("size", [129, 256])
def test_discovery_paginates_equal_and_different_milliseconds_without_duplicates(scene, size):
    c = scene["c"]
    base = scene["template"]["observed_at_ms"] + 3 * 86400000
    rows = [insert_sample(scene, observed=base + n // 9) for n in range(size)]
    cursor_ms = cursor_id = None
    actual = []
    lengths = []
    while True:
        page = c.execute(
            "SELECT event_id,observed_at_ms FROM farm._history_discovery_page(%s,%s,%s,%s,%s,%s,128)",
            (scene["org"], rows[0]["gateway_id"], base, base + size, cursor_ms, cursor_id),
        ).fetchall()
        lengths.append(len(page))
        if not page:
            break
        actual.extend((str(key), ms) for key, ms in page)
        cursor_id, cursor_ms = page[-1]
        assert len(lengths) < 5
    expected = sorted(((r["event_id"], r["observed_at_ms"]) for r in rows), key=lambda x: (-x[1], x[0]))
    assert actual == expected and len(set(actual)) == size
    assert lengths == ([128, 1, 0] if size == 129 else [128, 128, 0])


def test_new_event_before_completed_cursor_is_kept_by_transactional_outbox(scene):
    c = scene["c"]
    base = scene["template"]["observed_at_ms"] + 4 * 86400000
    for n in range(129):
        insert_sample(scene, observed=base + n)
    page = c.execute(
        "SELECT event_id,observed_at_ms FROM farm._history_discovery_page(%s,%s,%s,%s,NULL,NULL,128)",
        (scene["org"], scene["template"]["gateway_id"], base, base + 1000),
    ).fetchall()
    late = insert_sample(scene, observed=base + 500)
    remaining = c.execute(
        "SELECT event_id FROM farm._history_discovery_page(%s,%s,%s,%s,%s,%s,128)",
        (scene["org"], late["gateway_id"], base, base + 1000, page[-1][1], page[-1][0]),
    ).fetchall()
    assert UUID(late["event_id"]) not in {r[0] for r in remaining}
    assert c.execute(
        "SELECT phase,reason_code FROM farm.history_projection_tasks WHERE event_id=%s", (late["event_id"],)
    ).fetchone() == ("PENDING", "STORED_CHANGE")
    assert (
        c.execute("SELECT farm._history_classify_event(%s)->>'state'", (late["event_id"],)).fetchone()[0]
        == "RESOLVED"
    )


def test_leaving_stored_reclassifies_and_discovery_retains_old_projection(scene):
    c = scene["c"]
    row = scene["template"]
    c.execute("SET LOCAL SESSION AUTHORIZATION huahai_worker")
    c.execute("UPDATE iot.channel_ingest SET state='DEAD' WHERE event_id=%s", (row["event_id"],))
    c.execute("SET LOCAL SESSION AUTHORIZATION DEFAULT")
    assert (
        c.execute("SELECT farm._history_classify_event(%s)->>'state'", (row["event_id"],)).fetchone()[0]
        == "NOT_STORED"
    )
    assert c.execute(
        "SELECT phase,reason_code FROM farm.history_projection_tasks WHERE event_id=%s", (row["event_id"],)
    ).fetchone() == ("PENDING", "STORED_CHANGE")
    found = c.execute(
        "SELECT event_id FROM farm._history_discovery_page(%s,%s,%s,%s,NULL,NULL,128)",
        (scene["org"], row["gateway_id"], row["observed_at_ms"], row["observed_at_ms"] + 1),
    ).fetchall()
    assert UUID(row["event_id"]) in {r[0] for r in found}


def test_current_actor_and_company_acl_are_required_even_with_ready_projection(scene):
    first = scene["template"]["observed_at_ms"]
    assert catalog(scene, first, first + 1)["state"] == "READY"
    set_scope(scene["c"], scene, actor=uuid4())
    with pytest.raises(psycopg.Error, match="RESOURCE_NOT_FOUND"):
        catalog(scene, first, first + 1)


def test_future_dirty_range_and_global_epoch_do_not_invalidate_clean_past(scene):
    c = scene["c"]
    row = scene["template"]
    first = row["observed_at_ms"]
    assert catalog(scene, first, first + 1)["state"] == "READY"
    c.execute(
        "SELECT farm._history_dirty_range(%s,%s,%s,%s,'AUDIT_NOW_MOVE')",
        (scene["org"], row["gateway_id"], first + 10000, first + 20000),
    )
    c.execute(
        "UPDATE farm.history_projection_heads SET input_epoch=input_epoch+1 "
        "WHERE organization_id=%s AND gateway_id=%s",
        (scene["org"], row["gateway_id"]),
    )
    assert catalog(scene, first, first + 1)["state"] == "READY"
    future = catalog(scene, first + 10000, first + 20000)
    assert future["state"] == "BUILDING" and future["reason_code"] == "HISTORY_INDEX_METADATA_DIRTY"


def test_input_descriptor_preserves_missing_null_and_historical_text_values(scene):
    c = scene["c"]
    missing = c.execute("SELECT farm._history_input_descriptor('{}')").fetchone()[0]
    present = c.execute(
        "SELECT farm._history_input_descriptor(%s)",
        (
            Jsonb(
                {
                    "config_revision": "004",
                    "asset_id": None,
                    "point_id": "p-old",
                    "binding_revision": "002",
                    "channel_id": "old",
                }
            ),
        ),
    ).fetchone()[0]
    assert set(missing) == {"config_revision", "asset_id", "point_id", "binding_revision", "channel_id"}
    assert all(value is None for value in missing.values())
    assert present == dict(
        config_revision="004", asset_id=None, point_id="p-old", binding_revision="002", channel_id="old"
    )


def test_transaction_abort_keeps_event_pending_and_removes_partial_publication(scene):
    c = scene["c"]
    row = insert_sample(scene)
    with pytest.raises(psycopg.errors.DivisionByZero), c.transaction():
        c.execute("SET LOCAL ROLE huahai_history_indexer")
        result = c.execute("SELECT farm.history_process_batch(32)").fetchone()[0]
        assert result["errors"] == 0 and result["processed"] >= 1
        c.execute("SET LOCAL ROLE NONE")
        assert c.execute(
            "SELECT state FROM farm.history_sample_projection WHERE event_id=%s", (row["event_id"],)
        ).fetchone() == ("RESOLVED",)
        c.execute("SELECT 1/0")
    assert (
        c.execute(
            "SELECT state FROM farm.history_sample_projection WHERE event_id=%s", (row["event_id"],)
        ).fetchone()
        is None
    )
    assert c.execute(
        "SELECT phase FROM farm.history_projection_tasks WHERE event_id=%s", (row["event_id"],)
    ).fetchone() == ("PENDING",)
    assert c.execute(
        "SELECT state FROM iot.channel_ingest WHERE event_id=%s", (row["event_id"],)
    ).fetchone() == ("STORED",)


def test_same_event_state_reentry_replaces_projection_without_double_counting(scene):
    c = scene["c"]
    row = insert_sample(scene)
    for run in range(2):
        if run:
            c.execute("UPDATE iot.channel_ingest SET state='DEAD' WHERE event_id=%s", (row["event_id"],))
            c.execute("UPDATE iot.channel_ingest SET state='STORED' WHERE event_id=%s", (row["event_id"],))
        c.execute("SET LOCAL ROLE huahai_history_indexer")
        value = c.execute("SELECT farm.history_process_batch(32)").fetchone()[0]
        c.execute("SET LOCAL ROLE NONE")
        assert value["errors"] == 0 and value["processed"] >= 1
        bucket_rows = c.execute(
            "SELECT bucket_seconds,bucket_index,sample_count,first_ms,last_ms,source_types "
            "FROM farm.history_source_buckets b JOIN farm.history_sample_projection p "
            "USING(organization_id,unit_id,gateway_id,source_key) "
            "WHERE p.event_id=%s ORDER BY bucket_seconds,bucket_index",
            (row["event_id"],),
        ).fetchall()
        if not run:
            original = bucket_rows
        else:
            assert bucket_rows == original
    assert (
        c.execute(
            "SELECT count(*) FROM farm.history_sample_projection WHERE event_id=%s", (row["event_id"],)
        ).fetchone()[0]
        == 1
    )
    assert c.execute(
        "SELECT phase FROM farm.history_projection_tasks WHERE event_id=%s", (row["event_id"],)
    ).fetchone() == ("DONE",)


def test_historical_cross_base_gateway_is_discovered_before_any_published_bucket(scene):
    # Source fixture is intentionally unclassified: missing coverage cannot be
    # advertised complete before the canonical builder proves or rejects it.
    c = scene["c"]
    gateway, move = uuid4(), uuid4()
    nodes = []
    for label in ("B", "C"):
        station, group, unit = uuid4(), uuid4(), uuid4()
        c.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type,status) "
            "VALUES(%s,%s,%s,%s,'AQUACULTURE','INACTIVE')",
            (station, scene["org"], str(station), "history150 synthetic " + label),
        )
        c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (station,))
        c.execute(
            "INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) "
            "VALUES(%s,%s,%s,'history150 synthetic group')",
            (group, scene["org"], station),
        )
        c.execute(
            "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name) "
            "VALUES(%s,%s,%s,%s,'POND','history150 synthetic pond')",
            (unit, scene["org"], station, group),
        )
        nodes.append((station, unit))
    c.execute(
        "INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id) VALUES(%s,%s,%s,%s)",
        (gateway, scene["station"], str(gateway), str(gateway)),
    )
    c.execute(
        "INSERT INTO farm.collection_changes(change_id,organization_id,record_id,revision,operation,"
        "change_kind,occurred_at,submitted_by,original_author_id,reason,payload,resources,before_value,"
        "after_value,review_requirement) VALUES(%s,%s,%s,1,'CREATE','DEPLOY',now(),%s,%s,"
        "'history150 synthetic historical timeline','{}','[]','{}','{}','EXEMPT')",
        (move, scene["org"], move, scene["actor"], scene["actor"]),
    )
    c.execute(
        "INSERT INTO farm.collection_resources(organization_id,kind,id,version,timeline_version) "
        "VALUES(%s,'GATEWAY',%s,1,1)",
        (scene["org"], gateway),
    )
    for index, (station, unit) in enumerate(nodes):
        c.execute(
            "INSERT INTO farm.gateway_deployment_periods(organization_id,gateway_id,version,station_id,"
            "unit_id,valid_from,valid_until,basis_change_id) VALUES(%s,%s,1,%s,%s,%s,%s,%s)",
            (
                scene["org"],
                gateway,
                station,
                unit,
                "2026-11-01T00:00:00Z" if not index else "2026-11-02T00:00:00Z",
                "2026-11-02T00:00:00Z" if not index else None,
                move,
            ),
        )
    row = deepcopy(scene["template"])
    row.update(
        event_id=str(uuid4()),
        gateway_id=str(gateway),
        message_id=str(uuid4()),
        storage_ts_ms=time.time_ns() // 1000,
        observed_at_ms=1793534400000,
    )
    row["frozen"].update(gateway_id=str(gateway), source_type="TEST_GENERATOR")
    c.execute(
        "INSERT INTO iot.channel_ingest SELECT (jsonb_populate_record(NULL::iot.channel_ingest,%s)).*",
        (Jsonb(row),),
    )
    first, last = row["observed_at_ms"], row["observed_at_ms"] + 1
    unit = nodes[0][1]
    reader = uuid4()
    c.execute(
        "INSERT INTO farm.business_users(user_id,display_name,status) "
        "VALUES(%s,'history150 scoped fixture','ACTIVE')",
        (reader,),
    )
    c.execute(
        "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode,status) "
        "VALUES(%s,%s,'FARMER','SCOPED','ACTIVE')",
        (scene["org"], reader),
    )
    set_scope(c, scene, actor=reader)
    assert c.execute("SELECT farm.can_read_unit(%s)", (unit,)).fetchone()[0] is False
    c.execute(
        "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
        "SELECT organization_id,membership_id,%s,%s FROM farm.company_memberships "
        "WHERE organization_id=%s AND user_id=%s",
        (unit, scene["actor"], scene["org"], reader),
    )
    assert c.execute("SELECT farm.can_read_unit(%s)", (unit,)).fetchone()[0] is True
    assert c.execute("SELECT farm.can_read_unit(%s)", (nodes[1][1],)).fetchone()[0] is False
    assert (
        c.execute("SELECT count(*) FROM farm.history_source_buckets WHERE unit_id=%s", (unit,)).fetchone()[0]
        == 0
    )
    assert gateway in {
        r[0] for r in c.execute("SELECT * FROM farm._history_unit_gateways(%s,%s,%s)", (unit, first, last))
    }
    actual = c.execute("SELECT farm.history_index_catalog(%s,%s,%s)", (unit, first, last)).fetchone()[0]
    assert actual["state"] == "BUILDING" and actual["reason_code"] == "HISTORY_INDEX_MISSING_COVERAGE"
    assert actual["items"] == []


def test_large_pending_queue_uses_exact_priority_index_instead_of_disk_sort(scene):
    c = scene["c"]
    c.execute(
        "UPDATE farm.history_projection_tasks SET phase='PENDING' WHERE task_id IN("
        "SELECT task_id FROM farm.history_projection_tasks WHERE kind='EVENT' AND phase='DONE' "
        "AND organization_id=%s AND gateway_id=%s ORDER BY task_id LIMIT 10000)",
        (scene["org"], scene["template"]["gateway_id"]),
    )
    c.execute("SET LOCAL ROLE huahai_history_write_owner")
    result = c.execute(
        "EXPLAIN(ANALYZE,FORMAT JSON,TIMING OFF) SELECT * FROM farm.history_projection_tasks t "
        "WHERE t.organization_id=%s AND t.gateway_id=%s AND t.kind='EVENT' AND t.phase='PENDING' "
        "AND t.retry_at<=clock_timestamp() ORDER BY(t.reason_code='STORED_CHANGE') DESC,"
        "t.since_ms DESC,t.task_id LIMIT 32 FOR UPDATE SKIP LOCKED",
        (scene["org"], scene["template"]["gateway_id"]),
    ).fetchone()[0][0]["Plan"]

    def nodes(value):
        yield value
        for child in value.get("Plans", []):
            yield from nodes(child)

    plans = list(nodes(result))
    assert result["Actual Rows"] == 32
    assert any(p.get("Index Name") == "history_event_pending_priority" for p in plans)
    assert not any(p["Node Type"] == "Sort" for p in plans)


def test_selected_series_pending_bad_sample_matches_original_canonical_json(scene):
    row = insert_sample(scene, quality="BAD")
    identity = (
        scene["c"]
        .execute("SELECT farm._history_classify_event(%s)->'source_identity'", (row["event_id"],))
        .fetchone()[0]
    )
    args = (
        scene["unit"],
        identity["metric_code"],
        row["observed_at_ms"],
        row["observed_at_ms"] + 1,
        False,
        identity["gateway_id"],
        identity["channel_id"],
        identity["point_id"],
        identity["physical_asset_id"],
        identity["asset_id"],
        500,
        identity["unit"],
        False,
    )
    actual = (
        scene["c"]
        .execute("SELECT farm.history_index_series(" + ",".join(["%s"] * 13) + ")", args)
        .fetchone()[0]
    )
    expected = (
        scene["c"]
        .execute("SELECT farm.screen_pond_telemetry(" + ",".join(["%s"] * 13) + ")", args)
        .fetchone()[0]
    )
    assert actual["state"] == "READY" and actual["items"] == expected and len(expected) == 1


def test_selected_series_rejects_changed_expected_frozen_hash(scene):
    row = scene["template"]
    identity = (
        scene["c"]
        .execute(
            "SELECT source_identity FROM farm.history_sample_projection WHERE event_id=%s", (row["event_id"],)
        )
        .fetchone()[0]
    )
    scene["c"].execute(
        "UPDATE farm.history_sample_projection SET frozen_hash=repeat('0',64) WHERE event_id=%s",
        (row["event_id"],),
    )
    args = (
        scene["unit"],
        identity["metric_code"],
        row["observed_at_ms"],
        row["observed_at_ms"] + 1,
        False,
        identity["gateway_id"],
        identity["channel_id"],
        identity["point_id"],
        identity["physical_asset_id"],
        identity["asset_id"],
        48,
        identity["unit"],
        False,
    )
    actual = (
        scene["c"]
        .execute("SELECT farm.history_index_series(" + ",".join(["%s"] * 13) + ")", args)
        .fetchone()[0]
    )
    assert actual["state"] == "STALE" and actual["items"] == []


def test_metadata_fences_a_visible_bootstrap_before_any_event_or_projection(scene):
    c = scene["c"]
    event, gateway, first = c.execute(
        "SELECT e.event_id,e.gateway_id,e.observed_at_ms FROM iot.channel_ingest e "
        "LEFT JOIN farm.history_sample_projection p USING(event_id) "
        "LEFT JOIN farm.history_projection_coverage h ON h.organization_id=%s "
        "AND h.gateway_id=e.gateway_id AND h.utc_hour_index=floor(e.observed_at_ms::numeric/3600000)::bigint "
        "WHERE e.gateway_id=%s AND e.state='STORED' AND e.stored_at IS NOT NULL "
        "AND p.event_id IS NULL AND h.gateway_id IS NULL ORDER BY e.observed_at_ms DESC LIMIT 1",
        (scene["org"], scene["template"]["gateway_id"]),
    ).fetchone()
    assert (
        c.execute(
            "SELECT farm.history_request_window(%s,%s,%s)", (scene["unit"], first, first + 1)
        ).fetchone()[0]
        > 0
    )
    assert (
        c.execute(
            "SELECT count(*) FROM farm.history_projection_tasks WHERE event_id=%s", (event,)
        ).fetchone()[0]
        == 0
    )
    c.execute(
        "SELECT farm._history_dirty_known_input(%s,%s,%s,%s,'AUDIT_METADATA_IN_FLIGHT','{}')",
        (scene["org"], gateway, first, first + 1),
    )
    assert (
        c.execute(
            "SELECT count(*) FROM farm.history_projection_tasks WHERE kind='RANGE' "
            "AND organization_id=%s AND gateway_id=%s AND since_ms<=%s AND until_ms>%s",
            (scene["org"], gateway, first, first),
        ).fetchone()[0]
        > 0
    )


def test_argument_default_drift_is_sealed_without_changing_the_function_body(scene):
    c = scene["c"]
    signature = "farm._history_dirty_known_input(uuid,uuid,bigint,bigint,text,jsonb)"
    definition, original_body = c.execute(
        "SELECT pg_get_functiondef(oid),prosrc FROM pg_proc WHERE oid=to_regprocedure(%s)", (signature,)
    ).fetchone()
    marker = "DEFAULT '{}'::jsonb"
    assert definition.count(marker) == 1
    c.execute(definition.replace(marker, 'DEFAULT \'{"point_id":"unrelated"}\'::jsonb', 1))
    assert (
        c.execute("SELECT prosrc FROM pg_proc WHERE oid=to_regprocedure(%s)", (signature,)).fetchone()[0]
        == original_body
    )
    assert c.execute("SELECT farm._history_contract_ok()").fetchone()[0] is False
    assert c.execute("SELECT farm.history_process_batch(32)").fetchone()[0]["state"] == "CONTRACT_MISMATCH"
