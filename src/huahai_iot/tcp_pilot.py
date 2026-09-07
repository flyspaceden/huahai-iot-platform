"""Authenticated TLS pilot ingress; v2.1 telemetry remains unchanged.

This is deliberately TEST_GENERATOR-only until field authentication, binding
snapshot persistence and hardware acceptance have passed a separate release.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import json
import logging
import signal
import ssl
import time
from collections import deque
from contextlib import suppress
from dataclasses import asdict
from pathlib import Path

from .config import Settings
from .metadata import MetadataResolutionError, PostgresMetadataResolver
from .protocol import ProtocolValidationError, SourceType, parse_jsonl_line
from .runtime import build_database_runtime, postgres_connection_factory
from .service import ApplicationError, PlatformService

LOG = logging.getLogger(__name__)


class PilotMetadataResolver(PostgresMetadataResolver):
    """Only separately registered pilot nodes in test-only stations may ingest."""

    _TD_QUERY = PostgresMetadataResolver._TD_QUERY.replace(
        "AND st.status = 'ACTIVE'",
        "AND st.status = 'ACTIVE' AND st.data_truth = 'TEST_ONLY' "
        "AND st.source_type = 'TEST_GENERATOR'",
    )
    _EVENT_QUERY = PostgresMetadataResolver._EVENT_QUERY.replace(
        "AND st.status = 'ACTIVE'",
        "AND st.status = 'ACTIVE' AND st.data_truth = 'TEST_ONLY' "
        "AND st.source_type = 'TEST_GENERATOR'",
    )


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


class PilotRegistry:
    """Small operator-managed allowlist. Reload on every packet for revocation."""

    def __init__(self, path: Path):
        self.path = path

    def authorize(self, node: str, digest: str) -> dict:
        if not node.startswith("pilot-"):
            raise ValueError("dedicated pilot node is required")
        if self.path.stat().st_mode & 0o077 or self.path.stat().st_size > 65536:
            raise ValueError("invalid registry permissions or size")
        entries = json.loads(self.path.read_text(), object_pairs_hook=unique_object)
        entry = entries.get(node)
        if not isinstance(entry, dict) or entry.get("enabled") is not True:
            raise ValueError("unauthorized")
        expected = entry.get("token_sha256", "")
        expiry = entry.get("expires_at")
        if (
            not isinstance(expected, str)
            or len(expected) != 64
            or not hmac.compare_digest(expected, digest)
            or type(expiry) not in (int, float)
            or not time.time() < expiry < time.time() + 32 * 86400
        ):
            raise ValueError("unauthorized")
        if not all(
            isinstance(entry.get(key), str) and entry[key]
            for key in (
                "station_code",
                "gateway_code",
            )
        ):
            raise ValueError("invalid binding")
        sensors = entry.get("sensors")
        if (
            not isinstance(sensors, dict)
            or not sensors
            or not all(
                isinstance(key, str) and key.isdigit() and isinstance(value, str) and value
                for key, value in sensors.items()
            )
        ):
            raise ValueError("invalid sensors")
        return entry


class PilotTCPServer:
    def __init__(self, service, resolver, registry, *, host, port, tls):
        if tls is None or tls.minimum_version < ssl.TLSVersion.TLSv1_2:
            raise ValueError("TLS 1.2 or newer is required")
        if not service.settings.allow_test_source or service.settings.environment == "production":
            raise ValueError("pilot requires a test-enabled non-production environment")
        self.service, self.resolver, self.registry = service, resolver, registry
        self.host, self.port, self.tls = host, port, tls
        self.server = None
        self.writers = set()
        self.tasks = set()
        self.nodes = set()

    async def start(self):
        self.server = await asyncio.start_server(
            self.handle,
            self.host,
            self.port,
            ssl=self.tls,
            ssl_handshake_timeout=10,
            ssl_shutdown_timeout=3,
            limit=self.service.settings.max_jsonl_bytes,
        )
        return self.server

    async def close(self):
        if self.server:
            self.server.close()
            await self.server.wait_closed()
        for writer in tuple(self.writers):
            writer.close()
        if self.tasks:
            await asyncio.gather(*tuple(self.tasks), return_exceptions=True)

    async def send(self, writer, payload):
        writer.write((json.dumps(payload, ensure_ascii=False) + "\n").encode())
        await asyncio.wait_for(writer.drain(), 5)

    async def line(self, reader, timeout):
        raw = await asyncio.wait_for(reader.readline(), timeout)
        if not raw:
            raise EOFError
        if not raw.endswith(b"\n") or len(raw) > self.service.settings.max_jsonl_bytes:
            raise ValueError("invalid frame")
        return raw

    async def handle(self, reader, writer):
        task = asyncio.current_task()
        self.tasks.add(task)
        owned_node = None
        try:
            if len(self.writers) >= min(32, self.service.settings.tcp_max_connections):
                await self.send(writer, {"status": "REJECTED", "reason_code": "capacity"})
                return
            self.writers.add(writer)
            raw = await self.line(reader, 10)
            auth = json.loads(raw, object_pairs_hook=unique_object)
            if not isinstance(auth, dict) or set(auth) != {"op", "node_id", "token"}:
                raise ValueError("invalid authentication")
            node, token = auth["node_id"], auth["token"]
            if (
                auth["op"] != "auth"
                or not isinstance(node, str)
                or not 1 <= len(node) <= 128
                or not isinstance(token, str)
                or not 32 <= len(token) <= 256
            ):
                raise ValueError("invalid authentication")
            digest = hashlib.sha256(token.encode()).hexdigest()
            del token, auth, raw
            entry = await asyncio.to_thread(self.registry.authorize, node, digest)
            if node in self.nodes:
                await self.send(writer, {"status": "REJECTED", "reason_code": "node_busy"})
                return
            self.nodes.add(node)
            owned_node = node
            binding = (entry["station_code"], entry["gateway_code"], entry["sensors"])
            await self.send(writer, {"status": "AUTHENTICATED", "source_type": "TEST_GENERATOR"})
            rate = deque()
            while True:
                raw = await self.line(reader, 120)
                now = time.monotonic()
                while rate and now - rate[0] >= 60:
                    rate.popleft()
                if len(rate) >= min(120, self.service.settings.tcp_max_messages_per_minute):
                    await self.send(writer, {"status": "REJECTED", "reason_code": "rate_limit"})
                    return
                rate.append(now)
                entry = await asyncio.to_thread(self.registry.authorize, node, digest)
                if binding != (entry["station_code"], entry["gateway_code"], entry["sensors"]):
                    raise ValueError("binding changed")
                message = parse_jsonl_line(
                    raw,
                    source_type=SourceType.TEST_GENERATOR,
                    max_line_bytes=self.service.settings.max_jsonl_bytes,
                )
                if message.node_id != node or str(message.code) not in entry["sensors"]:
                    raise ValueError("node or metric mismatch")
                tags = await asyncio.to_thread(self.resolver, message)
                if (tags.station_code, tags.gateway_code, tags.sensor_code) != (
                    entry["station_code"],
                    entry["gateway_code"],
                    entry["sensors"][str(message.code)],
                ):
                    raise ValueError("metadata mismatch")
                receipt = await self.service.ingest_message(message)
                await self.send(writer, {**asdict(receipt), "source_type": "TEST_GENERATOR"})
        except EOFError:
            pass
        except (TimeoutError, ValueError, ProtocolValidationError, MetadataResolutionError, ApplicationError):
            with suppress(ConnectionError, TimeoutError):
                await self.send(writer, {"status": "REJECTED", "reason_code": "invalid_or_unauthorized"})
        except (ConnectionError, ssl.SSLError):
            pass
        except Exception:
            # Never log raw packets, credentials, SQL errors or secret file contents.
            LOG.error("pilot backend unavailable")
            with suppress(ConnectionError, TimeoutError):
                await self.send(writer, {"status": "RETRY", "reason_code": "backend_unavailable"})
        finally:
            if owned_node:
                self.nodes.discard(owned_node)
            self.writers.discard(writer)
            writer.close()
            with suppress(Exception):
                await asyncio.wait_for(writer.wait_closed(), 3)
            self.tasks.discard(task)


async def serve(args):
    settings = Settings.from_env()
    runtime = build_database_runtime(settings)  # Never silently use memory in deployed entrypoint.
    connect = postgres_connection_factory(settings.postgres_dsn, settings.postgres_password_file)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(args.cert, args.key)
    server = PilotTCPServer(
        PlatformService(settings, runtime.repository, rejection_sink=runtime.rejection_sink),
        PilotMetadataResolver(connect),
        PilotRegistry(Path(args.registry)),
        host=args.host,
        port=args.port,
        tls=tls,
    )
    if not await asyncio.to_thread(runtime.inbox.is_ready):
        raise RuntimeError("PostgreSQL inbox is not ready")
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    await server.start()
    LOG.warning("pilot TLS ingress ready; queued data requires existing worker; test source only")
    try:
        await stop.wait()
    finally:
        await server.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=10011)
    parser.add_argument("--cert", required=True)
    parser.add_argument("--key", required=True)
    parser.add_argument("--registry", required=True)
    asyncio.run(serve(parser.parse_args()))


if __name__ == "__main__":
    main()
