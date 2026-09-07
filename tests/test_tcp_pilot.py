import asyncio
import hashlib
import json
import ssl
import subprocess
import time
from types import SimpleNamespace

import pytest

from huahai_iot.config import Settings
from huahai_iot.repository import InMemoryPlatformRepository
from huahai_iot.service import PlatformService
from huahai_iot.tcp_pilot import PilotRegistry, PilotTCPServer

TOKEN = "a" * 48


@pytest.fixture
def setup(tmp_path):
    key, cert = tmp_path / "key.pem", tmp_path / "cert.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=DNS:localhost",
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        check=True,
        capture_output=True,
    )
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(cert, key)
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "pilot-node": {
                    "enabled": True,
                    "token_sha256": hashlib.sha256(TOKEN.encode()).hexdigest(),
                    "expires_at": int(time.time()) + 3600,
                    "station_code": "pilot-station",
                    "gateway_code": "pilot-gw",
                    "sensors": {"41206": "pilot-do"},
                }
            }
        )
    )
    registry.chmod(0o600)
    settings = Settings(
        environment="test",
        api_host="127.0.0.1",
        api_port=8080,
        tcp_host="127.0.0.1",
        tcp_port=10010,
        max_jsonl_bytes=4096,
        storage_backend="memory",
        postgres_dsn=None,
        tdengine_url=None,
        tdengine_database="huahai_telemetry",
        allow_test_source=True,
    )
    repository = InMemoryPlatformRepository()
    service = PlatformService(settings, repository)

    def resolver(message):
        return SimpleNamespace(
            station_code="pilot-station",
            gateway_code="pilot-gw",
            sensor_code="pilot-do",
        )

    server = PilotTCPServer(service, resolver, PilotRegistry(registry), host="127.0.0.1", port=0, tls=tls)
    client_tls = ssl.create_default_context(cafile=str(cert))
    return server, repository, client_tls, registry


async def connect(setup):
    server, _, tls, _ = setup
    listener = await server.start()
    port = listener.sockets[0].getsockname()[1]
    return await asyncio.open_connection("127.0.0.1", port, ssl=tls, server_hostname="localhost")


async def exchange(reader, writer, payload):
    writer.write((json.dumps(payload) + "\n").encode())
    await writer.drain()
    return json.loads(await asyncio.wait_for(reader.readline(), 3))


def auth(token=TOKEN):
    return {"op": "auth", "node_id": "pilot-node", "token": token}


def packet(node="pilot-node", code=41206):
    return {
        "code": code,
        "type": "json",
        "data": {
            "node_id": node,
            "timestamp": int(time.time()),
            "value": 6.8,
        },
    }


@pytest.mark.asyncio
async def test_valid_tls_duplicate_and_original_protocol(setup):
    reader, writer = await connect(setup)
    try:
        assert (await exchange(reader, writer, auth()))["status"] == "AUTHENTICATED"
        data = packet()
        result = await exchange(reader, writer, data)
        assert result["status"] == "ACCEPTED"  # Memory only; deployed database uses QUEUED.
        assert result["source_type"] == "TEST_GENERATOR"
        assert (await exchange(reader, writer, data))["duplicate"] is True
        assert setup[1].telemetry_count() == 1
    finally:
        writer.close()
        await writer.wait_closed()
        await setup[0].close()


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [auth("b" * 48), packet(), {"op": "auth"}])
async def test_bad_auth_never_ingests(setup, payload):
    reader, writer = await connect(setup)
    assert (await exchange(reader, writer, payload))["status"] == "REJECTED"
    assert setup[1].telemetry_count() == 0
    writer.close()
    await setup[0].close()


@pytest.mark.asyncio
@pytest.mark.parametrize("data", [packet("other"), packet(code=41101)])
async def test_scope_rejects_other_node_or_metric(setup, data):
    reader, writer = await connect(setup)
    await exchange(reader, writer, auth())
    assert (await exchange(reader, writer, data))["status"] == "REJECTED"
    assert setup[1].telemetry_count() == 0
    writer.close()
    await setup[0].close()


