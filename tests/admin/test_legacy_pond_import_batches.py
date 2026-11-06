"""分块传输与回执回归；PG只允许显式55239微型合成库，不访问真实副本。"""

import importlib.util
import json
import os
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "legacy_batches_test", ROOT / "scripts/farm/legacy_pond_import_batches.py"
)
B = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(B)


@pytest.fixture
def db():
    path = os.environ.get("HUAI_LEGACY_BATCH_TEST_DSN_FILE")
    if not path:
        pytest.skip("需要显式55239微型隔离库")
    dsn = B.guarded_dsn(Path(path))
    options = conninfo_to_dict(dsn)
    assert options["port"] == "55239" and options["dbname"].startswith("huahai_farm_audit_pond_context_")
    with psycopg.connect(dsn, autocommit=True) as c:
        # 仅本fixture自有微型库，实际SQL085/102验证不可变映射和旧预警历史。
        c.execute("DROP SCHEMA IF EXISTS farm,admin_rpc,iot,iam CASCADE")
        c.execute("""
        CREATE EXTENSION IF NOT EXISTS pgcrypto;
        DO $$ BEGIN
          IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_farm_iot_read_owner') THEN
            CREATE ROLE huahai_farm_iot_read_owner;
            CREATE ROLE huahai_farm_runtime;
            CREATE ROLE huahai_admin_login;
          END IF;
        END $$;
        CREATE SCHEMA farm; CREATE SCHEMA iot; CREATE SCHEMA iam; CREATE SCHEMA admin_rpc;
        CREATE TABLE iam.admin_users(user_id uuid PRIMARY KEY,status text,credential text);
        CREATE TABLE iot.stations(station_id uuid PRIMARY KEY,organization_id uuid);
        CREATE TABLE farm.management_groups(group_id uuid,station_id uuid,organization_id uuid);
        CREATE TABLE farm.production_units(unit_id uuid PRIMARY KEY,organization_id uuid,station_id uuid,
          group_id uuid,unit_type text,code text,name text,UNIQUE(organization_id,station_id,unit_id));
        CREATE TABLE iot.gateways(gateway_id uuid PRIMARY KEY,station_id uuid,node_id text,gateway_code text);
        CREATE TABLE iot.gateway_credentials(gateway_id uuid,credential_hash text);
        CREATE TABLE iot.sensor_configuration_state(gateway_id uuid,desired_revision bigint,
          reported_revision bigint);
        CREATE TABLE iot.sensor_configuration_versions(gateway_id uuid,revision bigint,payload_hash text,
          canonical_payload text,created_at timestamptz DEFAULT now()-interval '1 day');
        CREATE TABLE farm.gateway_pond_targets(gateway_id uuid PRIMARY KEY,organization_id uuid,
          station_id uuid,
          unit_id uuid,recorded_at timestamptz,recorded_by uuid,basis text);
        CREATE TABLE farm.collection_resources(kind text,id uuid);
        CREATE TABLE farm.unit_point_bindings(point_id uuid,unit_id uuid,organization_id uuid,
          valid_from timestamptz,valid_until timestamptz);
        CREATE TABLE farm.pond_measurement_points(point_id uuid,unit_id uuid,organization_id uuid,
          recorded_at timestamptz);
        CREATE TABLE iot.measurement_points(point_id uuid,station_id uuid,name text);
        CREATE TABLE farm.batch_profiles(batch_id uuid);
        CREATE TABLE iot.production_batches(batch_id uuid,station_id uuid);
        CREATE FUNCTION admin_rpc.batch_json(iot.production_batches)
          RETURNS jsonb LANGUAGE sql AS 'SELECT to_jsonb($1)';
        CREATE TABLE iot.inspection_records(inspection_id uuid,batch_id uuid,result_status text,
          cancelled_at timestamptz,created_at timestamptz,reported_at timestamptz);
        CREATE FUNCTION admin_rpc.inspection_json(iot.inspection_records)
          RETURNS jsonb LANGUAGE sql AS 'SELECT to_jsonb($1)';
        CREATE TABLE iot.decision_advice(advice_id uuid,station_id uuid,review_status text,
          generated_at timestamptz);
        CREATE FUNCTION admin_rpc.phase4_advice_json(iot.decision_advice)
          RETURNS jsonb LANGUAGE sql AS 'SELECT to_jsonb($1)';
        CREATE TABLE iot.channel_ingest(event_id uuid PRIMARY KEY,station_id uuid,gateway_id uuid,state text,
          stored_at timestamptz,observed_at_ms bigint,frozen jsonb);
        -- 合成identity刻意包括高精度jsonb；测试运输边界，不冒充真实配置归属证明。
        CREATE FUNCTION farm.screen_pond_channel_identity(uuid) RETURNS jsonb LANGUAGE sql AS
          'SELECT frozen FROM iot.channel_ingest WHERE event_id=$1
            AND frozen->>''valid'' IS DISTINCT FROM ''false''';
        CREATE TABLE iot.ingest_messages(message_id uuid PRIMARY KEY,gateway_id uuid,status text,
          processed_at timestamptz,raw_json jsonb);
        CREATE TABLE iot.observation_events(event_id uuid PRIMARY KEY,ingest_message_id uuid,
          station_id uuid,batch_id uuid,created_at timestamptz,observed_at timestamptz,metadata jsonb);
        CREATE TABLE iot.alerts(alert_id uuid PRIMARY KEY,station_id uuid,created_at timestamptz,
          triggered_at timestamptz,updated_at timestamptz,status text,evidence jsonb,
          severity text,title text);
        CREATE FUNCTION farm.company() RETURNS uuid LANGUAGE sql AS
          'SELECT nullif(current_setting(''farm.organization_id'',true),'''')::uuid';
        CREATE FUNCTION farm.can_read_unit(uuid) RETURNS boolean LANGUAGE sql AS 'SELECT $1 IS NOT NULL';
        CREATE FUNCTION farm.reject_history_mutation() RETURNS trigger LANGUAGE plpgsql AS
          $$BEGIN RAISE EXCEPTION 'immutable'; END$$;
        CREATE FUNCTION farm.collection_evidence_target(jsonb) RETURNS jsonb LANGUAGE sql AS
          'SELECT ''{"managed":false}''::jsonb';
        CREATE FUNCTION farm.overview_iot(uuid[],uuid[],integer[]) RETURNS jsonb LANGUAGE sql AS
          'SELECT jsonb_build_object(''alerts'',coalesce(jsonb_agg(to_jsonb(a)),''[]'')) FROM iot.alerts a';
        CREATE TABLE farm.declared_configs(gateway_id uuid,unit_id uuid,revision bigint,manifest_id uuid);
        CREATE FUNCTION admin_rpc.pond_declare_legacy_configuration(uuid,uuid,bigint,uuid) RETURNS void
          LANGUAGE sql AS 'INSERT INTO farm.declared_configs VALUES($1,$2,$3,$4)';
        """)
        c.execute((ROOT / "sql/postgresql/farm/085_legacy_pond_mapping.sql").read_text())
        c.execute(
            "ALTER FUNCTION farm.overview_iot(uuid[],uuid[],integer[]) OWNER TO huahai_farm_iot_read_owner"
        )
        c.execute((ROOT / "sql/postgresql/farm/102_legacy_pond_alert_history.sql").read_text())
        c.execute(
            "GRANT USAGE ON SCHEMA farm,iot,iam TO huahai_farm_iot_read_owner; "
            "GRANT SELECT ON ALL TABLES IN SCHEMA farm,iot,iam TO huahai_farm_iot_read_owner"
        )
        ids = {key: uuid4() for key in ("org", "station", "group", "actor", "gateway")}
        c.execute("INSERT INTO iam.admin_users VALUES(%s,'ACTIVE','synthetic-credential')", (ids["actor"],))
        c.execute("INSERT INTO iot.stations VALUES(%s,%s)", (ids["station"], ids["org"]))
        c.execute(
            "INSERT INTO farm.management_groups VALUES(%s,%s,%s)", (ids["group"], ids["station"], ids["org"])
        )
        c.execute(
            "INSERT INTO iot.gateways VALUES(%s,%s,'synthetic-node','synthetic-code')",
            (ids["gateway"], ids["station"]),
        )
        c.execute(
            "INSERT INTO iot.gateway_credentials VALUES(%s,'synthetic-device-secret-hash')", (ids["gateway"],)
        )
        c.execute("INSERT INTO iot.sensor_configuration_state VALUES(%s,1,1)", (ids["gateway"],))
        c.execute(
            "INSERT INTO iot.sensor_configuration_versions"
            "(gateway_id,revision,payload_hash,canonical_payload) "
            "VALUES(%s,1,%s,'{\"devices\":[]}')",
            (ids["gateway"], "a" * 64),
        )
        yield c, ids


