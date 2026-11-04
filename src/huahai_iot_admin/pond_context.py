"""塘口上下文只返回当前功能和资源权限的交集。"""

import asyncio
from typing import Literal
from uuid import UUID

from fastapi import Request

from .metadata_repository import MetadataRepositoryError


class PondContextRepository:
    def __init__(self, repository):
        self.repository = repository

    def options(self, station_id, operation):
        action = {"gateways": "gateway.read", "sensors": "sensor.read", "telemetry": "telemetry.read",
                  "gateway_create": "gateway.create", "sensor_create": "sensor.create"}[operation]
        return self.repository._protected_rpc(
            action, "SELECT admin_rpc.pond_options(%s::uuid,%s)",
            (station_id, action),
        )

    def gateways(self, unit_id, operation="gateways"):
        action = {"gateways": "gateway.read", "sensors": "sensor.read", "telemetry": "telemetry.read",
                  "sensor_create": "sensor.create"}[operation]
        return self.repository._protected_rpc(
            action, "SELECT admin_rpc.pond_gateway_catalog_for_action(%s::uuid,%s)", (unit_id, action),
        )


def install_pond_context_routes(app, *, repository, authenticated_dependency, api_error, success):
    prefix = "/api/iot/admin/v1"

    async def invoke(method, *args):
        try:
            return await asyncio.to_thread(method, *args)
        except MetadataRepositoryError as error:
            raise api_error(error.status_code, error.reason_code, "塘口资料暂不可访问，请核对权限或重试。") from error

    @app.get(prefix + "/ponds")
    async def options(request: Request, station_id: UUID,
                      operation: Literal["gateways", "sensors", "telemetry", "gateway_create", "sensor_create"] = "gateways",
                      principal=authenticated_dependency):
        return success(request, await invoke(repository.options, str(station_id), operation))

    @app.get(prefix + "/ponds/{unit_id}/gateways")
    async def gateways(request: Request, unit_id: UUID,
                       operation: Literal["gateways", "sensors", "telemetry", "sensor_create"] = "gateways",
                       principal=authenticated_dependency):
        return success(request, await invoke(repository.gateways, str(unit_id), operation))
