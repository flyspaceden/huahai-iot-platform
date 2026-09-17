"""Exact admin history window preserves old binding metadata without rewriting."""

# ruff: noqa: F401,F811 -- disposable fixtures
import time

import pytest
from test_channel_telemetry import channel_setup, packet
from test_mqtt_admin_postgres import db
from test_sensor_config_journal import journal

from huahai_iot.mqtt_v2_storage import process_channel_once
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.sensor_workspace_api import SensorWorkspaceRepository


def test_history_end_boundary_can_read_older_values_not_only_the_latest(channel_setup):
    config, store, worker, gateway, node, _ = channel_setup
    now = int(time.time() * 1000)
    writer = type("WriterStub", (), {"write_channel": lambda self, job: None})()
    for i, timestamp in enumerate((now - 7200000, now - 3600000, now)):
        store.accept_raw(*packet(node, message="window-" + str(i), observed=timestamp))
        assert process_channel_once(worker, writer)
    reader = SensorWorkspaceRepository(config.repository)
    rows = reader.observations(gateway, "temperature-1", now - 7200000, 1000, now - 1)
    assert len(rows) == 2
    assert all(row["observed_at_ms"] < now for row in rows)
    assert all(row["config_revision"] == 1 and row["binding_revision"] == 1 for row in rows)
    with pytest.raises(MetadataRepositoryError):
        reader.observations(gateway, "temperature-1", now, 1000, now - 1)
