from __future__ import annotations

import asyncio
import json
import time

import pytest

from huahai_iot.config import Settings
from huahai_iot.protocol import SourceType
from huahai_iot.repository import InMemoryPlatformRepository
from huahai_iot.service import PlatformService
from huahai_iot.tcp_server import TCPIngestServer


def _settings(*, idle_timeout: int = 30, rate_limit: int = 600) -> Settings:
    return Settings(
        environment="demo",
        api_host="127.0.0.1",
        api_port=8080,
        tcp_host="127.0.0.1",
        tcp_port=1,
        max_jsonl_bytes=4096,
        storage_backend="memory",
        postgres_dsn=None,
        tdengine_url=None,
        tdengine_database="huahai_telemetry",
        allow_test_source=True,
        tcp_idle_timeout_seconds=idle_timeout,
        tcp_max_messages_per_minute=rate_limit,
    )


@pytest.mark.asyncio
async def test_tcp_server_accepts_valid_jsonl_and_rejects_unknown_code() -> None:
    repository = InMemoryPlatformRepository()
    service = PlatformService(_settings(), repository)
    server = TCPIngestServer(
        service,
        host="127.0.0.1",
        port=0,
        source_type=SourceType.TEST_GENERATOR,
    )
    await server.start()
    port = server.sockets[0].getsockname()[1]
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        now = int(time.time())
        valid = {
            "code": 41206,
            "type": "json",
            "data": {
                "node_id": "aquaculture_station_01",
                "timestamp": now,
                "value": 6.8,
            },
        }
        invalid = {
            "code": 41999,
            "data": {
                "node_id": "aquaculture_station_01",
                "timestamp": now,
                "value": 1,
            },
        }
        writer.write((json.dumps(valid) + "\n").encode())
        await writer.drain()
        accepted = json.loads((await reader.readline()).decode())
        assert accepted["status"] == "ACCEPTED"

        writer.write((json.dumps(invalid) + "\n").encode())
        await writer.drain()
        rejected = json.loads((await reader.readline()).decode())
        assert rejected["status"] == "REJECTED"
        assert rejected["reason_code"] == "unknown_production_code"
        writer.close()
        await writer.wait_closed()
    finally:
        await server.close()
    assert repository.telemetry_count() == 1


def test_anonymous_tcp_cannot_be_configured_as_device_source() -> None:
    service = PlatformService(_settings(), InMemoryPlatformRepository())
    with pytest.raises(ValueError, match="only label data TEST_GENERATOR"):
        TCPIngestServer(
            service,
            host="127.0.0.1",
            port=0,
            source_type=SourceType.DEVICE,
        )


@pytest.mark.asyncio
async def test_tcp_server_closes_idle_connection() -> None:
    service = PlatformService(_settings(idle_timeout=1), InMemoryPlatformRepository())
    server = TCPIngestServer(
        service,
        host="127.0.0.1",
        port=0,
        source_type=SourceType.TEST_GENERATOR,
    )
    await server.start()
    port = server.sockets[0].getsockname()[1]
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        response = json.loads((await reader.readline()).decode())
        assert response["reason_code"] == "idle_timeout"
        writer.close()
        await writer.wait_closed()
    finally:
        await server.close()


@pytest.mark.asyncio
async def test_tcp_server_enforces_per_connection_rate_limit() -> None:
    service = PlatformService(
        _settings(rate_limit=1), InMemoryPlatformRepository()
    )
    server = TCPIngestServer(
        service,
        host="127.0.0.1",
        port=0,
        source_type=SourceType.TEST_GENERATOR,
    )
    await server.start()
    port = server.sockets[0].getsockname()[1]
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        now = int(time.time())
        payload = {
            "code": 41206,
            "data": {
                "node_id": "aquaculture_station_01",
                "timestamp": now,
                "value": 6.8,
            },
        }
        writer.write((json.dumps(payload) + "\n").encode() * 2)
        await writer.drain()
        assert json.loads((await reader.readline()).decode())["status"] == "ACCEPTED"
        limited = json.loads((await reader.readline()).decode())
        assert limited["reason_code"] == "connection_rate_limit"
        writer.close()
        await writer.wait_closed()
    finally:
        await server.close()
