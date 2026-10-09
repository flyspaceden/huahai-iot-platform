"""Scoped network settings API. Wi-Fi passwords are write-only."""

from __future__ import annotations

import asyncio
import time
from uuid import UUID, uuid4

from fastapi import Request

from huahai_iot.network_settings import validate_profile

from .metadata_repository import MetadataRepositoryError


class AdminNetworkRepository:
    def __init__(self, repository):
        self.repository = repository

    def call(self, gateway, function, params, write=False):
        value = self.repository.get_gateway(gateway)
        station = None if value is None else self.repository.get_station(value.station_id)
        if station is None:
            raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "未找到盒子。")
        for attempt in range(3):
            try:
                return self.repository._protected_rpc(
                    "gateway.update" if write else "gateway.read",
                    "SELECT admin_rpc." + function,
                    params,
                    organization_id=station.organization_id,
                    station_id=station.station_id,
                    write=write,
                )
            except MetadataRepositoryError as error:
                state = getattr(error.__cause__, "sqlstate", None)
                if write and state in {"40001", "40P01"} and attempt < 2:
                    time.sleep(0.01 * (2**attempt))
                    continue
                raise
        raise RuntimeError("NETWORK_RETRY_EXHAUSTED")

    def get(self, gateway):
        return self.call(gateway, "gateway_network_get(%s::uuid)", (gateway,))

    def create(self, gateway, body):
        return self.call(
            gateway,
            "gateway_network_create(%s::uuid,%s::uuid,%s,%s,%s,%s,%s::uuid)",
            (
                gateway,
                body["request_id"],
                body["expected_version"],
                body["mode"],
                body["ssid"],
                body["password"],
                str(uuid4()),
            ),
            True,
        )


class ControlNetworkRepository:
    def __init__(self, factory):
        self.factory = factory

    def _call(self, function, params=()):
        try:
            with self.factory() as connection:
                row = connection.execute("SELECT service_rpc." + function, params).fetchone()
                return None if row is None else row[0]
        except Exception as error:
            raise MetadataRepositoryError(
                503, "NETWORK_CONTROL_UNAVAILABLE", "网络切换服务暂不可用。"
            ) from error

    def claim(self):
        return self._call("gateway_network_claim()")

    def mark(self, request, seq, digest):
        return self._call("gateway_network_mark(%s::uuid,%s,%s)", (request, seq, digest))

    def for_result(self, request, node):
        return self._call("gateway_network_for_result(%s::uuid,%s)", (request, node))

    def record(self, body):
        return self._call(
            "gateway_network_record(%s::uuid,%s,%s,%s,%s,%s,%s,%s,%s)",
            tuple(
                body[k]
                for k in (
                    "request_id",
                    "node",
                    "epoch",
                    "nonce",
                    "boot_id",
                    "seq",
                    "payload_sha256",
                    "mode",
                    "status",
                )
            ),
        )


def install_network_routes(
    app, *, repository, authenticated_dependency, write_dependency, api_error, success
):
    path = "/api/iot/admin/v1/gateways/{gateway_id}/network-settings"

    async def call(fn, *args):
        try:
            return await asyncio.to_thread(fn, *args)
        except MetadataRepositoryError as error:
            raise api_error(
                error.status_code, error.reason_code, "网络切换未确认，请刷新核对当前方式。"
            ) from error

    @app.get(path)
    async def get(request: Request, gateway_id: UUID, principal=authenticated_dependency):
        return success(request, await call(repository.get, str(gateway_id)))

    @app.post(path)
    async def create(request: Request, gateway_id: UUID, principal=write_dependency):
        # Parse here so validation never echoes a password in a 422 document.
        try:
            raw = await request.body()
            if len(raw) > 2048:
                raise ValueError
            body = await request.json()
            if type(body) is not dict or set(body) != {
                "request_id",
                "expected_version",
                "mode",
                "ssid",
                "password",
            }:
                raise ValueError
            body["request_id"] = str(UUID(body["request_id"]))
            if type(body["expected_version"]) is not int or body["expected_version"] < 0:
                raise ValueError
            validate_profile(body["mode"], body["ssid"], body["password"])
        except (ValueError, TypeError, KeyError, UnicodeError) as error:
            raise api_error(
                422, "NETWORK_PROFILE_INVALID", "请核对联网方式、Wi-Fi名称和8至63字节的密码。"
            ) from error
        value = await call(repository.create, str(gateway_id), body)
        return success(request, value)
