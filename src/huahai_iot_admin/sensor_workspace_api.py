"""Measurement-point and channel-history endpoints for the collection workspace."""

from __future__ import annotations

import asyncio
from psycopg.errors import QueryCanceled
from uuid import UUID, uuid4

from fastapi import Query, Request
from pydantic import BaseModel, ConfigDict, Field

from .metadata_repository import MetadataRepositoryError


class PointCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    station_id: UUID
    unit_id: UUID | None = None
    name: str = Field(min_length=1, max_length=120)


class SensorWorkspaceRepository:
    def __init__(self, repository):
        self.repository = repository

    def _station(self, identifier):
        station = self.repository.get_station(identifier)
        if station is None:
            raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "未找到基地。")
        return station

    def points(self, station_id, unit_id=None):
        if unit_id:
            return self.repository._protected_rpc(
                "sensor.read", "SELECT admin_rpc.measurement_points_for_pond(%s::uuid,%s::uuid)",
                (station_id, unit_id),
            )
        station = self._station(station_id)
        return self.repository._protected_rpc(
            "station.read",
            "SELECT admin_rpc.measurement_points(%s::uuid)",
            (station.station_id,),
            organization_id=station.organization_id,
            station_id=station.station_id,
        )

    def create_point(self, station_id, name, unit_id=None):
        if unit_id:
            return self.repository._protected_rpc(
                "sensor.create", "SELECT admin_rpc.measurement_point_create_for_pond(%s::uuid,%s::uuid,%s,%s::uuid)",
                (station_id, unit_id, name, str(uuid4())), write=True,
            )
        station = self._station(station_id)
        return self.repository._protected_rpc(
            "sensor.create",
            "SELECT admin_rpc.measurement_point_create(%s::uuid,%s,%s::uuid)",
            (station.station_id, name, str(uuid4())),
            organization_id=station.organization_id,
            station_id=station.station_id,
            write=True,
        )

    def observations(self, gateway_id, channel_id=None, since_ms=None, limit=200, until_ms=None, unit_id=None, latest_only=False):
        if latest_only and (not unit_id or since_ms is not None or until_ms is not None):
            raise MetadataRepositoryError(422, "VALIDATION_FAILED", "当前读数需要先选塘或地块，不能同时查询历史时间范围。")
        if latest_only:
            return self.repository._protected_rpc(
                "telemetry.read", "SELECT admin_rpc.pond_channel_latest_telemetry(%s::uuid,%s::uuid,%s,%s)",
                (unit_id, gateway_id, channel_id, limit), statement_timeout_ms=6000,
            )
        if unit_id:
            return self.repository._protected_rpc(
                "telemetry.read", "SELECT admin_rpc.pond_channel_telemetry(%s::uuid,%s::uuid,%s,%s,%s,%s)",
                (unit_id, gateway_id, channel_id, since_ms, limit, until_ms),
                statement_timeout_ms=6000 if since_ms is None and until_ms is None else None,
            )
        gateway = self.repository.get_gateway(gateway_id)
        if gateway is None:
            raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "未找到网关。")
        station = self._station(gateway.station_id)
        return self.repository._protected_rpc(
            "gateway.read",
            "SELECT admin_rpc.channel_telemetry(%s::uuid,%s,%s,%s,%s)",
            (gateway.gateway_id, channel_id, since_ms, limit, until_ms),
            organization_id=station.organization_id,
            station_id=station.station_id,
        )

    def reported(self, gateway_id, unit_id=None):
        if unit_id:
            return self.repository._protected_rpc(
                "gateway.read", "SELECT admin_rpc.sensor_report_get_for_pond(%s::uuid,%s::uuid)",
                (gateway_id, unit_id),
            )
        gateway = self.repository.get_gateway(gateway_id)
        if gateway is None:
            raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "未找到网关。")
        station = self._station(gateway.station_id)
        return self.repository._protected_rpc(
            "gateway.read",
            "SELECT admin_rpc.sensor_report_get(%s::uuid)",
            (gateway.gateway_id,),
            organization_id=station.organization_id,
            station_id=station.station_id,
        )


def install_sensor_workspace_routes(
    app, *, repository, authenticated_dependency, write_dependency, api_error, success,
    require_pond_context=False,
):
    prefix = "/api/iot/admin/v1"

    def require_unit(unit_id):
        if require_pond_context and unit_id is None:
            raise api_error(422, "POND_REQUIRED", "请先选择塘口或地块。")

    async def invoke(method, *args, **kwargs):
        try:
            return await asyncio.to_thread(method, *args, **kwargs)
        except MetadataRepositoryError as error:
            if getattr(method, "__name__", "") == "observations" and isinstance(error.__cause__, QueryCanceled):
                raise api_error(503, "TELEMETRY_QUERY_TIMEOUT", "当前读数暂不可用，请稍后重试。") from error
            raise api_error(
                error.status_code, error.reason_code, "采集配置请求未完成，请核对权限或刷新重试。"
            ) from error

    @app.get(prefix + "/measurement-points")
    async def points(request: Request, station_id: UUID, unit_id: UUID | None = None, principal=authenticated_dependency):
        require_unit(unit_id)
        return success(request, await invoke(repository.points, str(station_id), str(unit_id)) if unit_id else await invoke(repository.points, str(station_id)))

    @app.post(prefix + "/measurement-points")
    async def create_point(request: Request, body: PointCreate, principal=write_dependency):
        require_unit(body.unit_id)
        return success(request, await invoke(repository.create_point, str(body.station_id), body.name, str(body.unit_id)) if body.unit_id else await invoke(repository.create_point, str(body.station_id), body.name))

    @app.get(prefix + "/gateways/{gateway_id}/channel-telemetry")
    async def observations(
        request: Request,
        gateway_id: UUID,
        channel_id: str | None = None,
        since_ms: int | None = None,
        until_ms: int | None = None,
        limit: int = Query(default=200, ge=1, le=1000),
        unit_id: UUID | None = None,
        latest_only: bool = False,
        principal=authenticated_dependency,
    ):
        require_unit(unit_id)
        args = (str(gateway_id), channel_id, since_ms, limit, until_ms)
        if latest_only:
            if unit_id is None or since_ms is not None or until_ms is not None:
                raise api_error(422, "VALIDATION_FAILED", "当前读数需要先选塘或地块，不能同时查询历史时间范围。")
            return success(request, await invoke(repository.observations, *args, str(unit_id), latest_only=True))
        return success(
            request,
            await invoke(repository.observations, *args, str(unit_id)) if unit_id else await invoke(repository.observations, *args),
        )

    @app.get(prefix + "/gateways/{gateway_id}/runtime-status")
    async def runtime_status(request: Request, gateway_id: UUID, unit_id: UUID | None = None, principal=authenticated_dependency):
        require_unit(unit_id)
        return success(request, await invoke(repository.reported, str(gateway_id), str(unit_id)) if unit_id else await invoke(repository.reported, str(gateway_id)))
