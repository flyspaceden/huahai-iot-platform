"""Disposable PostgreSQL proof for complete bounded V2 trends and station scope."""

# ruff: noqa: F401,F811 -- imported pytest fixtures are injected by name
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.errors import QueryCanceled
from psycopg.types.json import Jsonb
from test_mqtt_admin_postgres import db  # noqa: F401
from test_sensor_config_journal import config, journal  # noqa: F401

from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.screens_channels import ScreenChannelReader
from huahai_iot_admin.screens_repository import PostgresScreenStore

ROOT = Path(__file__).resolve().parents[2]


def _migration(connection, relative):
    raw = (ROOT / relative).read_text()
    connection.execute("\n".join(line for line in raw.splitlines() if not line.lstrip().startswith("\\")))


def test_summary_covers_more_than_raw_limit_and_rejects_foreign_channel(db, journal):
    config_repo, station, gateway, node = journal
    saved = config_repo.save(gateway, config(node), 0, "summary-test")
    assert saved["revision"] == 1
    with psycopg.connect(db[0]) as connection:
        for relative in (
            "sql/postgresql/sensor_config/004_channel_telemetry.sql",
            "sql/postgresql/sensor_config/005_measurement_points.sql",
            "sql/postgresql/sensor_config/002_template_catalog.sql",
            "sql/postgresql/screens/000_iam_isolation.sql",
            "sql/postgresql/screens/001_screens.sql",
            "sql/postgresql/migrations/026_water_sensor_channels.sql",
        ):
            _migration(connection, relative)
        connection.commit()
        with pytest.raises(RuntimeError, match="POSTGRES_SCREEN_RPC_CONTRACT_UNAVAILABLE"):
            PostgresScreenStore(config_repo.repository).validate_contract()
        _migration(connection, "sql/postgresql/screens/002_channel_trend_summary.sql")
        payload_hash = connection.execute(
            "SELECT payload_hash FROM iot.sensor_configuration_versions WHERE gateway_id=%s AND revision=1",
            (gateway,),
        ).fetchone()[0]
        connection.execute("UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_id=%s", (gateway,))
        connection.execute(
            "UPDATE iot.sensor_configuration_state SET reported_revision=1,reported_hash=%s,"
            "sync_status='APPLIED' WHERE gateway_id=%s",
            (payload_hash, gateway),
        )
        start = datetime.now(UTC) - timedelta(hours=6)
        start_ms = int(start.timestamp() * 1000)
        end_ms = int((start + timedelta(hours=6)).timestamp() * 1000)
        rows = []
        for index in range(1200):
            observed_ms = start_ms + index * 15_000
            frozen = {
                "channel_id": "temperature-1",
                "metric_code": 41301,
                "config_revision": 1,
                "binding_revision": 1,
                "observed_at_ms": observed_ms,
                "value": 20,
                "quality": "GOOD",
                "source_type": "DEVICE",
            }
            rows.append(
                (
                    gateway,
                    station,
                    f"summary-{index}",
                    "a" * 64,
                    Jsonb(frozen),
                    hashlib.sha256(f"{gateway}:temperature-1:1".encode()).hexdigest(),
                    observed_ms,
                    observed_ms,
                )
            )
        for extra_index, (suffix, revision, quality, value) in enumerate(
            (
                ("suspect", 1, "SUSPECT", 30),
                ("bad", 1, "BAD", 100),
                ("old-binding", 0, "GOOD", 999),
                ("end-boundary", 1, "GOOD", 888),
            )
        ):
            observed_ms = (
                end_ms if suffix == "end-boundary" else start_ms + (1100 + extra_index) * 15_000 + 1_000
            )
            frozen = {
                "channel_id": "temperature-1",
                "metric_code": 41301,
                "config_revision": revision,
                "binding_revision": 1,
                "observed_at_ms": observed_ms,
                "value": value,
                "quality": quality,
                "source_type": "DEVICE",
            }
            rows.append(
                (
                    gateway,
                    station,
                    f"summary-{suffix}",
                    "a" * 64,
                    Jsonb(frozen),
                    hashlib.sha256(f"{gateway}:temperature-1:1".encode()).hexdigest(),
                    observed_ms,
                    observed_ms,
                )
            )
        # 同基地的旧通道会占时间索引；迟到数据的存储时间可以晚于窗口终点。
        for index in range(6000):
            observed_ms = start_ms + index * 3_000
            frozen = {
                "channel_id": "historical-other",
                "metric_code": 41301,
                "config_revision": 1,
                "binding_revision": 1,
                "observed_at_ms": observed_ms,
                "value": 999,
                "quality": "GOOD",
                "source_type": "DEVICE",
            }
            rows.append(
                (
                    gateway,
                    station,
                    f"other-{index}",
                    "a" * 64,
                    Jsonb(frozen),
                    hashlib.sha256(f"{gateway}:historical-other:1".encode()).hexdigest(),
                    observed_ms,
                    observed_ms,
                )
            )
        late_ms = start_ms + 17_000_000
        late = {
            "channel_id": "temperature-1",
            "metric_code": 41301,
            "config_revision": 1,
            "binding_revision": 1,
            "observed_at_ms": late_ms,
            "value": 20,
            "quality": "GOOD",
            "source_type": "DEVICE",
        }
        rows.append(
            (
                gateway,
                station,
                "late-arrival",
                "a" * 64,
                Jsonb(late),
                hashlib.sha256(f"{gateway}:temperature-1:1".encode()).hexdigest(),
                end_ms + 60_000,
                late_ms,
            )
        )
        connection.cursor().executemany(
            "INSERT INTO iot.channel_ingest(gateway_id,station_id,message_id,payload_hash,"
            "canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state) "
            "VALUES(%s,%s,%s,%s,'{}',%s,%s,%s,%s,'STORED')",
            rows,
        )
        connection.execute("ANALYZE iot.channel_ingest")
    reader = ScreenChannelReader(config_repo.repository)
    PostgresScreenStore(config_repo.repository).validate_contract()
    station_record = config_repo.repository.get_station(station)
    with pytest.raises(MetadataRepositoryError) as deadline:
        config_repo.repository._protected_rpc(
            "station.read",
            "SELECT pg_sleep(0.3)",
            organization_id=station_record.organization_id,
            station_id=station_record.station_id,
            statement_timeout_ms=100,
        )
    assert isinstance(deadline.value.__cause__, QueryCanceled)
    channel = next(c for c in reader.catalog(station_record) if c["channel_id"] == "temperature-1")

    # Legacy policies are slow references; test the real bounded reader again after SQL011.
    def reference_summary(since_ms=start_ms, until_ms=end_ms):
        return config_repo.repository._protected_rpc(
            "station.read",
            "SELECT admin_rpc.screen_channel_summary(%s::uuid,%s::uuid,%s,%s,%s,%s)",
            (station, gateway, channel["channel_id"], since_ms, until_ms, 48),
            organization_id=station_record.organization_id,
            station_id=station,
            statement_timeout_ms=30_000,
        )

    result = reference_summary()
    assert len(result) == 48
    assert sum(item["sample_count"] for item in result) == 1202
    assert sum(item["excluded_count"] for item in result) == 1
    assert any(item["quality"] == "SUSPECT" for item in result)
    assert any(item["source_types"] == ["DEVICE"] for item in result)
    assert max(item["maximum"] or 0 for item in result) == 30
    assert all(item["bucket_index"] == index for index, item in enumerate(result))
    assert result[-1]["sample_count"] == 0
    assert result[-1]["value"] is None and result[-1]["quality"] == "MISSING"
    assert result[-1]["source_types"] == []
    with psycopg.connect(db[0]) as owner:
        before = owner.execute(
            "SELECT proowner,proacl,prosecdef,proconfig FROM pg_proc "
            "WHERE oid='admin_rpc.screen_channel_summary("
            "uuid,uuid,text,bigint,bigint,integer)'::regprocedure"
        ).fetchone()
        indexes = owner.execute(
            "SELECT indexname,indexdef FROM pg_indexes "
            "WHERE schemaname='iot' AND tablename='channel_ingest' ORDER BY indexname"
        ).fetchall()
        _migration(owner, "sql/postgresql/screens/008_channel_summary_stream_index.sql")
        _migration(owner, "sql/postgresql/screens/008_channel_summary_stream_index.sql")
        assert (
            owner.execute(
                "SELECT proowner,proacl,prosecdef,proconfig FROM pg_proc "
                "WHERE oid='admin_rpc.screen_channel_summary("
                "uuid,uuid,text,bigint,bigint,integer)'::regprocedure"
            ).fetchone()
            == before
        )
        assert (
            owner.execute(
                "SELECT indexname,indexdef FROM pg_indexes "
                "WHERE schemaname='iot' AND tablename='channel_ingest' ORDER BY indexname"
            ).fetchall()
            == indexes
        )
    assert reference_summary() == result
    with psycopg.connect(db[0]) as owner:
        _migration(owner, "sql/postgresql/screens/009_channel_summary_latest.sql")
        _migration(owner, "sql/postgresql/screens/009_channel_summary_latest.sql")
        assert (
            owner.execute(
                "SELECT proowner,proacl,prosecdef,proconfig FROM pg_proc "
                "WHERE oid='admin_rpc.screen_channel_summary("
                "uuid,uuid,text,bigint,bigint,integer)'::regprocedure"
            ).fetchone()
            == before
        )
        assert (
            owner.execute(
                "SELECT indexname,indexdef FROM pg_indexes "
                "WHERE schemaname='iot' AND tablename='channel_ingest' ORDER BY indexname"
            ).fetchall()
            == indexes
        )
    extended = reference_summary()
    latest_fields = {"latest_value", "latest_observed_at_ms", "latest_quality", "latest_source_type"}
    assert [{k: v for k, v in bucket.items() if k not in latest_fields} for bucket in extended] == result
    assert extended[0]["latest_value"] == 20
    assert extended[0]["latest_observed_at_ms"] == start_ms + 29 * 15_000
    assert extended[36]["maximum"] == 30 and extended[36]["latest_value"] == 20
    # Storage order must not promote the older late-arrival sample.
    assert extended[37]["latest_observed_at_ms"] == start_ms + 1139 * 15_000
    assert all(extended[-1][field] is None for field in latest_fields)
    with psycopg.connect(db[0]) as owner:
        for index, (offset, value, quality, source) in enumerate(
            (
                (-700_000, 0, "GOOD", "DEVICE"),
                (-400_000, 9, "GOOD", "DEVICE"),
                (-300_000, 0, "GOOD", "MANUAL"),
                (-300_000, 1.25, "SUSPECT", "DEVICE"),
                (-200_000, 999, "BAD", "DEVICE"),
                (-100_000, "not numeric", "GOOD", "DEVICE"),
            )
        ):
            observed_ms = end_ms + offset
            # Earlier observed time has later storage time; equal observed times use storage order.
            storage_ms = end_ms + (600_000 if index == 1 else 500_000 + index * 1_000)
            frozen = late | {
                "observed_at_ms": observed_ms,
                "value": value,
                "quality": quality,
                "source_type": source,
            }
            owner.execute(
                "INSERT INTO iot.channel_ingest(gateway_id,station_id,message_id,payload_hash,"
                "canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state) "
                "VALUES(%s,%s,%s,%s,'{}',%s,%s,%s,%s,'STORED')",
                (
                    gateway,
                    station,
                    f"latest-{index}",
                    "a" * 64,
                    Jsonb(frozen),
                    hashlib.sha256(f"{gateway}:temperature-1:1".encode()).hexdigest(),
                    storage_ms,
                    observed_ms,
                ),
            )
    extended = reference_summary()
    assert extended[-2]["latest_value"] == 0
    assert extended[-1]["latest_value"] == 1.25
    assert extended[-1]["latest_observed_at_ms"] == end_ms - 300_000
    assert extended[-1]["latest_quality"] == "SUSPECT"
    assert extended[-1]["latest_source_type"] == "DEVICE"
    assert extended[-1]["sample_count"] == 3 and extended[-1]["excluded_count"] == 2
    assert extended[-1]["value"] == 3.4167
    with psycopg.connect(db[0]) as owner:
        _migration(owner, "sql/postgresql/screens/010_channel_summary_week.sql")
        _migration(owner, "sql/postgresql/screens/010_channel_summary_week.sql")
        assert (
            owner.execute(
                "SELECT proowner,proacl,prosecdef,proconfig FROM pg_proc "
                "WHERE oid='admin_rpc.screen_channel_summary("
                "uuid,uuid,text,bigint,bigint,integer)'::regprocedure"
            ).fetchone()
            == before
        )
    assert reference_summary() == extended
    week_start = end_ms - 604_800_000
    with psycopg.connect(db[0]) as owner:
        frozen = late | {"observed_at_ms": week_start + 1_000, "value": 7}
        owner.execute(
            "INSERT INTO iot.channel_ingest(gateway_id,station_id,message_id,payload_hash,"
            "canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state) "
            "VALUES(%s,%s,'week-oldest',%s,'{}',%s,%s,%s,%s,'STORED')",
            (
                gateway,
                station,
                "a" * 64,
                Jsonb(frozen),
                hashlib.sha256(f"{gateway}:temperature-1:1".encode()).hexdigest(),
                week_start + 1_000,
                week_start + 1_000,
            ),
        )
    weekly = reference_summary(week_start, end_ms)
    assert len(weekly) == 48 and sum(row["sample_count"] for row in weekly) == 1207
    assert weekly[0]["value"] == weekly[0]["latest_value"] == 7
    assert weekly[0]["latest_observed_at_ms"] == week_start + 1_000
    assert weekly[-1]["latest_value"] == 1.25
    assert weekly[1]["quality"] == "MISSING" and weekly[1]["latest_value"] is None
    assert weekly[0]["time_from_ms"] == week_start and weekly[-1]["time_to_ms"] == end_ms
    with pytest.raises(MetadataRepositoryError) as too_long:
        reader.summary(station_record, channel, week_start - 1, end_ms, 48)
    assert too_long.value.status_code == 422
    with psycopg.connect(db[0]) as owner:
        policy_before = owner.execute(
            "SELECT polcmd,polpermissive,polroles FROM pg_policy "
            "WHERE polrelid='iot.channel_ingest'::regclass AND polname='scoped_channel_read'"
        ).fetchone()
        table_before = owner.execute(
            "SELECT relowner,relacl,relrowsecurity,relforcerowsecurity FROM pg_class "
            "WHERE oid='iot.channel_ingest'::regclass"
        ).fetchone()
        stations = [row[0] for row in owner.execute("SELECT station_id FROM iot.stations")]
        foreign_gateway, foreign_station = owner.execute(
            "SELECT gateway_id,station_id FROM iot.gateways WHERE station_id<>%s LIMIT 1", (station,)
        ).fetchone()
        foreign_event = owner.execute(
            "INSERT INTO iot.channel_ingest(gateway_id,station_id,message_id,payload_hash,"
            "canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state) "
            "VALUES(%s,%s,'foreign-scope',%s,'{}',%s,%s,%s,%s,'STORED') RETURNING event_id",
            (
                foreign_gateway,
                foreign_station,
                "a" * 64,
                Jsonb(frozen),
                "f" * 64,
                week_start + 1_000,
                week_start + 1_000,
            ),
        ).fetchone()[0]
        owner.execute(
            "CREATE FUNCTION admin_rpc.test_only_scope_membership(targets uuid[]) RETURNS jsonb "
            "LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$ "
            "SELECT jsonb_agg(jsonb_build_array(target,iam.capability_allows_station(target),"
            "target=ANY(ARRAY(SELECT s.station_id FROM iot.stations s "
            "WHERE iam.capability_allows_station(s.station_id))))) FROM unnest(targets) target $$"
        )
        owner.execute(
            "CREATE FUNCTION admin_rpc.test_only_scope_events() RETURNS jsonb "
            "LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iot AS $$ "
            "SELECT jsonb_agg(event_id::text ORDER BY event_id) FROM iot.channel_ingest $$"
        )
        for signature in ("test_only_scope_membership(uuid[])", "test_only_scope_events()"):
            owner.execute(f"ALTER FUNCTION admin_rpc.{signature} OWNER TO huahai_admin_data_rpc_owner")
            owner.execute(f"GRANT EXECUTE ON FUNCTION admin_rpc.{signature} TO huahai_admin_login")
    membership = config_repo.repository._protected_rpc(
        "station.read",
        "SELECT admin_rpc.test_only_scope_membership(%s::uuid[])",
        (stations,),
        organization_id=station_record.organization_id,
        station_id=station,
    )
    assert all(row[1] == row[2] for row in membership)
    assert {row[0] for row in membership if row[1]} == {station}
    raw_query = "SELECT admin_rpc.test_only_scope_events()"
    raw_before = config_repo.repository._protected_rpc(
        "station.read",
        raw_query,
        (),
        organization_id=station_record.organization_id,
        station_id=station,
        statement_timeout_ms=30_000,
    )
    assert str(foreign_event) not in raw_before
    with psycopg.connect(db[0]) as owner:
        _migration(owner, "sql/postgresql/screens/011_channel_scope_initplan.sql")
        _migration(owner, "sql/postgresql/screens/011_channel_scope_initplan.sql")
        assert (
            owner.execute(
                "SELECT polcmd,polpermissive,polroles FROM pg_policy "
                "WHERE polrelid='iot.channel_ingest'::regclass AND polname='scoped_channel_read'"
            ).fetchone()
            == policy_before
        )
        assert (
            owner.execute(
                "SELECT relowner,relacl,relrowsecurity,relforcerowsecurity FROM pg_class "
                "WHERE oid='iot.channel_ingest'::regclass"
            ).fetchone()
            == table_before
        )
    raw_after = config_repo.repository._protected_rpc(
        "station.read",
        raw_query,
        (),
        organization_id=station_record.organization_id,
        station_id=station,
        statement_timeout_ms=5_000,
    )
    assert raw_after == raw_before
    with psycopg.connect(db[0]) as owner:
        owner.execute(
            "ALTER POLICY scoped_channel_read ON iot.channel_ingest "
            "USING(iam.capability_allows_station(station_id))"
        )
        assert (
            owner.execute(
                "SELECT pg_get_expr(polqual,polrelid) FROM pg_policy "
                "WHERE polrelid='iot.channel_ingest'::regclass AND polname='scoped_channel_read'"
            ).fetchone()[0]
            == "iam.capability_allows_station(station_id)"
        )
        _migration(owner, "sql/postgresql/screens/011_channel_scope_initplan.sql")
    assert reader.summary(station_record, channel, start_ms, end_ms, 48) == extended
    assert reader.summary(station_record, channel, week_start, end_ms, 48) == weekly
    with psycopg.connect(db[0]) as owner:
        owner.execute("SET LOCAL ROLE huahai_admin_data_rpc_owner")
        assert owner.execute("SELECT count(*) FROM iot.channel_ingest").fetchone()[0] == 0
    with psycopg.connect(db[0]) as owner:
        owner.execute("SET LOCAL SESSION AUTHORIZATION huahai_admin_login")
        owner.execute(
            "SELECT iam.authorize_request(%s,'station.read',%s,%s)",
            (
                config_repo.repository._current_token_hash.get(),
                station_record.organization_id,
                station_record.station_id,
            ),
        )
        owner.execute("RESET SESSION AUTHORIZATION")
        owner.execute("SET LOCAL ROLE huahai_admin_data_rpc_owner")
        key = hashlib.sha256(f"{gateway}:temperature-1:1".encode()).hexdigest()
        owner.execute("SET LOCAL enable_seqscan=off")
        plan = owner.execute(
            "EXPLAIN (FORMAT JSON) SELECT event_id FROM iot.channel_ingest "
            "WHERE station_id=%s AND gateway_id=%s AND state='STORED' "
            "AND stream_key=%s::char(64) AND storage_ts_ms>=%s "
            "AND observed_at_ms>=%s AND observed_at_ms<%s",
            (station, gateway, key, start_ms, start_ms, end_ms),
        ).fetchone()[0]
        rendered = json.dumps(plan)
        assert "channel_ingest_stream_key_storage_ts_ms_key" in rendered
        assert "InitPlan" in rendered
        assert "stream_key =" in rendered and "storage_ts_ms >=" in rendered
    with pytest.raises(MetadataRepositoryError, match="database rejected") as error:
        reader.summary(
            station_record,
            channel | {"gateway_id": str(uuid4())},
            start_ms,
            end_ms,
            48,
        )
    assert error.value.status_code == 404
    with pytest.raises(MetadataRepositoryError, match="database rejected") as invalid:
        reader.summary(station_record, channel, start_ms, end_ms + 60_000, 97)
    assert invalid.value.status_code == 422
    with pytest.raises(MetadataRepositoryError) as invalid_time:
        reader.summary(station_record, channel, -(2**63), end_ms, 48)
    assert invalid_time.value.status_code == 422
    with psycopg.connect(db[1]) as connection, pytest.raises(psycopg.errors.RaiseException):
        connection.execute(
            "SELECT admin_rpc.screen_channel_summary(%s::uuid,%s::uuid,%s,%s,%s,%s)",
            (station, gateway, "temperature-1", start_ms, end_ms, 48),
        )
    with psycopg.connect(db[1]) as connection, pytest.raises(psycopg.errors.InsufficientPrivilege):
        connection.execute("SELECT count(*) FROM iot.channel_ingest")
    previous_session = config_repo.repository.resolve_session(
        config_repo.repository._current_token_hash.get(), datetime.now(UTC)
    ).session
    assert previous_session is not None
    with psycopg.connect(db[0]) as owner:
        owner.execute(
            "UPDATE iam.user_station_scopes SET valid_until=now()+interval '100 milliseconds' "
            "WHERE user_id=(SELECT s.user_id FROM iam.admin_session_tokens t "
            "JOIN iam.admin_sessions s ON s.session_id=t.session_id WHERE t.token_hash=%s)",
            (config_repo.repository._current_token_hash.get(),),
        )
    time.sleep(0.2)
    with pytest.raises(MetadataRepositoryError) as expired_scope:
        reader.summary(station_record, channel, week_start, end_ms, 48)
    assert expired_scope.value.status_code == 401
    assert expired_scope.value.reason_code == "AUTH_SESSION_INVALID"
    with psycopg.connect(db[0]) as owner:
        version = owner.execute(
            "SELECT version FROM iam.admin_users WHERE user_id=%s", (previous_session.user_id,)
        ).fetchone()[0]
    assert version > previous_session.user_version
    fresh_session = replace(
        previous_session,
        session_id=str(uuid4()),
        family_id=str(uuid4()),
        user_version=version,
        token_hash=uuid4().hex * 2,
        csrf_hash=uuid4().hex * 2,
    )
    config_repo.repository.create_session(fresh_session)
    assert (
        config_repo.repository.resolve_session(fresh_session.token_hash, datetime.now(UTC)).state.value
        == "ACTIVE"
    )
    with pytest.raises(MetadataRepositoryError) as expired_scope:
        reader.summary(station_record, channel, week_start, end_ms, 48)
    assert expired_scope.value.status_code == 403
    assert expired_scope.value.reason_code == "SCOPE_FORBIDDEN"
