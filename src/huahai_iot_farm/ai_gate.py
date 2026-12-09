"""用户点“拍照识别 / 品相评分”时先问收费服务能不能用（AI 会员预查）。

被拒回 HTTP 402（不用 403：小程序把公司接口的 403 当成授权失效）。
收费服务没配置、连不上、超时、回了认不出的原因一律放行，与计量“故障即放行”的约定一致。
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import TYPE_CHECKING

from huahai_billing.client import BillingError

from .repository import FarmError

if TYPE_CHECKING:
    from huahai_billing.client import BillingClient

logger = logging.getLogger(__name__)

CHECK_TIMEOUT = 1.5

_NOT_ENTITLED_POND = "这口塘还没开通 AI 会员"
_NOT_ENTITLED_COMPANY = "公司还没开通 AI 会员"
_NOT_ENTITLED_PLOT = "这个地块还没开通 AI 会员"
_EXPIRED = ("AI_EXPIRED", "AI 会员已到期")
_QUOTA = ("AI_QUOTA_EXHAUSTED", "本周 AI 额度已用完，周一 0 点重置")

# 收费服务管理接口的错误：这几种原样带出原因码和状态，其余一律“暂时不可用”
_ADMIN_PASSTHROUGH = {
    404: "没有找到对应的记录",
    409: "状态已变化，请刷新后再试",
    422: "提交的内容不完整或格式不对",
}


class AiGate:
    def __init__(self, client: BillingClient | None) -> None:
        self._client = client

    def require(
        self,
        feature: str,
        tenant_id: str,
        object_ids: Sequence[str] = (),
        *,
        unit_type: str | None = None,
    ) -> None:
        """不能用时抛 FarmError(…, 402)；能用、没配置、连不上都直接返回。

        unit_type：调用方手上已有对象的生产单元类型时传入，'FIELD' 时提示语说“地块”。"""
        if self._client is None:
            return
        ids = [str(value) for value in object_ids]
        decision = self._client.check(
            feature=feature, tenant_id=str(tenant_id), object_ids=ids, timeout=CHECK_TIMEOUT
        )
        if decision.allowed:
            return
        if decision.reason == "NOT_ENTITLED":
            if not ids:
                message = _NOT_ENTITLED_COMPANY
            elif unit_type == "FIELD":
                message = _NOT_ENTITLED_PLOT
            else:
                message = _NOT_ENTITLED_POND
            raise FarmError("AI_NOT_ENTITLED", message, 402)
        if decision.reason == "EXPIRED":
            raise FarmError(*_EXPIRED, 402)
        if decision.reason == "QUOTA_EXHAUSTED":
            raise FarmError(*_QUOTA, 402)
        # 认不出的原因按协议不一致处理：放行并留痕，不把用户挡在门外
        logger.warning("billing check denied with unknown reason=%s; allowing", decision.reason)

    @property
    def configured(self) -> bool:
        """是否接了收费服务（没接时各处按第一期行为走）。"""
        return self._client is not None

    def quota(self, tenant_id: str) -> dict | None:
        if self._client is None:
            return None
        return self._client.quota(str(tenant_id), timeout=CHECK_TIMEOUT)

    def admin(self, method: str, path: str, *, query=None, body=None) -> dict:
        if self._client is None:
            raise FarmError("BILLING_UNAVAILABLE", "收费服务暂时不可用", 503)
        try:
            return self._client.admin(method, path, query=query, body=body)
        except BillingError as exc:
            message = _ADMIN_PASSTHROUGH.get(exc.status)
            if message is not None:
                raise FarmError(exc.code, message, exc.status) from None
            logger.warning("billing admin %s %s failed: %s %s", method, path, exc.status, exc.code)
            raise FarmError("BILLING_UNAVAILABLE", "收费服务暂时不可用", 503) from None
