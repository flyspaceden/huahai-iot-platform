"""手机当前位置只读解析与当前位置天气，不修改基地档案或留存位置历史。"""
from collections import OrderedDict
from threading import Lock
from time import monotonic
from uuid import UUID

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field

from .repository import fail

# 坐标四舍五入到 3 位小数（约 100 米）再查询和做缓存键，同一片地方不重复消耗腾讯配额。
COORDINATE_DECIMALS = 3
RATE_LIMIT_SECONDS = 10


class LocationQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False, strict=True)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False, strict=True)


def rounded(body):
    return round(body.latitude, COORDINATE_DECIMALS), round(body.longitude, COORDINATE_DECIMALS)


def install_location_routes(router, service, result):
    recent, lock = OrderedDict(), Lock()

    def throttle(kind, actor, organization_id, message):
        key, now = (kind, str(actor["user_id"]), str(organization_id)), monotonic()
        with lock:
            if now - recent.get(key, -60) < RATE_LIMIT_SECONDS:
                fail("LOCATION_RATE_LIMITED", message, 429)
            recent[key] = now
            recent.move_to_end(key)
            while len(recent) > 1024:
                recent.popitem(last=False)

    def member(request, organization_id):
        actor = service.context(request, organization_id, write=True)
        service.run(actor, organization_id, lambda tx: tx.membership())
        return actor

    @router.post("/organizations/{organization_id}/location/address")
    def address(request: Request, organization_id: UUID, body: LocationQuery):
        actor = member(request, organization_id)
        throttle("address", actor, organization_id, "位置解析过于频繁，请稍后刷新")
        provider = service.weather_provider
        if provider is None or not provider.configured or not hasattr(provider, "get_address"):
            return result(request, {"state": "NOT_CONFIGURED",
                                    "reason_code": "LOCATION_PROVIDER_UNAVAILABLE"})
        latitude, longitude = rounded(body)
        value = provider.get_address(organization_id=organization_id, user_id=actor["user_id"],
                                     latitude=latitude, longitude=longitude)
        # 外部请求期间撤权或退出后，不将旧上下文结果交付给客户端。
        member(request, organization_id)
        return result(request, value)

    @router.post("/organizations/{organization_id}/location/weather")
    def weather(request: Request, organization_id: UUID, body: LocationQuery):
        actor = member(request, organization_id)
        throttle("weather", actor, organization_id, "天气刷新过于频繁，请稍后刷新")
        basis = {"location_basis": "CURRENT_LOCATION", "read_only": True}
        provider = service.weather_provider
        if provider is None or not provider.configured:
            return result(request, {"state": "NOT_CONFIGURED",
                                    "reason_code": "WEATHER_PROVIDER_NOT_CONFIGURED",
                                    "provider": None, "current": None, **basis})
        latitude, longitude = rounded(body)
        value = provider.get_current(organization_id=organization_id,
                                     station_id="user:" + str(actor["user_id"]),
                                     latitude=latitude, longitude=longitude, coordinate_system="GCJ02")
        # 同 address：外部请求结束后再核一次成员身份。
        member(request, organization_id)
        return result(request, {**value, **basis})