def planned(db, size=5000):
    c, ids = db
    return B.plan(c, ids["station"], ids["group"], ids["actor"], "b" * 64, size)


def channels(db, count, invalid=0):
    c, ids = db
    c.execute(
        "INSERT INTO iot.channel_ingest SELECT lpad(to_hex(n),32,'0')::uuid,%s,%s,'STORED',"
        "now()-interval '1 day',1,jsonb_build_object('valid',n>=%s,'value',"
        "0.12345678901234567890123456789::numeric) FROM generate_series(0,%s) n",
        (ids["station"], ids["gateway"], invalid, count - 1),
    )


def originals(c):
    return {
        name: c.execute(
            f"SELECT md5(coalesce(string_agg(to_jsonb(t)::text,'' ORDER BY to_jsonb(t)::text),'')) "
            f"FROM {name} t"
        ).fetchone()[0]
        for name in (
            "iot.channel_ingest",
            "iot.ingest_messages",
            "iot.observation_events",
            "iot.alerts",
            "iot.gateways",
            "iot.gateway_credentials",
            "iot.sensor_configuration_versions",
            "iot.sensor_configuration_state",
            "iam.admin_users",
        )
    }


def test_large_pages_cover_zero_uuid_and_resume_after_commit_without_local_checkpoint(db):
    c, _ = db
    channels(db, 10007)
    before = originals(c)
    root = planned(db)
    sha = B.digest(root)
    assert [item["count"] for item in root["chunks"]] == [5000, 5000, 7]
    assert len(json.dumps(root)) < 7000
    assert not c.execute("SELECT 1 FROM farm.production_units").fetchone()
    B.apply_chunk(c, root, sha, root["chunks"][0])
    assert not c.execute("SELECT 1 FROM farm.gateway_pond_targets").fetchone()
    assert sum(item["count"] for item in planned(db)["chunks"]) == 10007
    # 未完成块确实已能被原读取函数读取，不能把脚本进度当作发布门禁。
    c.execute("SELECT set_config('farm.organization_id',%s,false)", (root["organization_id"],))
    partial = c.execute(
        "SELECT farm.legacy_pond_target(%s,'CHANNEL_EVENT',%s)",
        (root["unit_id"], str(UUID(int=0))),
    ).fetchone()[0]
    assert partial["control_eligible"] is False
    logs = []
    result = B.apply(c, root, sha, logs.append)
    assert result["status"] == "COMPLETE_LOCAL_IMPORT_ONLY" and json.loads(logs[0])["replayed"]
    assert B.apply(c, root, sha, logs.append)["replayed"]
    assert (
        c.execute("SELECT count(*) FROM farm.legacy_pond_import_items WHERE kind='CHANNEL_EVENT'").fetchone()[
            0
        ]
        == 10007
    )
    assert c.execute("SELECT count(*) FROM farm.gateway_pond_targets").fetchone()[0] == 1
    assert c.execute("SELECT count(*) FROM farm.declared_configs").fetchone()[0] == 1
    assert not c.execute(
        "SELECT 1 FROM farm.legacy_pond_imports WHERE manifest::text LIKE '%original_identity%'"
    ).fetchone()
    assert c.execute(
        "SELECT bool_and(original_identity=(SELECT frozen FROM iot.channel_ingest "
        "WHERE event_id=resource_id::uuid)) FROM farm.legacy_pond_import_items WHERE kind='CHANNEL_EVENT'"
    ).fetchone()[0]
    assert originals(c) == before


