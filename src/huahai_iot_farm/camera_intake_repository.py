"""果园摄像头收图服务的数据库入口：调迁移 121 的 camera_intake_* 和迁移 149 的 camera_preview_* 函数，
以及迁移 157 的 gateway_network_* 函数。

每次调用开一个连接、一个事务。异常只带 HTTP 状态和原因码，不带数据库原文。
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.rows import tuple_row
from psycopg.types.json import Jsonb

from huahai_iot.runtime import postgres_connection_factory

log = logging.getLogger(__name__)

_REASON = re.compile(r"HUAI_REASON:([A-Z0-9_]+)")
_STATUS = {
    "BAD_NONCE": 401,
    "NONCE_REPLAYED": 401,
    "GRANT_INVALID": 401,
    "GATEWAY_NOT_IN_SERVICE": 403,
    "VALIDATION_FAILED": 422,
    "NOT_READY": 503,
}


class IntakeError(Exception):
    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status, self.code = status, code


def _translate(error: psycopg.Error) -> IntakeError:
    match = _REASON.fullmatch(error.diag.message_primary or "")
    if match and match[1] in _STATUS:
        return IntakeError(_STATUS[match[1]], match[1])
    if isinstance(error, psycopg.DataError):  # 参数本身进不了库，例如文本里有 \u0000
        return IntakeError(422, "VALIDATION_FAILED")
    log.warning("camera intake database error: %s sqlstate=%s", type(error).__name__, error.sqlstate)
    return IntakeError(503, "UNAVAILABLE")


class CameraIntakeRepository:
    def __init__(self, connect: Callable[[], psycopg.Connection]):
        self._connect = connect

    @classmethod
    def from_environment(cls) -> CameraIntakeRepository:
        return cls(
            postgres_connection_factory(
                os.getenv("HUAI_CAMERA_INTAKE_POSTGRES_DSN", ""),
                os.getenv("HUAI_CAMERA_INTAKE_POSTGRES_PASSWORD_FILE"),
            )
        )

    def _call(self, function: str, *args: Any) -> Any:
        query = sql.SQL("SELECT {}({})").format(
            sql.Identifier("farm", function), sql.SQL(",").join([sql.Placeholder()] * len(args))
        )
        try:
            with self._connect() as connection, connection.cursor(row_factory=tuple_row) as cursor:
                cursor.execute("SET LOCAL statement_timeout = '10s'")
                return cursor.execute(query, args).fetchone()[0]
        except psycopg.Error as error:
            raise _translate(error) from None

    def plan(self, node: str, nonce: str) -> dict:
        return self._call("camera_intake_plan", node, nonce)

    def begin(
        self, node: str, nonce: str, items: list[dict], failures: list[dict], grant_hashes: list[str]
    ) -> dict:
        return self._call("camera_intake_begin", node, nonce, Jsonb(items), Jsonb(failures), grant_hashes)

    def target(self, node: str, upload_id: UUID, grant_hash: str) -> dict:
        return self._call("camera_intake_target", node, upload_id, grant_hash)

    def complete(
        self,
        node: str,
        upload_id: UUID,
        width: int,
        height: int,
        thumb_sha256: str | None,
        thumb_bytes: int | None,
    ) -> dict:
        return self._call(
            "camera_intake_complete", node, upload_id, width, height, thumb_sha256, thumb_bytes
        )

    def reject(self, node: str, upload_id: UUID, grant_hash: str, reason: str) -> None:
        self._call("camera_intake_reject", node, upload_id, grant_hash, reason)

    # ── 调球机预览图（迁移 149 的 camera_preview_*）────────────────────────────────────
    def preview_begin(
        self,
        node: str,
        nonce: str,
        request_id: UUID,
        captured_at: str,
        byte_size: int,
        sha256: str,
        grant_hash: str,
    ) -> dict:
        return self._call(
            "camera_preview_begin", node, nonce, request_id, captured_at, byte_size, sha256, grant_hash
        )

    def preview_target(self, node: str, upload_id: UUID, grant_hash: str) -> dict:
        return self._call("camera_preview_target", node, upload_id, grant_hash)

    def preview_complete(self, node: str, upload_id: UUID, width: int, height: int) -> dict:
        return self._call("camera_preview_complete", node, upload_id, width, height)

    def preview_reject(self, node: str, upload_id: UUID, grant_hash: str, reason: str) -> None:
        self._call("camera_preview_reject", node, upload_id, grant_hash, reason)

    def preview_purge(self, limit: int) -> list[UUID]:
        """删掉存满 7 天的预览行和资产行，返回要删文件的资产编号。"""
        return list(self._call("camera_preview_purge", limit) or [])

    # ── 盒子联网设置（迁移 157 的 gateway_network_*）──────────────────────────────────
    def network_exchange(self, node: str, nonce: str, report: dict) -> dict:
        """记下盒子的报告，返回 {gateway_id, desired_version, settings}；settings 里的 WiFi 密码还是密文。"""
        return self._call("gateway_network_exchange", node, nonce, Jsonb(report))

    def network_unreadable(self, gateway_id: UUID, version: int) -> None:
        self._call("gateway_network_unreadable", gateway_id, version)

    def network_purge(self) -> int:
        """清掉存满 7 天的密文，返回清了几台。"""
        return self._call("gateway_network_purge")
