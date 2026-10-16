"""Restricted MQTT administration RPC adapter; never provisions credentials."""

from __future__ import annotations

from typing import Any

from psycopg.types.json import Jsonb

from .metadata_repository import MetadataRepositoryError


class MqttAdminRepository:
    """Share the existing PostgreSQL repository's authenticated request context."""

    def __init__(self, repository: Any) -> None:
        self.repository = repository

    def _call(self, action: str, statement: str, params: tuple, station_id: str, *, write=False):
        if not hasattr(self.repository, "_protected_rpc"):
            raise MetadataRepositoryError(503, "MQTT_ADMIN_DISABLED", "MQTT 管理尚未启用。")
        try:
            if action in {"gateway.update", "gateway.activate"}:
                scope = self.station_scope(station_id, action)
                organization_id = scope["organization_id"]
            else:
                station = self.repository.get_station(station_id)
                if station is None:
                    raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "未找到该基地。")
                organization_id = station.organization_id
            return self.repository._protected_rpc(
                action,
                statement,
                params,
                organization_id=organization_id,
                station_id=station_id,
                write=write,
            )
        except MetadataRepositoryError as exc:
            cause = exc.__cause__
            if getattr(cause, "sqlstate", None) in {"42883", "42P01", "42703"}:
                raise MetadataRepositoryError(
                    503,
                    "MQTT_ADMIN_DISABLED",
                    "MQTT 管理迁移尚未安装。",
                ) from exc
            if exc.reason_code in {"RESOURCE_NOT_FOUND", "SCOPE_FORBIDDEN"}:
                raise MetadataRepositoryError(404, exc.reason_code, "未找到该基地或网关。") from exc
            if exc.reason_code == "MQTT_REQUEST_INVALID" or getattr(cause, "sqlstate", None) in {
                "22P02",
                "22003",
            }:
                raise MetadataRepositoryError(422, "MQTT_REQUEST_INVALID", "申请格式无效。") from exc
            if exc.reason_code in {"ROLE_FORBIDDEN", "MQTT_SOURCE_POLICY_FORBIDDEN", "MQTT_REVIEW_FORBIDDEN"}:
                raise MetadataRepositoryError(403, exc.reason_code, "不允许该操作。") from exc
            raise

    def station(self, station_id: str) -> dict:
        value = self._call(
            "gateway.read",
            "SELECT admin_rpc.mqtt_station(%s::uuid)",
            (station_id,),
            station_id,
        )
        for item in value.get("requests", []):
            item["can_review"] = item.get("actions", {}).get("review") is True
            item["can_cancel"] = item.get("actions", {}).get("cancel") is True
        return value

    def station_scope(self, station_id: str, action: str = "gateway.update") -> dict:
        return self._action_scope(action, station_id=station_id)

    def request_scope(self, request_id: str) -> dict:
        return self._action_scope("gateway.activate", request_id=request_id)

    def _action_scope(self, action, *, station_id=None, request_id=None):
        if not hasattr(self.repository, "_protected_rpc"):
            raise MetadataRepositoryError(503, "MQTT_ADMIN_DISABLED", "MQTT 管理尚未启用。")
        if action not in {"gateway.update", "gateway.activate"}:
            raise MetadataRepositoryError(403, "SCOPE_FORBIDDEN", "未知 MQTT 管理动作。")
        try:
            return self.repository._protected_rpc(
                action,
                "SELECT admin_rpc.mqtt_action_scope(%s,%s::uuid,%s::uuid)",
                (action, station_id, request_id),
            )
        except MetadataRepositoryError as exc:
            if getattr(exc.__cause__, "sqlstate", None) in {"42883", "42P01", "42703"}:
                raise MetadataRepositoryError(503, "MQTT_ADMIN_DISABLED", "MQTT 管理迁移尚未安装。") from exc
            raise

    def _request_station(self, request_id):
        if not hasattr(self.repository, "_protected_rpc"):
            raise MetadataRepositoryError(503, "MQTT_ADMIN_DISABLED", "MQTT 审批尚未启用。")
        try:
            station = self.repository._protected_rpc(
                "gateway.read", "SELECT admin_rpc.mqtt_request_scope(%s::uuid)", (request_id,)
            )
        except MetadataRepositoryError as exc:
            if getattr(exc.__cause__, "sqlstate", None) in {"42883", "42P01", "42703"}:
                raise MetadataRepositoryError(503, "MQTT_ADMIN_DISABLED", "MQTT 审批迁移尚未安装。") from exc
            raise
        if station is None:
            raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "未找到该申请。")
        return str(station)

    def review(self, request_id, decision, version, note, key_hash, trace_id):
        return self._call(
            "gateway.activate",
            "SELECT admin_rpc.mqtt_review(%s::uuid,%s,%s,%s,%s,%s::uuid)",
            (request_id, decision, version, note, key_hash, trace_id),
            self.request_scope(request_id)["station_id"],
            write=True,
        )

    def cancel(self, request_id, version, key_hash, trace_id):
        return self._call(
            "gateway.update",
            "SELECT admin_rpc.mqtt_cancel(%s::uuid,%s,%s,%s::uuid)",
            (request_id, version, key_hash, trace_id),
            self._action_scope("gateway.update", request_id=request_id)["station_id"],
            write=True,
        )

    def request(self, payload: dict, key_hash: str, trace_id: str) -> dict:
        return self._call(
            "gateway.update",
            "SELECT admin_rpc.mqtt_submit(%s::jsonb,%s,%s::uuid)",
            (Jsonb(payload), key_hash, trace_id),
            payload["station_id"],
            write=True,
        )