def test_sparse_pages_do_not_stop_before_later_valid_candidates(db):
    channels(db, 10004, invalid=10001)
    root = planned(db)
    assert [chunk["count"] for chunk in root["chunks"]] == [0, 0, 3]
    B.apply(db[0], root, B.digest(root), lambda value: None)
    assert (
        db[0]
        .execute("SELECT count(*) FROM farm.legacy_pond_import_items WHERE kind='CHANNEL_EVENT'")
        .fetchone()[0]
        == 3
    )


def test_observation_precision_explicit_attribution_and_alert_history(db):
    c, ids = db
    for metadata in ("{}", '{"unit_id":"already-assigned"}'):
        message, event = uuid4(), uuid4()
        c.execute(
            "INSERT INTO iot.ingest_messages VALUES(%s,%s,'PROCESSED',now()-interval '1 day',"
            "'{\"value\":0.12345678901234567890123456789}')",
            (message, ids["gateway"]),
        )
        c.execute(
            "INSERT INTO iot.observation_events VALUES(%s,%s,%s,NULL,now()-interval '1 day',"
            "now()-interval '1 day',%s::jsonb)",
            (event, message, ids["station"], metadata),
        )
    alert = uuid4()
    c.execute(
        "INSERT INTO iot.alerts VALUES(%s,%s,now()-interval '1 day',now()-interval '1 day',"
        "now()-interval '1 day','OPEN','{}','HIGH','历史预警')",
        (alert, ids["station"]),
    )
    root = planned(db)
    assert sum(chunk["count"] for chunk in root["chunks"]) == 1
    before = originals(c)
    B.apply(c, root, B.digest(root), lambda value: None)
    raw = c.execute(
        "SELECT original_identity::text FROM farm.legacy_pond_import_items WHERE kind='LEGACY_OBSERVATION'"
    ).fetchone()[0]
    assert "0.12345678901234567890123456789" in raw
    c.execute("SELECT set_config('farm.organization_id',%s,false)", (str(ids["org"]),))
    history = c.execute("SELECT farm.screen_pond_legacy_alerts(%s)", (root["unit_id"],)).fetchone()[0]
    assert history["items"][0]["historical_only"] is True
    assert history["items"][0]["notification_eligible"] is False
    assert history["items"][0]["original_status"] == "OPEN"
    assert c.execute("SELECT farm.overview_iot(NULL,NULL,NULL)").fetchone()[0]["alerts"] == []
    assert originals(c) == before


