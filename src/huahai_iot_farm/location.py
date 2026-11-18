"""手机当前位置只读解析，不修改基地档案或留存位置历史。"""
from collections import OrderedDict
from threading import Lock
from time import monotonic
from uuid import UUID

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field

from .repository import fail


class LocationQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False, strict=True)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False, strict=True)


def install_location_routes(router, service, result):
    recent, lock = OrderedDict(), Lock()

    @router.post("/organizations/{organization_id}/location/address")
    def address(request: Request, organization_id: UUID, body: LocationQuery):
        actor = service.context(request, organization_id, write=True)
        service.run(actor, organization_id, lambda tx: tx.membership())
        key, now = (str(actor["user_id"]), str(organization_id)), monotonic()
        with lock:
            if now - recent.get(key, -60) < 10:
                fail("LOCATION_RATE_LIMITED", "位置解析过于频繁，请稍后刷新", 429)
            recent[key] = now
            recent.move_to_end(key)
            while len(recent) > 1024:
                recent.popitem(last=False)
        provider = service.weather_provider
        if provider is None or not provider.configured or not hasattr(provider, "get_address"):
            return result(request, {"state": "NOT_CONFIGURED", "reason_code": "LOCATION_PROVIDER_UNAVAILABLE"})
        value = provider.get_address(organization_id=organization_id, user_id=actor["user_id"],
                                     latitude=body.latitude, longitude=body.longitude)
        # 外部请求期间撤权或退出后，不将旧上下文结果交付给客户端。
        current = service.context(request, organization_id, write=True)
        service.run(current, organization_id, lambda tx: tx.membership())
        return result(request, value)
