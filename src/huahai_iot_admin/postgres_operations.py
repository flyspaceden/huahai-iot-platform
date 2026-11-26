"""PostgreSQL adapter for read-only Phase 6 operations evidence."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import psycopg

from .metadata_repository import MetadataRepositoryError

_OPERATIONS_CONTRACT_SOURCE = "010_admin_operations_readonly:v1:2026-09-03"
_EXPECTED_OPERATIONS_CHECKSUM = hashlib.sha256(
    _OPERATIONS_CONTRACT_SOURCE.encode("utf-8")
).hexdigest()
_BOUNDED_CONTRACT_SOURCE = "013_admin_operations_bounded:v1:2026-09-03"
_EXPECTED_BOUNDED_CHECKSUM = hashlib.sha256(
    _BOUNDED_CONTRACT_SOURCE.encode("utf-8")
).hexdigest()
_PROJECTION_CONTRACT_SOURCE = "014_admin_ingest_scope_projection:v1:2026-09-03"
_EXPECTED_PROJECTION_CHECKSUM = hashlib.sha256(
    _PROJECTION_CONTRACT_SOURCE.encode("utf-8")
).hexdigest()


@dataclass(frozen=True, slots=True)
class PostgresOperationsPage:
    """One database-bounded descending-time keyset page."""

    items: tuple[dict[str, object], ...]
    next_key: tuple[str, str] | None


def _page(
    value: object,
    *,
    limit: int,
    timestamp_field: str,
    identity_field: str,
) -> PostgresOperationsPage:
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise RuntimeError("POSTGRES_ADMIN_OPERATIONS_PAGE_INVALID")
    rows = tuple(value)
    has_more = len(rows) > limit
    selected = rows[:limit]
    next_key = None
    if has_more and selected:
        last = selected[-1]
        timestamp = last.get(timestamp_field)
        identity = last.get(identity_field)
        if not isinstance(timestamp, str) or not isinstance(identity, str):
            raise RuntimeError("POSTGRES_ADMIN_OPERATIONS_CURSOR_INVALID")
        next_key = (timestamp, identity)
    return PostgresOperationsPage(items=selected, next_key=next_key)


# 磁盘用量门槛（百分比）：八成需关注、九成严重。只在系统健康页显示，不主动发消息。
DISK_HIGH_PERCENT = 80
DISK_CRITICAL_PERCENT = 90


def disk_component(path: Path | None, now: datetime, *, statvfs=None) -> dict[str, object]:
    """检查照片私有存储目录所在磁盘的用量；返回内容不带目录路径。

    状态只用本接口已有的词：HEALTHY / ATTENTION / UNVERIFIED。九成以上没有更重的已有状态词，
    仍用 ATTENTION，靠 reason_code=DISK_USAGE_CRITICAL 与 message 里的“严重”区分。
    """
    timestamp = now.isoformat()
    if path is None:
        return {
            "component": "disk",
            "status": "UNVERIFIED",
            "reason_code": "DISK_PROBE_NOT_CONFIGURED",
            "checked_at": timestamp,
            "evidence": {},
        }
    try:
        result = (statvfs or os.statvfs)(path)
        block = int(result.f_frsize)
        total = int(result.f_blocks) * block
        used = (int(result.f_blocks) - int(result.f_bfree)) * block
        free = int(result.f_bavail) * block
        # 与 df 同口径：已用 / (已用 + 普通进程可用)，保留块不算可用空间。
        capacity = used + free
        if block <= 0 or total <= 0 or capacity <= 0 or used < 0 or free < 0:
            raise OSError("invalid statvfs result")
    except (OSError, ValueError, TypeError, AttributeError):
        return {
            "component": "disk",
            "status": "UNVERIFIED",
            "reason_code": "DISK_PROBE_FAILED",
            "message": "磁盘检查失败，请重试",
            "checked_at": timestamp,
            "evidence": {},
        }
    percent = used * 100 // capacity
    if percent >= DISK_CRITICAL_PERCENT:
        status, reason = "ATTENTION", "DISK_USAGE_CRITICAL"
        message = f"严重：磁盘已用 {percent}%，请尽快清理或扩容"
    elif percent >= DISK_HIGH_PERCENT:
        status, reason = "ATTENTION", "DISK_USAGE_HIGH"
        message = f"警告：磁盘已用 {percent}%，请安排清理或扩容"
    else:
        status, reason = "HEALTHY", "DISK_USAGE_OK"
        message = f"磁盘已用 {percent}%"
    return {
        "component": "disk",
        "status": status,
        "reason_code": reason,
        "message": message,
        "checked_at": timestamp,
        "evidence": {"used_percent": percent, "free_bytes": free, "total_bytes": total},
    }


def _valid_operations_contract(contract: object) -> bool:
    return bool(
        isinstance(contract, dict)
        and contract.get("operations_status") == "APPLIED"
        and contract.get("operations_checksum") == _EXPECTED_OPERATIONS_CHECKSUM
        and contract.get("force_rls_table_count") == 2
        and contract.get("maximum_page_size") == 200
        and contract.get("login_direct_table_access") is False
        and contract.get("public_operations_execute") is False
        and contract.get("operations_action_mapping_complete") is True
        and contract.get("retry_rpc_present") is False
        and contract.get("outbox_rpc_present") is False
        and contract.get("tdengine_rpc_present") is False
    )


def _valid_bounded_contract(contract: object) -> bool:
    return bool(
        isinstance(contract, dict)
        and contract.get("bounded_status") == "APPLIED"
        and contract.get("bounded_checksum") == _EXPECTED_BOUNDED_CHECKSUM
        and contract.get("force_rls_table_count") == 3
        and contract.get("required_index_count") == 8
        and contract.get("untargeted_operations_policy_present") is False
        and contract.get("admin_policies_target_data_owner") is True
        and contract.get("ai_policy_isolated") is True
        and contract.get("service_helper_execute") is False
        and contract.get("runtime_policies_present") is True
        and contract.get("summary_trigger_present") is True
        and contract.get("rejection_page_uses_summary") is True
        and contract.get("health_uses_exists") is True
        and contract.get("health_uses_full_count") is False
        and contract.get("login_direct_table_access") is False
        and contract.get("retry_rpc_present") is False
        and contract.get("outbox_rpc_present") is False
        and contract.get("tdengine_rpc_present") is False
    )


def _valid_projection_contract(contract: object) -> bool:
    return bool(
        isinstance(contract, dict)
        and contract.get("projection_status") == "APPLIED"
        and contract.get("projection_checksum") == _EXPECTED_PROJECTION_CHECKSUM
        and contract.get("projection_force_rls") is True
        and contract.get("projection_index_count") == 16
        and contract.get("projection_sync_trigger") is True
        and contract.get("gateway_rebuild_trigger") is True
        and contract.get("page_uses_projection") is True
        and contract.get("page_uses_base_messages") is False
        and contract.get("health_uses_projection") is True
        and contract.get("login_direct_projection_access") is False
        and contract.get("public_projection_helpers") is False
        and contract.get("retry_rpc_present") is False
        and contract.get("outbox_rpc_present") is False
    )


class PostgresOperationsMixin:
    """Read-only operations methods; no retry or external mutation is exposed."""

    supports_operations_keyset_pagination = True

    def validate_contract(self) -> dict[str, object]:
        base = super().validate_contract()
        try:
            with self._connect() as connection:
                contract = connection.execute(
                    "SELECT admin_rpc.operations_readonly_contract_status()"
                ).fetchone()[0]
        except psycopg.Error as exc:
            raise RuntimeError("POSTGRES_ADMIN_OPERATIONS_CONTRACT_UNAVAILABLE") from exc
        if not _valid_operations_contract(contract):
            raise RuntimeError("POSTGRES_ADMIN_OPERATIONS_CONTRACT_INVALID")
        try:
            with self._connect() as connection:
                bounded = connection.execute(
                    "SELECT admin_rpc.operations_bounded_contract_status()"
                ).fetchone()[0]
        except psycopg.Error as exc:
            raise RuntimeError("POSTGRES_ADMIN_OPERATIONS_BOUNDED_CONTRACT_UNAVAILABLE") from exc
        if not _valid_bounded_contract(bounded):
            raise RuntimeError("POSTGRES_ADMIN_OPERATIONS_BOUNDED_CONTRACT_INVALID")
        try:
            with self._connect() as connection:
                projection = connection.execute(
                    "SELECT admin_rpc.ingest_scope_projection_contract_status()"
                ).fetchone()[0]
        except psycopg.Error as exc:
            raise RuntimeError("POSTGRES_ADMIN_INGEST_PROJECTION_CONTRACT_UNAVAILABLE") from exc
        if not _valid_projection_contract(projection):
            raise RuntimeError("POSTGRES_ADMIN_INGEST_PROJECTION_CONTRACT_INVALID")
        return {**base, **contract, **bounded, **projection}

    def readiness(self) -> bool:
        """Probe only the administration PostgreSQL dependency."""

        try:
            with self._connect() as connection:
                connection.execute("SET LOCAL statement_timeout = '3000ms'")
                row = connection.execute(
                    "SELECT admin_rpc.operations_readonly_contract_status(),"
                    "admin_rpc.operations_bounded_contract_status(),"
                    "admin_rpc.ingest_scope_projection_contract_status()"
                ).fetchone()
            return bool(
                row is not None
                and _valid_operations_contract(row[0])
                and _valid_bounded_contract(row[1])
                and _valid_projection_contract(row[2])
            )
        except psycopg.Error:
            return False

    def page_ingest_messages(
        self,
        *,
        organization_id: str | None,
        station_id: str | None,
        status: str | None,
        after_received_at: datetime | None,
        after_message_id: str | None,
        limit: int,
    ) -> PostgresOperationsPage:
        value = self._protected_rpc(
            "telemetry.read",
            "SELECT admin_rpc.page_ingest_messages(%s,%s,%s,%s,%s,%s)",
            (
                organization_id,
                station_id,
                status,
                after_received_at,
                after_message_id,
                limit,
            ),
            organization_id=organization_id,
            station_id=station_id,
        )
        return _page(
            value,
            limit=limit,
            timestamp_field="received_at",
            identity_field="message_id",
        )

    def page_ingest_rejections(
        self,
        *,
        reason_code: str | None,
        after_last_seen_at: datetime | None,
        after_reason_code: str | None,
        limit: int,
    ) -> PostgresOperationsPage:
        value = self._protected_rpc(
            "audit.read",
            "SELECT admin_rpc.page_ingest_rejections(%s,%s,%s,%s)",
            (reason_code, after_last_seen_at, after_reason_code, limit),
        )
        return _page(
            value,
            limit=limit,
            timestamp_field="last_seen_at",
            identity_field="reason_code",
        )

    def system_health_snapshot(
        self, *, checked_at: datetime, disk_root: Path | None = None
    ) -> list[dict[str, object]]:
        token = self._current_token_hash.get()
        if token is None:
            raise MetadataRepositoryError(
                401, "AUTH_SESSION_REQUIRED", "Authentication is required."
            )
        probing = False
        try:
            with self._connect() as connection:
                connection.execute(
                    "SELECT iam.authorize_request(%s,'system.read',NULL,NULL)", (token,)
                ).fetchone()
                # 探针预算只约束探针，认证沿用其它管理读取的会话锁等待规则。
                connection.execute("SET LOCAL statement_timeout = '3000ms'")
                connection.execute("SET LOCAL lock_timeout = '1000ms'")
                probing = True
                row = connection.execute(
                    "SELECT admin_rpc.postgres_operations_health(%s)", (checked_at,)
                ).fetchone()
                probing = False
                value = None if row is None else row[0]
        except (psycopg.errors.QueryCanceled, psycopg.errors.LockNotAvailable) as exc:
            if not probing:
                self._raise_database_error(exc)
            timestamp = checked_at.isoformat()
            return [{
                "component": "api",
                "status": "HEALTHY",
                "reason_code": "PROCESS_RESPONDING",
                "checked_at": timestamp,
                "evidence": {},
            }] + [
                {
                    "component": component,
                    "status": "UNVERIFIED",
                    "reason_code": "HEALTH_PROBE_TIMEOUT",
                    "message": "健康检查超时，请重试",
                    "checked_at": timestamp,
                    "evidence": {},
                }
                for component in ("postgresql", "tdengine", "worker", "disk", "backup")
            ]
        except psycopg.Error as exc:
            self._raise_database_error(exc)
        if not isinstance(value, dict):
            raise RuntimeError("POSTGRES_ADMIN_HEALTH_INVALID")
        queue = value.get("worker_queue")
        if not isinstance(queue, dict):
            raise RuntimeError("POSTGRES_ADMIN_HEALTH_INVALID")
        worker_status = "ATTENTION" if queue.get("blocked") is True else "UNVERIFIED"
        worker_reason = (
            "WORKER_QUEUE_BLOCKED"
            if worker_status == "ATTENTION"
            else "WORKER_PROBE_NOT_CONFIGURED"
        )
        timestamp = checked_at.isoformat()
        return [
            {
                "component": "api",
                "status": "HEALTHY",
                "reason_code": "PROCESS_RESPONDING",
                "checked_at": timestamp,
                "evidence": {},
            },
            {
                "component": "postgresql",
                "status": "HEALTHY",
                "reason_code": "POSTGRESQL_QUERY_OK",
                "checked_at": timestamp,
                "evidence": {"operations_contract": "APPLIED"},
            },
            {
                "component": "tdengine",
                "status": "UNVERIFIED",
                "reason_code": "TDENGINE_PROBE_NOT_CONFIGURED",
                "checked_at": timestamp,
                "evidence": {},
            },
            {
                "component": "worker",
                "status": worker_status,
                "reason_code": worker_reason,
                "checked_at": timestamp,
                "evidence": queue,
            },
            disk_component(disk_root, checked_at),
            {
                "component": "backup",
                "status": "UNVERIFIED",
                "reason_code": "BACKUP_PROBE_NOT_CONFIGURED",
                "checked_at": timestamp,
                "evidence": {},
            },
        ]


__all__ = ["PostgresOperationsMixin", "PostgresOperationsPage", "disk_component"]