def test_digest_same_name_and_changed_chunk_fail_closed(db):
    c, ids = db
    channels(db, 2)
    root = planned(db, 1)
    sha = B.digest(root)
    with pytest.raises(ValueError, match="根清单"):
        B.apply(c, root, "0" * 64)
    c.execute(
        "INSERT INTO farm.production_units VALUES(%s,%s,%s,%s,'POND','other','测试1塘')",
        (uuid4(), ids["org"], ids["station"], ids["group"]),
    )
    with pytest.raises(ValueError, match="同名塘"):
        B.apply(c, root, sha)
    assert not c.execute("SELECT 1 FROM farm.legacy_pond_imports").fetchone()


def test_chunk_change_and_receipt_conflict_do_not_bind_or_mark_complete(db):
    c, _ = db
    channels(db, 2)
    root = planned(db, 1)
    sha = B.digest(root)
    B.apply_chunk(c, root, sha, root["chunks"][0])
    conflicting = deepcopy(root)
    conflicting["source_sha256"] = "c" * 64
    with pytest.raises(ValueError, match="回执"):
        B.apply(c, conflicting, B.digest(conflicting))
    c.execute("UPDATE iot.channel_ingest SET frozen='{}' WHERE event_id=%s", (root["chunks"][1]["last"],))
    with pytest.raises(ValueError, match="原资料"):
        B.apply(c, root, sha, lambda value: None)
    assert not c.execute("SELECT 1 FROM farm.gateway_pond_targets").fetchone()
    assert not c.execute(
        "SELECT 1 FROM farm.legacy_pond_imports WHERE manifest_id=%s", (root["manifest_id"],)
    ).fetchone()
    with pytest.raises(ValueError, match="尚有未提交块"):
        B.finalize(c, root, sha)


