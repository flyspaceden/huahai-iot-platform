"""保险公司查看接口 /insurer/…：路由骨架与请求上下文。

各类数据的模块（insurer_monitor / insurer_alerts / insurer_insight / insurer_records / insurer_media /
insurer_home，以及第 3、4 期的 insurer_screen / insurer_channels）各有一个 install(router, ctx)，由这里依次调用。
各模块取身份、开查看事务一律经 ctx.who / ctx.unit / ctx.companies，不直接调 insurer_access.identity / view /
view_by_company（第 3 期的平台预览只改这三个方法的内部）。
保险公司的人只有身份级会话，一律不走 api.py 的 run(request, org, …)；拿不到一律 404。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from . import insurer_access
from .repository import fail


@dataclass(frozen=True)
class Ctx:
    service: Any
    result: Callable
    signing_key: bytes

    def _actor(self, request):
        actor = self.service.context(request)
        expected_actor = request.headers.get("x-farm-expected-actor")
        if expected_actor is not None and expected_actor != str(actor["user_id"]):
            fail("SCOPE_FORBIDDEN", "当前登录账号已变化，请切回原账号核对操作", 403)
        return actor

    def who(self, request) -> tuple[dict, dict, list[dict]]:
        """(actor, 保险身份, 此刻可见单元)；不是保险人员 → 404。"""
        actor = self._actor(request)
        found = insurer_access._lookup(self.service, actor)
        if not found["insurer"]:
            fail()
        return actor, found["insurer"], found["units"]

    def unit(self, request, unit_id, category, operation, **kw):
        """取身份 → insurer_access.view → 包成 {data: …} 响应。kw 同 view（also / widen / page）。"""
        actor = self._actor(request)
        return self.result(
            request, insurer_access.view(self.service, actor, str(unit_id), category, operation, **kw)
        )

    def companies(self, request, category, operation) -> list:
        """取身份 → insurer_access.view_by_company；不是保险人员返回 []。"""
        actor = self._actor(request)
        return insurer_access.view_by_company(self.service, actor, category, operation)

    def page(self, request, default_limit):
        """从查询参数取 (signing_key, cursor, limit, {})，给 view(page=…) 用。"""
        query = request.query_params
        return (self.signing_key, query.get("cursor"), query.get("limit") or default_limit, {})

    def pond_only(self, tx) -> bool:
        """只有塘口有读数、设备、预警、AI、养殖记录、报告和检测资料。"""
        return tx.insurer_unit["unit_type"] == "POND"


def install(router, *, service, result, signing_key) -> None:
    from . import (
        insurer_alerts,
        insurer_channels,
        insurer_home,
        insurer_insight,
        insurer_media,
        insurer_monitor,
        insurer_records,
        insurer_screen,
    )

    ctx = Ctx(service=service, result=result, signing_key=signing_key)
    for module in (
        insurer_monitor,
        insurer_alerts,
        insurer_insight,
        insurer_records,
        insurer_media,
        insurer_home,
        insurer_screen,
        insurer_channels,
    ):
        module.install(router, ctx)