@pytest.mark.asyncio
async def test_registry_revocation_applies_to_open_connection(setup):
    reader, writer = await connect(setup)
    await exchange(reader, writer, auth())
    setup[3].write_text("{}")
    assert (await exchange(reader, writer, packet()))["status"] == "REJECTED"
    assert setup[1].telemetry_count() == 0
    writer.close()
    await setup[0].close()


@pytest.mark.asyncio
async def test_database_binding_mismatch_rejected(setup):
    setup[0].resolver = lambda _: SimpleNamespace(
        station_code="another-station",
        gateway_code="pilot-gw",
        sensor_code="pilot-do",
    )
    reader, writer = await connect(setup)
    await exchange(reader, writer, auth())
    assert (await exchange(reader, writer, packet()))["status"] == "REJECTED"
    assert setup[1].telemetry_count() == 0
    writer.close()
    await setup[0].close()


def test_plaintext_disabled(setup):
    with pytest.raises(ValueError, match="TLS"):
        PilotTCPServer(setup[0].service, None, None, host="0.0.0.0", port=10011, tls=None)


@pytest.mark.asyncio
async def test_partial_and_combined_packets(setup):
    reader, writer = await connect(setup)
    raw = (json.dumps(auth()) + "\n").encode()
    writer.write(raw[:9])
    await writer.drain()
    writer.write(raw[9:])
    assert json.loads(await reader.readline())["status"] == "AUTHENTICATED"
    raw = (json.dumps(packet()) + "\n").encode()
    writer.write(raw + raw)
    await writer.drain()
    assert json.loads(await reader.readline())["status"] == "ACCEPTED"
    assert json.loads(await reader.readline())["duplicate"] is True
    writer.close()
    await setup[0].close()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["expired", "disabled", "permissions"])
async def test_invalid_registry_fails_closed(setup, change):
    data = json.loads(setup[3].read_text())
    if change == "expired":
        data["pilot-node"]["expires_at"] = 0
    elif change == "disabled":
        data["pilot-node"]["enabled"] = False
    setup[3].write_text(json.dumps(data))
    if change == "permissions":
        setup[3].chmod(0o644)
    reader, writer = await connect(setup)
    assert (await exchange(reader, writer, auth()))["status"] == "REJECTED"
    assert setup[1].telemetry_count() == 0
    writer.close()
    await setup[0].close()


@pytest.mark.asyncio
async def test_oversized_line_rejected(setup):
    reader, writer = await connect(setup)
    writer.write(b"x" * 4200 + b"\n")
    await writer.drain()
    assert json.loads(await reader.readline())["status"] == "REJECTED"
    assert setup[1].telemetry_count() == 0
    writer.close()
    await setup[0].close()


@pytest.mark.asyncio
async def test_duplicate_auth_keys_rejected(setup):
    reader, writer = await connect(setup)
    writer.write(b'{"op":"auth","op":"auth","node_id":"pilot-node","token":"xxx"}\n')
    await writer.drain()
    assert json.loads(await reader.readline())["status"] == "REJECTED"
    writer.close()
    await setup[0].close()


@pytest.mark.asyncio
async def test_rate_limit(setup):
    from dataclasses import replace

    setup[0].service.settings = replace(setup[0].service.settings, tcp_max_messages_per_minute=1)
    reader, writer = await connect(setup)
    await exchange(reader, writer, auth())
    await exchange(reader, writer, packet())
    assert (await exchange(reader, writer, packet()))["reason_code"] == "rate_limit"
    writer.close()
    await setup[0].close()


def test_pilot_resolver_requires_test_station():
    from huahai_iot.tcp_pilot import PilotMetadataResolver

    for query in (PilotMetadataResolver._TD_QUERY, PilotMetadataResolver._EVENT_QUERY):
        assert "st.data_truth = 'TEST_ONLY'" in query
        assert "st.source_type = 'TEST_GENERATOR'" in query