def test_final_binding_failure_rolls_back_final_receipt_and_can_resume(db):
    c, _ = db
    channels(db, 1)
    root = planned(db)
    sha = B.digest(root)
    c.execute(
        "CREATE OR REPLACE FUNCTION admin_rpc.pond_declare_legacy_configuration(uuid,uuid,bigint,uuid) "
        "RETURNS void LANGUAGE plpgsql AS $$BEGIN RAISE EXCEPTION 'synthetic-failure'; END$$"
    )
    with pytest.raises(psycopg.errors.RaiseException, match="synthetic-failure"):
        B.apply(c, root, sha, lambda value: None)
    assert c.execute("SELECT count(*) FROM farm.legacy_pond_import_items").fetchone()[0] == 1
    assert not c.execute("SELECT 1 FROM farm.gateway_pond_targets").fetchone()
    assert not c.execute(
        "SELECT 1 FROM farm.legacy_pond_imports WHERE manifest_id=%s", (root["manifest_id"],)
    ).fetchone()
    c.execute(
        "CREATE OR REPLACE FUNCTION admin_rpc.pond_declare_legacy_configuration(uuid,uuid,bigint,uuid) "
        "RETURNS void LANGUAGE sql AS 'INSERT INTO farm.declared_configs VALUES($1,$2,$3,$4)'"
    )
    assert B.apply(c, root, sha, lambda value: None)["status"] == "COMPLETE_LOCAL_IMPORT_ONLY"


def test_chunk_insert_failure_is_atomic(db):
    c, _ = db
    channels(db, 2)
    root = planned(db)
    c.execute(
        "CREATE FUNCTION farm.synthetic_reject_item() RETURNS trigger LANGUAGE plpgsql AS $$BEGIN "
        "IF NEW.resource_id='00000000-0000-0000-0000-000000000001' THEN "
        "RAISE EXCEPTION 'synthetic-item-failure'; END IF; RETURN NEW; END$$; "
        "CREATE TRIGGER synthetic_reject_item BEFORE INSERT ON farm.legacy_pond_import_items "
        "FOR EACH ROW EXECUTE FUNCTION farm.synthetic_reject_item()"
    )
    with pytest.raises(psycopg.errors.RaiseException, match="synthetic-item-failure"):
        B.apply(c, root, B.digest(root), lambda value: None)
    assert not c.execute("SELECT 1 FROM farm.legacy_pond_imports").fetchone()
    assert not c.execute("SELECT 1 FROM farm.legacy_pond_import_items").fetchone()
    assert not c.execute("SELECT 1 FROM farm.production_units").fetchone()


def test_changed_binding_after_plan_is_rejected_before_any_new_chunk(db):
    c, ids = db
    channels(db, 1)
    root = planned(db)
    existing_unit = uuid4()
    c.execute(
        "INSERT INTO farm.gateway_pond_targets VALUES(%s,%s,%s,%s,now(),%s,'REGISTERED_PLAN')",
        (ids["gateway"], ids["org"], ids["station"], existing_unit, ids["actor"]),
    )
    with pytest.raises(ValueError, match="当前归属"):
        B.apply(c, root, B.digest(root), lambda value: None)
    assert not c.execute("SELECT 1 FROM farm.legacy_pond_imports").fetchone()
    assert c.execute("SELECT unit_id FROM farm.gateway_pond_targets").fetchone()[0] == existing_unit


