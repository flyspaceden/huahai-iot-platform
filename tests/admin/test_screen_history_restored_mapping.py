"""Only the confirmed Yongxing binding pairs may recover equivalent old mappings."""

# ruff: noqa: F401,F811 -- pytest fixtures are imported deliberately.
import hashlib
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_mqtt_admin_postgres import db
from test_screen_channel_summary_postgres import _migration
from test_sensor_config_journal import config, journal

from huahai_iot_admin.screens_channels import ScreenChannelReader

STATION = '8a8f96a4-ca51-409a-8ac2-418db39b3785'
GATEWAY = '365aab14-1781-4dfe-9a8a-ea06abe81923'
WATER_TEMP = '5d02ca86-d60c-4d3c-8407-965c250e0ce1'


@pytest.mark.parametrize('channel_id,old_binding,difference', [
    (WATER_TEMP, 1, None),
    ('80310aeb-ff6b-48f5-ab43-89483a925f22', 1, None),
    ('6ed3c446-3301-4f8f-9cff-f526a2c85efe', 2, None),
    ('unapproved-channel', 1, None),
    (WATER_TEMP, 1, 'address'),
    (WATER_TEMP, 1, 'template'),
    (WATER_TEMP, 1, 'point'),
    (WATER_TEMP, 1, 'bus'),
    (WATER_TEMP, 1, 'gateway'),
])
def test_only_confirmed_restored_mapping_recovers_history(db, journal, channel_id, old_binding, difference):
    repository, original_station, original_gateway, node = journal
    station, gateway = STATION, GATEWAY
    if difference == 'gateway':
        station, gateway = original_station, original_gateway
    else:
        node = 'isolated-yongxing-fixture'
        with psycopg.connect(db[0]) as connection:
            connection.execute(
                "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type,"
                "source_type,data_truth) SELECT %s,organization_id,'yongxing-fixture','fixture',"
                "station_type,source_type,data_truth FROM iot.stations WHERE station_id=%s",
                (station, original_station))
            connection.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (station,))
            connection.execute(
                "INSERT INTO iam.user_station_scopes(user_id,station_id) "
                "SELECT user_id,%s FROM iam.user_station_scopes WHERE station_id=%s",
                (station, original_station))
            connection.execute(
                "INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,auth_status,serial_no) "
                "VALUES(%s,%s,'yongxing-fixture',%s,'PENDING','isolated-fixture-serial')",
                (gateway, station, node))
            connection.execute(
                "INSERT INTO iot.gateway_credentials(gateway_id,version_no,credential_hash,hash_key_version) "
                "VALUES(%s,1,%s,'isolated-test')", (gateway, 'b'*64))
    initial = config(node)
    probe = initial.devices[0]
    for revision in (1, 2, 3):
        current = revision == 3
        device = probe.model_copy(update={
            'modbus_address': 11 if revision == 2 else (8 if current and difference == 'address' else 1),
            'point_id': 'other-point' if current and difference == 'point' else 'plot-1',
            'template': probe.template.model_copy(update={
                'version': 2 if current and difference == 'template' else 1,
                'outputs': tuple(output.model_copy(update={
                    'scale': 0.2 if current and difference == 'template' else 0.1,
                }) for output in probe.template.outputs),
            }),
            'channels': tuple(channel.model_copy(update={
                'channel_id':channel_id, 'binding_revision':old_binding + revision - 1,
            }) for channel in probe.channels),
        })
        buses = tuple(bus.model_copy(update={
            'baudrate':19200 if current and difference == 'bus' else 9600,
        }) for bus in initial.buses)
        repository.save(gateway, initial.model_copy(update={'devices':(device,), 'buses':buses}),
                        revision - 1, f'mapping-{revision}')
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
            'sql/postgresql/screens/012_channel_history_same_binding.sql',
            'sql/postgresql/screens/011_channel_scope_initplan.sql',
        ):
            _migration(connection, migration)
        connection.execute("UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_id=%s", (gateway,))
        connection.execute(
            "UPDATE iot.sensor_configuration_state SET reported_revision=3,"
            "reported_hash=(SELECT payload_hash FROM iot.sensor_configuration_versions "
            "WHERE gateway_id=%s AND revision=3),sync_status='APPLIED' WHERE gateway_id=%s",
            (gateway, gateway))
        for revision, value in ((1, 10), (2, 900), (3, 20), (1, 901)):
            binding = old_binding + revision - 1
            frozen = {'asset_id':'probe-1',
                'point_id':'other-point' if revision == 3 and difference == 'point' else 'plot-1',
                'unit':'℃', 'channel_id':channel_id, 'metric_code':41301,
                'binding_revision':binding, 'config_revision':revision,
                'observed_at_ms':start + revision * 1000,
                'quality':'SUSPECT', 'source_type':'DEVICE', 'value':value}
            # A stream/frozen-binding mismatch must not borrow another permitted stream.
            stream_binding = old_binding + 2 if value == 901 else binding
            stream = hashlib.sha256(f'{gateway}:{channel_id}:{stream_binding}'.encode()).hexdigest()
            connection.execute(
                "INSERT INTO iot.channel_ingest(gateway_id,station_id,message_id,payload_hash,"
                "canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state) "
                "VALUES(%s,%s,%s,%s,'{}',%s,%s,%s,%s,'STORED')",
                (gateway, station, f'mapping-row-{value}', 'a'*64, Jsonb(frozen), stream,
                 frozen['observed_at_ms'], frozen['observed_at_ms']))
    reader = ScreenChannelReader(repository.repository)
    station_record = repository.repository.get_station(station)
    channel = next(c for c in reader.catalog(station_record) if c['channel_id'] == channel_id)
    assert sum(x['sample_count'] for x in reader.summary(station_record, channel, start, end, 48)) == 1
    with psycopg.connect(db[0]) as connection:
        query = (
            "SELECT proowner,proacl,prosecdef,proconfig FROM pg_proc "
            "WHERE oid='admin_rpc.screen_channel_summary(uuid,uuid,text,bigint,bigint,integer)'::regprocedure"
        )
        before = connection.execute(query).fetchone()
        _migration(connection, 'sql/postgresql/screens/013_channel_history_equivalent_binding.sql')
        _migration(connection, 'sql/postgresql/screens/013_channel_history_equivalent_binding.sql')
        assert connection.execute(query).fetchone() == before
    summary = reader.summary(station_record, channel, start, end, 48)
    restored = difference is None and channel_id != 'unapproved-channel'
    assert len(summary) == 48
    assert sum(x['sample_count'] for x in summary) == (2 if restored else 1)
    assert summary[0]['value'] == (15 if restored else 20)
    assert summary[0]['maximum'] == 20
    assert summary[0]['latest_value'] == 20
    assert summary[0]['latest_observed_at_ms'] == start + 3000
