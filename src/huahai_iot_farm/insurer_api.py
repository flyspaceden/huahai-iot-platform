"""保险公司查看接口 /insurer/…：路由骨架与请求上下文。

各类数据的模块（insurer_monitor / insurer_alerts / insurer_insight / insurer_records / insurer_media /
insurer_home，以及第 3、4 期的 insurer_screen / insurer_channels）各有一个 install(router, ctx)，由这里依次调用
（AI 报告第 1 期加了 insurer_ai_reports；大屏看相机照片加了 insurer_cameras）。
各模块取身份、开查看事务一律经 ctx.who / ctx.unit / ctx.companies，不直接调 insurer_access.identity / view /
view_by_company（第 3 期的平台预览只改这三个方法的内部）。
平台预览：全部 /insurer/… 接口都认查询参数 as_insurer=<保险公司编号>，只有平台超管（电脑会话）能用，
看到的按这家保险公司此刻的授权算；别人带这个参数一律 404。
保险公司的人只有身份级会话，一律不走 api.py 的 run(request, org, …)；拿不到一律 404。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from . import insurer_access
from .repository import fail

# 各类单元开哪几类数据（数据约定 C）。PROFILE、PHOTOS、WEATHER 对所有单元一直可用，不进这张表；
# 不在表里的单元类型（COOP / OTHER）这几类一律不可用。小程序和保险大屏各有一份同样内容的表。
UNIT_CATEGORIES: dict[str, frozenset[str]] = {
    "POND": frozenset({"READINGS", "DEVICES", "ALERTS", "AI", "RECORDS", "DOCUMENTS"}),
    # 地块的“预警”是土壤预警和所在基地的天气预警，“养殖记录”是种植记录（第 4 期）
    # CAMERA（摄像头照片，迁移 148）只有地块有
    "FIELD": frozenset({"READINGS", "DEVICES", "DOCUMENTS", "ALERTS", "RECORDS", "CAMERA"}),
}


def unit_supports(unit_type, category: str) -> bool:
    return category in UNIT_CATEGORIES.get(unit_type, frozenset())


# who / unit / companies 的 as_insurer 默认从查询参数取
_FROM_QUERY = object()


@dataclass(frozen=True)
class Ctx:
    service: Any
    result: Callable
    signing_key: bytes

    def _actor(self, request, write=False):
        """write=True（POST / PATCH / DELETE 路由）：电脑会话由后台认证核 Origin 和 CSRF；小程序会话不受影响。"""
        actor = self.service.context(request, write=write)
        expected_actor = request.headers.get("x-farm-expected-actor")
        if expected_actor is not None and expected_actor != str(actor["user_id"]):
            fail("SCOPE_FORBIDDEN", "当前登录账号已变化，请切回原账号核对操作", 403)
        return actor

    def preview(self, request, as_insurer=_FROM_QUERY):
        """平台预览的保险公司编号：默认取查询参数 as_insurer（没有为 None）；给了就用给的（文件凭据里记的）。
        有值但不是合法编号 → 404。是不是平台超管由 insurer_access.resolve 判。"""
        value = request.query_params.get("as_insurer") if as_insurer is _FROM_QUERY else as_insurer
        if value is None:
            return None
        try:
            return str(UUID(str(value)))
        except ValueError:
            fail()

    def who(self, request, *, as_insurer=_FROM_QUERY, write=False) -> tuple[dict, dict, list[dict]]:
        """(actor, 保险身份, 此刻可见单元)；不是保险人员（预览时：不是平台超管或保险公司不存在）→ 404。
        写路由传 write=True（见 _actor）。"""
        actor = self._actor(request, write)
        insurer, units = insurer_access.resolve(self.service, actor, self.preview(request, as_insurer))
        if not insurer:
            fail()
        return actor, insurer, units

    def unit(self, request, unit_id, category, operation, *, as_insurer=_FROM_QUERY, **kw):
        """取身份 → insurer_access.view → 包成 {data: …} 响应。kw 同 view（also / widen / page）。"""
        actor = self._actor(request)
        previewing = self.preview(request, as_insurer)
        return self.result(
            request,
            insurer_access.view(
                self.service, actor, str(unit_id), category, operation, as_insurer=previewing, **kw
            ),
        )

    def companies(self, request, category, operation, *, as_insurer=_FROM_QUERY) -> list:
        """取身份 → insurer_access.view_by_company；不是保险人员返回 []。"""
        actor = self._actor(request)
        return insurer_access.view_by_company(
            self.service, actor, category, operation, as_insurer=self.preview(request, as_insurer)
        )

    def page(self, request, default_limit):
        """从查询参数取 (signing_key, cursor, limit, {})，给 view(page=…) 用。"""
        query = request.query_params
        return (self.signing_key, query.get("cursor"), query.get("limit") or default_limit, {})

    def supports(self, tx, category: str) -> bool:
        """这口塘（这块地）的单元类型有没有 category 这一类数据（见 UNIT_CATEGORIES）。"""
        return unit_supports(tx.insurer_unit.get("unit_type"), category)


def install(router, *, service, result, signing_key) -> None:
    from . import (
        insurer_ai_reports,
        insurer_alerts,
        insurer_cameras,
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
        insurer_ai_reports,
        insurer_cameras,
    ):
        module.install(router, ctx)