@pytest.mark.parametrize("field", ["cutoff_at", "actor_id"])
def test_receipt_replay_rejects_conflicting_cutoff_or_actor_even_with_same_summary(db, field):
    c, _ = db
    channels(db, 1)
    root = planned(db)
    sha = B.digest(root)
    conflicting = deepcopy(root)
    if field == "cutoff_at":
        conflicting[field] = "2000-01-01T00:00:00+00:00"
    else:
        conflicting[field] = str(uuid4())
        c.execute(
            "INSERT INTO iam.admin_users VALUES(%s,'ACTIVE','other-synthetic-credential')",
            (conflicting[field],),
        )
    with c.transaction():
        B.ensure_unit(c, root, sha)
        B.insert(c, conflicting, root["manifest_id"], B.final_summary(root, sha), [])
    with pytest.raises(ValueError, match="回执"):
        B.apply(c, root, sha, lambda value: None)
    assert not c.execute("SELECT 1 FROM farm.legacy_pond_import_items").fetchone()


def test_oversized_page_is_rejected_without_transferring_identity_text(db, monkeypatch):
    c, _ = db
    channels(db, 1)
    root = planned(db)
    monkeypatch.setattr(B, "MAX_PAGE_BYTES", 1)

    def execute(sql, params):
        rows = c.execute(sql, params).fetchall()
        assert rows[0][3] > 1
        assert all(row[1] is None and row[2] is None for row in rows)
        return SimpleNamespace(fetchall=lambda: rows)

    with pytest.raises(ValueError, match="单块身份"):
        B.event_page(SimpleNamespace(execute=execute), root, "CHANNEL_EVENT", None)
    assert not c.execute("SELECT 1 FROM farm.production_units").fetchone()


def test_shanghai_timezone_plan_import_and_original_observation_read_path(db):
    c, ids = db
    c.execute("SET TIME ZONE 'Asia/Shanghai'")
    message, event = uuid4(), uuid4()
    c.execute(
        "INSERT INTO iot.ingest_messages VALUES(%s,%s,'PROCESSED',now()-interval '1 day',"
        "'{\"value\":0.12345678901234567890123456789}')",
        (message, ids["gateway"]),
    )
    c.execute(
        "INSERT INTO iot.observation_events VALUES(%s,%s,%s,NULL,now()-interval '1 day',"
        "now()-interval '1 day','{}')",
        (event, message, ids["station"]),
    )
    c.execute(
        "ALTER TABLE iot.observation_events ADD metric_code integer DEFAULT 41206,"
        "ADD value_text text DEFAULT '5.6',ADD source_type text DEFAULT 'TEST_GENERATOR',"
        "ADD quality text DEFAULT 'GOOD'; ALTER TABLE iot.ingest_messages "
        "ADD received_at timestamptz DEFAULT now()-interval '1 day'"
    )
    source = (ROOT / "sql/postgresql/farm/086_screen_pond_reads.sql").read_text()
    # 直接安装原读取函数，验证其未设置TimeZone时的实际jsonb身份比较。
    c.execute(
        source[
            source.index("CREATE FUNCTION farm.screen_pond_legacy_observations") : source.rindex("COMMIT;")
        ]
    )
    alert = uuid4()
    c.execute(
        "INSERT INTO iot.alerts VALUES(%s,%s,now()-interval '1 day',now()-interval '1 day',"
        "now()-interval '1 day','OPEN','{}','HIGH','旧预警')",
        (alert, ids["station"]),
    )
    root = planned(db)
    assert root["database_timezone"] == "Asia/Shanghai"
    assert root["cutoff_at"].endswith("+08:00")
    assert B.apply(c, root, B.digest(root), lambda value: None)["status"] == "COMPLETE_LOCAL_IMPORT_ONLY"
    assert c.execute("SHOW TimeZone").fetchone()[0] == "Asia/Shanghai"
    assert (
        c.execute(
            "SELECT original_identity#>>'{observation,observed_at}' "
            "FROM farm.legacy_pond_import_items WHERE kind='LEGACY_OBSERVATION'"
        )
        .fetchone()[0]
        .endswith("+08:00")
    )
    c.execute("SELECT set_config('farm.organization_id',%s,false)", (str(ids["org"]),))
    rows = c.execute(
        "SELECT farm.screen_pond_legacy_observations(%s,"
        "(extract(epoch FROM (now()-interval '2 days'))*1000)::bigint,"
        "(extract(epoch FROM now())*1000)::bigint)",
        (root["unit_id"],),
    ).fetchone()[0]
    assert len(rows) == 1 and rows[0]["event_id"] == str(event) and rows[0]["value_text"] == "5.6"
    alerts = c.execute("SELECT farm.screen_pond_legacy_alerts(%s)", (root["unit_id"],)).fetchone()[0]
    assert alerts["items"][0]["alert_id"] == str(alert) and alerts["items"][0]["historical_only"]


