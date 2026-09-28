"""Disposable PostgreSQL proof for complete bounded V2 trends and station scope."""

# ruff: noqa: F401,F811 -- imported pytest fixtures are injected by name
from __future__ import annotations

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
            "sql/postgresql/screens/000_iam_isolation.sql",
            "sql/postgresql/screens/001_screens.sql",
        ):
            _migration(connection, relative)
        connection.commit()
        with pytest.raises(RuntimeError, match="POSTGRES_SCREEN_RPC_CONTRACT_UNAVAILABLE"):
            PostgresScreenStore(config_repo.repository).validate_contract()
        _migration(connection, "sql/postgresql/screens/002_channel_trend_summary.sql")
        payload_hash = connection.execute(
            "SELECT payload_hash FROM iot.sensor_configuration_versions "
            "WHERE gateway_id=%s AND revision=1", (gateway,)
        ).fetchone()[0]
        connection.execute("UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_id=%s", (gateway,))
        connection.execute(
            "UPDATE iot.sensor_configuration_state SET reported_revision=1,reported_hash=%s,"
            "sync_status='APPLIED' WHERE gateway_id=%s", (payload_hash, gateway)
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
            rows.append((
                gateway, station, f"summary-{index}", "a" * 64, Jsonb(frozen),
                "b" * 64, observed_ms, observed_ms,
            ))
        for extra_index, (suffix, revision, quality, value) in enumerate((
            ("suspect", 1, "SUSPECT", 30),
            ("bad", 1, "BAD", 100),
            ("old-binding", 0, "GOOD", 999),
            ("end-boundary", 1, "GOOD", 888),
        )):
            observed_ms = (
                end_ms if suffix == "end-boundary"
                else start_ms + (1100 + extra_index) * 15_000 + 1_000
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
            rows.append((
                gateway, station, f"summary-{suffix}", "a" * 64, Jsonb(frozen),
                "b" * 64, observed_ms, observed_ms,
            ))
        connection.cursor().executemany(
            "INSERT INTO iot.channel_ingest(gateway_id,station_id,message_id,payload_hash,"
            "canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state) "
            "VALUES(%s,%s,%s,%s,'{}',%s,%s,%s,%s,'STORED')",
            rows,
        )
    reader = ScreenChannelReader(config_repo.repository)
    PostgresScreenStore(config_repo.repository).validate_contract()
    station_record = config_repo.repository.get_station(station)
    with pytest.raises(MetadataRepositoryError) as deadline:
        config_repo.repository._protected_rpc(
            "station.read", "SELECT pg_sleep(0.3)",
            organization_id=station_record.organization_id,
            station_id=station_record.station_id,
            statement_timeout_ms=100,
        )
    assert isinstance(deadline.value.__cause__, QueryCanceled)
    channel = next(c for c in reader.catalog(station_record) if c["channel_id"] == "temperature-1")
    result = reader.summary(station_record, channel, start_ms, end_ms, 48)
    assert len(result) == 48
    assert sum(item["sample_count"] for item in result) == 1201
    assert sum(item["excluded_count"] for item in result) == 1
    assert any(item["quality"] == "SUSPECT" for item in result)
    assert any(item["source_types"] == ["DEVICE"] for item in result)
    assert max(item["maximum"] or 0 for item in result) == 30
    assert all(item["bucket_index"] == index for index, item in enumerate(result))
    assert result[-1]["sample_count"] == 0
    assert result[-1]["value"] is None and result[-1]["quality"] == "MISSING"
    assert result[-1]["source_types"] == []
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
