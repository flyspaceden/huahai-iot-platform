"""Scoped admin and dedicated control-service RPC adapters for read probes."""

from __future__ import annotations

import json
from uuid import uuid4

from .metadata_repository import MetadataRepositoryError


class AdminDiagnosticRepository:
    def __init__(self, repository):
        self.repository = repository

    def _context(self, gateway_id):
        gateway = self.repository.get_gateway(gateway_id)
        if gateway is None:
            raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "未找到盒子。")
        station = self.repository.get_station(gateway.station_id)
        if station is None:
            raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "未找到基地。")
        return gateway, station

    def create(self, gateway_id, request_id, bus_id, address, function, start, count):
        gateway, station = self._context(gateway_id)
        return self.repository._protected_rpc(
            "sensor.create",
            "SELECT admin_rpc.sensor_diagnostic_create(%s::uuid,%s::uuid,%s,%s,%s,%s,%s,%s::uuid)",
            (gateway.gateway_id, request_id, bus_id, address, function, start, count, str(uuid4())),
            organization_id=station.organization_id,
            station_id=station.station_id,
            write=True,
        )

    def get(self, gateway_id, request_id):
        gateway, station = self._context(gateway_id)
        return self.repository._protected_rpc(
            "gateway.read",
            "SELECT admin_rpc.sensor_diagnostic_get(%s::uuid,%s::uuid)",
            (gateway.gateway_id, request_id),
            organization_id=station.organization_id,
            station_id=station.station_id,
        )


class ControlDiagnosticRepository:
    def __init__(self, connect_factory):
        self.connect_factory = connect_factory

    def _rpc(self, statement, params=()):
        try:
            with self.connect_factory() as connection:
                row = connection.execute(statement, params).fetchone()
                value = None if row is None else row[0]
        except Exception as exc:
            raise MetadataRepositoryError(
                503, "DIAGNOSTIC_CONTROL_UNAVAILABLE", "试读控制服务暂不可用。"
            ) from exc
        if type(value) is str:
            try:
                value = json.loads(value)
            except ValueError as exc:
                raise MetadataRepositoryError(
                    503, "DIAGNOSTIC_CONTROL_INVALID", "试读控制服务返回无效结果。"
                ) from exc
        return value

    def claim(self):
        return self._rpc("SELECT service_rpc.sensor_diagnostic_claim()")

    def mark(self, request_id, seq, digest, status, error_code=None):
        return self._rpc(
            "SELECT service_rpc.sensor_diagnostic_mark(%s::uuid,%s,%s,%s,%s)",
            (request_id, seq, digest, status, error_code),
        )

    def for_result(self, request_id, node):
        return self._rpc(
            "SELECT service_rpc.sensor_diagnostic_for_result(%s::uuid,%s)",
            (request_id, node),
        )

    def record(self, body):
        return self._rpc(
            "SELECT service_rpc.sensor_diagnostic_record(%s::uuid,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                body["request_id"], body["node"], body["epoch"], body["nonce"],
                body["boot_id"], body["seq"], body["payload_sha256"], body["status"],
                body["raw_frame_hex"], body["error_code"], body["observed_at_ms"],
            ),
        )