def test_resume_refuses_changed_session_timezone_without_writing(db):
    c, _ = db
    channels(db, 1)
    c.execute("SET TIME ZONE 'Asia/Shanghai'")
    root = planned(db)
    c.execute("SET TIME ZONE 'UTC'")
    with pytest.raises(ValueError, match="连接时区与根清单不一致"):
        B.apply(c, root, B.digest(root), lambda value: None)
    assert not c.execute("SELECT 1 FROM farm.production_units").fetchone()
    assert not c.execute("SELECT 1 FROM farm.legacy_pond_imports").fetchone()
    assert c.execute("SHOW TimeZone").fetchone()[0] == "UTC"


@pytest.mark.parametrize(
    "dsn",
    [
        "host=production.example port=55238 dbname=huahai_live_restore_20261105",
        "host=127.0.0.1 port=5432 dbname=huahai_live_restore_20261105",
        "host=127.0.0.1 port=55238 dbname=postgres",
        "host=127.0.0.1 hostaddr=8.8.8.8 port=55238 dbname=huahai_live_restore_20261105",
    ],
)
def test_cli_dsn_guard_rejects_other_destinations_before_connection(tmp_path, dsn):
    path = tmp_path / "dsn"
    path.write_text(dsn)
    path.chmod(0o600)
    with pytest.raises(ValueError, match="白名单"):
        B.guarded_dsn(path)


def test_offline_guard_rejects_another_client(db):
    c, _ = db
    with (
        psycopg.connect(B.guarded_dsn(Path(os.environ["HUAI_LEGACY_BATCH_TEST_DSN_FILE"]))),
        pytest.raises(ValueError, match="其他客户端"),
    ):
        B.offline(c)


def test_cli_plan_apply_and_replay_use_private_root_and_explicit_offline_flag(db, tmp_path):
    c, ids = db
    channels(db, 3)
    c.close()
    manifest = tmp_path / "root.json"
    command = [
        sys.executable,
        str(ROOT / "scripts/farm/legacy_pond_import_batches.py"),
        "--owner-dsn-file",
        os.environ["HUAI_LEGACY_BATCH_TEST_DSN_FILE"],
        "--manifest",
        str(manifest),
    ]
    env = os.environ | {"PYTHONPATH": str(ROOT / "src")}
    assert subprocess.run(command, env=env, capture_output=True).returncode == 2
    command.append("--application-and-workers-stopped")
    plan_args = [
        "--station",
        str(ids["station"]),
        "--group",
        str(ids["group"]),
        "--actor",
        str(ids["actor"]),
        "--source-sha256",
        "b" * 64,
        "--page-size",
        "2",
    ]
    result = subprocess.run(command + plan_args, env=env, capture_output=True, text=True, check=True)
    planned_result = json.loads(result.stdout)
    assert planned_result["status"] == "PLANNED_OFFLINE_NOT_IMPORTED"
    assert manifest.stat().st_mode & 0o777 == 0o600
    for replayed in (False, True):
        result = subprocess.run(
            command + ["--apply-sha256", planned_result["sha256"]],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        final = json.loads(result.stdout.splitlines()[-1])
        assert final["status"] == "COMPLETE_LOCAL_IMPORT_ONLY" and final["replayed"] is replayed
