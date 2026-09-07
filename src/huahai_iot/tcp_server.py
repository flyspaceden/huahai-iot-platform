"""Async v2.1 JSONL TCP ingestion server."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import time
from collections import deque
from contextlib import suppress
from dataclasses import asdict
from typing import Any

from .protocol import ProtocolValidationError, SourceType
from .service import ApplicationError, PlatformService


class TCPIngestServer:
    def __init__(
        self,
        service: PlatformService,
        *,
        host: str,
        port: int,
        source_type: SourceType,
    ) -> None:
        if source_type is not SourceType.TEST_GENERATOR:
            raise ValueError(
                "unauthenticated TCP server may only label data TEST_GENERATOR"
            )
        try:
            bind_address = ipaddress.ip_address(host)
        except ValueError as exc:
            raise ValueError("test TCP server host must be a loopback IP") from exc
        if not bind_address.is_loopback:
            raise ValueError("test TCP server host must be loopback-only")
        self.service = service
        self.host = host
        self.port = port
        self.source_type = source_type
        self._server: asyncio.Server | None = None
        self._capacity = asyncio.BoundedSemaphore(
            self.service.settings.tcp_max_connections
        )

    @property
    def sockets(self) -> tuple[Any, ...]:
        return tuple(self._server.sockets or ()) if self._server else ()

    async def start(self) -> asyncio.Server:
        if self._server is not None:
            return self._server
        self._server = await asyncio.start_server(
            self._handle_client,
            host=self.host,
            port=self.port,
            limit=self.service.settings.max_jsonl_bytes + 1,
        )
        return self._server

    async def close(self) -> None:
        if self._server is None:
            return
        self._server.close()
        await self._server.wait_closed()
        self._server = None

    @staticmethod
    def _response(payload: dict[str, Any]) -> bytes:
        return (
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        ).encode("utf-8")

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        acquired = False
        peer = writer.get_extra_info("peername")
        remote_address = str(peer[0]) if isinstance(peer, tuple) and peer else None
        try:
            try:
                await asyncio.wait_for(self._capacity.acquire(), timeout=0.1)
                acquired = True
            except TimeoutError:
                writer.write(
                    self._response(
                        {
                            "status": "REJECTED",
                            "reason_code": "connection_capacity",
                        }
                    )
                )
                await writer.drain()
                return

            consecutive_rejections = 0
            message_times: deque[float] = deque()
            while not reader.at_eof():
                try:
                    line = await asyncio.wait_for(
                        reader.readline(),
                        timeout=self.service.settings.tcp_idle_timeout_seconds,
                    )
                except TimeoutError:
                    writer.write(
                        self._response(
                            {
                                "status": "REJECTED",
                                "reason_code": "idle_timeout",
                            }
                        )
                    )
                    await writer.drain()
                    break
                except ValueError:
                    writer.write(
                        self._response(
                            {
                                "status": "REJECTED",
                                "reason_code": "line_too_long",
                            }
                        )
                    )
                    await writer.drain()
                    break
                if not line:
                    break
                monotonic_now = time.monotonic()
                while message_times and monotonic_now - message_times[0] >= 60:
                    message_times.popleft()
                if (
                    len(message_times)
                    >= self.service.settings.tcp_max_messages_per_minute
                ):
                    writer.write(
                        self._response(
                            {
                                "status": "REJECTED",
                                "reason_code": "connection_rate_limit",
                            }
                        )
                    )
                    await writer.drain()
                    break
                message_times.append(monotonic_now)
                try:
                    receipt = await self.service.ingest_line(
                        line,
                        source_type=self.source_type,
                        remote_address=remote_address,
                    )
                    writer.write(self._response(asdict(receipt)))
                    consecutive_rejections = 0
                except ProtocolValidationError as exc:
                    consecutive_rejections += 1
                    writer.write(
                        self._response(
                            {
                                "status": "REJECTED",
                                "reason_code": exc.reason_code,
                                "detail": exc.detail,
                            }
                        )
                    )
                except ApplicationError as exc:
                    consecutive_rejections += 1
                    writer.write(
                        self._response(
                            {
                                "status": "REJECTED",
                                "reason_code": "application_policy",
                                "detail": str(exc),
                            }
                        )
                    )
                await writer.drain()
                if consecutive_rejections >= 3:
                    break
        finally:
            if acquired:
                self._capacity.release()
            writer.close()
            with suppress(BrokenPipeError, ConnectionResetError):
                await writer.wait_closed()


__all__ = ["TCPIngestServer"]
