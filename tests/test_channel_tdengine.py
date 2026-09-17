"""Explicit loopback TDengine integration; never targets a configured production DB."""

import base64
import json
import os
import urllib.parse
import urllib.request
from pathlib import Path
from uuid import uuid4

import pytest

from huahai_iot.mqtt_v2_storage import ChannelTDWriter


def test_real_tdengine_distinct_storage_keys_preserve_equal_observation_times(request):
    endpoint = os.getenv("HUAI_CHANNEL_TD_TEST_URL")
    if not endpoint:
        pytest.skip("requires explicit loopback HUAI_CHANNEL_TD_TEST_URL")
    assert urllib.parse.urlsplit(endpoint).hostname in {"127.0.0.1", "localhost"}
    # Isolated vendor-default test instance only. Never read deployment secrets.
    auth = ("root", os.getenv("HUAI_CHANNEL_TD_TEST_PASSWORD", "taosdata"))
    database = "channels_test_" + uuid4().hex

    def sql(statement):
        req = urllib.request.Request(
            endpoint + "/rest/sql",
            data=statement.encode(),
            headers={"Authorization": "Basic " + base64.b64encode((":".join(auth)).encode()).decode()},
        )
        with urllib.request.urlopen(req, timeout=10) as response:
            result = json.load(response)
        assert result["code"] == 0, result.get("desc")
        return result

    sql(f"CREATE DATABASE {database} PRECISION 'ms' BUFFER 16")
    request.addfinalizer(lambda: sql(f"DROP DATABASE {database}"))
    ddl = (Path(__file__).resolve().parents[1] / "sql/tdengine/002_channel_telemetry.sql").read_text()
    ddl = "\n".join(line for line in ddl.splitlines() if not line.startswith("--"))
    sql(ddl.replace("telemetry_channels", database + ".telemetry_channels"))
    writer = ChannelTDWriter(endpoint, auth=auth, database=database)
    sample = dict(
        channel_id="temperature-1",
        binding_revision=1,
        station_id=str(uuid4()),
        gateway_id=str(uuid4()),
        asset_id="probe-1",
        point_id="plot-1",
        observed_at_ms=1789600000000,
        value=28.2,
        message_id="sample-1",
        node_id="node-1",
        metric_code=41301,
        source_type="TEST_GENERATOR",
        quality="SUSPECT",
        config_epoch=1,
        config_revision=1,
        raw_frame_hex="010304011a0000da08",
        unit="℃",
    )
    first = dict(frozen=sample, stream_key="a" * 64, storage_ts_ms=1789600000000)
    writer.write_channel(first)
    writer.write_channel(first)  # exact retry same assigned timestamp
    writer.write_channel(
        {**first, "storage_ts_ms": 1789600000001, "frozen": {**sample, "message_id": "sample-2"}}
    )
    writer.write_channel(
        {
            **first,
            "stream_key": "b" * 64,
            "frozen": {**sample, "channel_id": "temperature-2", "asset_id": "probe-2"},
        }
    )
    result = sql(f"SELECT observed_at_ms,`value`,channel_id FROM {database}.telemetry_channels")
    assert result["rows"] == 3
    assert {row[0] for row in result["data"]} == {1789600000000}
    assert {row[2] for row in result["data"]} == {"temperature-1", "temperature-2"}
