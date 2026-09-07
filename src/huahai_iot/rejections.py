"""Fail-closed protocol rejection audit sinks.

The database record never contains the rejected packet itself.  It stores only
the classified reason plus a SHA-256/length descriptor, avoiding accidental
device-payload or credential leakage in operator-facing tables.
"""

from __future__ import annotations

import hashlib
import ipaddress
from collections.abc import Callable
from typing import Protocol
from uuid import uuid4


class RejectionSink(Protocol):
    def record(
        self,
        payload: bytes | str,
        *,
        reason_code: str,
        remote_address: str | None = None,
    ) -> None: ...


class PostgresRejectionSink:
    _INSERT_SQL = """
        INSERT INTO iot.ingest_rejections (
            trace_id, reason_code, safe_excerpt, remote_address
        ) VALUES (%s, %s, %s, %s)
    """

    def __init__(self, connection_factory: Callable[[], object]) -> None:
        self._connection_factory = connection_factory

    def record(
        self,
        payload: bytes | str,
        *,
        reason_code: str,
        remote_address: str | None = None,
    ) -> None:
        encoded = payload.encode("utf-8", errors="replace") if isinstance(payload, str) else bytes(payload)
        safe_descriptor = f"sha256={hashlib.sha256(encoded).hexdigest()} bytes={len(encoded)}"
        try:
            safe_remote = (
                None
                if remote_address is None
                else str(ipaddress.ip_address(remote_address))
            )
        except ValueError:
            safe_remote = None
        connection = self._connection_factory()
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    self._INSERT_SQL,
                    (
                        str(uuid4()),
                        reason_code[:64],
                        safe_descriptor,
                        safe_remote,
                    ),
                )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()


__all__ = ["PostgresRejectionSink", "RejectionSink"]
