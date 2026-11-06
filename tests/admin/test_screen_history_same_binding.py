"""Configuration revisions must not erase history of an unchanged physical channel."""

# ruff: noqa: F401,F811 -- pytest fixtures are imported deliberately.
import hashlib
from datetime import UTC, datetime, timedelta
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_mqtt_admin_postgres import db
from test_screen_channel_summary_postgres import _migration
from test_sensor_config_journal import config, journal

from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.screens_channels import ScreenChannelReader


def test_cold_install_preserves_live_history_before_collection_wrapper():
    root = Path(__file__).resolve().parents[2]
    spec = spec_from_file_location("history_cold_runner", root / "scripts/farm/run_local.py")
    runner = module_from_spec(spec)
    spec.loader.exec_module(runner)
    base = root / "sql/postgresql"
    names = [path.relative_to(base).as_posix() for path in runner.local_migration_plan(base)]
    required = [
        "migrations/026_water_sensor_channels.sql",
        "screens/010_channel_summary_week.sql",
        "screens/011_channel_scope_initplan.sql",
        "screens/012_channel_history_same_binding.sql",
        "screens/013_channel_history_equivalent_binding.sql",
        "farm/066_collection_relocation_controls.sql",
    ]
    assert all(names.count(name) == 1 for name in required)
    assert [names.index(name) for name in required] == sorted(names.index(name) for name in required)


@pytest.mark.parametrize('history_migration', [
    'sql/postgresql/screens/012_channel_history_same_binding.sql',
    'sql/postgresql/screens/013_channel_history_equivalent_binding.sql',
])
def test_same_binding_survives_revision_change_without_mixing_other_evidence(db, journal, history_migration):
    repository, station, gateway, node = journal
    repository.save(gateway, config(node, 10), 0, 'initial-history')
    repository.save(gateway, config(node, 20), 1, 'sampling-interval-only')
    start = int((datetime.now(UTC) - timedelta(hours=2)).timestamp() * 1000)
    end = start + 7_200_000
    with psycopg.connect(db[0]) as connection:
        for migration in (
            'sql/postgresql/sensor_config/004_channel_telemetry.sql',
            'sql/postgresql/sensor_config/005_measurement_points.sql',
            'sql/postgresql/sensor_config/002_template_catalog.sql',
            'sql/postgresql/screens/000_iam_isolation.sql',
            'sql/postgresql/screens/001_screens.sql',
            'sql/postgresql/migrations/026_water_sensor_channels.sql',
            'sql/postgresql/screens/010_channel_summary_week.sql',
            'sql/postgresql/screens/011_channel_scope_initplan.sql',
        ):
            _migration(connection, migration)
        connection.execute("UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_id=%s", (gateway,))
        connection.execute(
            "UPDATE iot.sensor_configuration_state SET reported_revision=2,"
            "reported_hash=(SELECT payload_hash FROM iot.sensor_configuration_versions "
            "WHERE gateway_id=%s AND revision=2),sync_status='APPLIED' WHERE gateway_id=%s",
            (gateway, gateway),
        )
        identity = {
            'channel_id': 'temperature-1', 'asset_id': 'probe-1', 'point_id': 'plot-1',
            'metric_code': 41301, 'unit': '℃', 'binding_revision': 1,
            'config_revision': 1, 'quality': 'GOOD', 'source_type': 'DEVICE', 'value': 10,
        }
        cases = [
            {},
            {'config_revision': 2, 'quality': 'SUSPECT', 'value': 20},
            {'config_revision': 3, 'value': 900},
            {'config_revision': 0, 'value': 901},
            {'config_revision': '1', 'value': 902},
            {'point_id': 'another-point', 'value': 903},
            {'asset_id': 'another-probe', 'value': 904},
            {'unit': 'wrong-unit', 'value': 905},
            {'binding_revision': 2, 'value': 906},
            {'metric_code': 41102, 'value': 907},
            {'channel_id': 'another-channel', 'value': 908},
            {'quality': 'BAD', 'value': 909},
        ]
        for index, changes in enumerate(cases):
            frozen = identity | changes | {'observed_at_ms': start + 1000 + index}
            stream = hashlib.sha256(
                f"{gateway}:{frozen['channel_id']}:{frozen['binding_revision']}".encode()
            ).hexdigest()
            connection.execute(
                "INSERT INTO iot.channel_ingest(gateway_id,station_id,message_id,payload_hash,"
                "canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state) "
                "VALUES(%s,%s,%s,%s,'{}',%s,%s,%s,%s,'STORED')",
                (gateway, station, f'history-{index}', 'a'*64, Jsonb(frozen), stream,
                 frozen['observed_at_ms'], frozen['observed_at_ms']),
            )
    reader = ScreenChannelReader(repository.repository)
    station_record = repository.repository.get_station(station)
    channel = next(c for c in reader.catalog(station_record) if c['channel_id'] == 'temperature-1')
    assert channel['config_revision'] == 2 and channel['binding_revision'] == 1
    assert sum(x['sample_count'] for x in reader.summary(station_record, channel, start, end, 48)) == 1
    with psycopg.connect(db[0]) as connection:
        contract_query = (
            "SELECT proowner,proacl,prosecdef,proconfig FROM pg_proc "
            "WHERE oid='admin_rpc.screen_channel_summary(uuid,uuid,text,bigint,bigint,integer)'::regprocedure"
        )
        before = connection.execute(contract_query).fetchone()
        _migration(connection, history_migration)
        _migration(connection, history_migration)
        assert connection.execute(contract_query).fetchone() == before
    result = reader.summary(station_record, channel, start, end, 48)
    assert len(result) == 48
    assert sum(x['sample_count'] for x in result) == 2
    assert sum(x['excluded_count'] for x in result) == 1
    assert result[0]['value'] == 15
    assert result[0]['latest_value'] == 20
    assert result[0]['latest_observed_at_ms'] == start + 1001
    assert result[0]['quality'] == 'SUSPECT'
    assert max(x['maximum'] or 0 for x in result) == 20
    foreign = channel | {'gateway_id': str(uuid4())}
    with pytest.raises(MetadataRepositoryError) as denied:
        reader.summary(station_record, foreign, start, end, 48)
    assert denied.value.status_code == 404
