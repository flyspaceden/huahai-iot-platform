"""AI 用量与模型成本（收费服务第一期，只平台超管）：8081 把请求原样转发给本机收费服务的管理接口。

- GET  /billing/models                      模型与当前单价 + 未登记模型
- PUT  /billing/models/{model_code}         登记 / 修改模型（带 tiers 或 unit_price 时新增一条即时生效的价格）
- GET  /billing/features                    功能清单 + 未登记功能
- PUT  /billing/features/{feature_code}     登记 / 修改功能（system 固定 IOT）
- GET  /billing/usage/summary               按日 × 公司 × 功能 × 模型 × 结果 × 谁出钱汇总
- GET  /billing/usage/records               用量明细（倒序分页）

回应数据就是收费服务对应接口的回应体（套现有 success 外壳）。路由无条件注册（nginx 路由表逐行对照）；
没配置收费服务 → 503。两个 PUT 要 CSRF + Idempotency-Key，转发时请求体里的 actor 一律换成当前后台用户编号。
"""

from __future__ import annotations

import logging
from typing import Annotated, Any, Literal

from fastapi import Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt

from huahai_billing.client import BillingError

from .insurer_admin import platform_write_helpers

logger = logging.getLogger(__name__)

PREFIX = "/api/iot/admin/v1"
SYSTEM = "IOT"
_CODE = r"^[A-Za-z0-9_.:-]{1,128}$"
_FEATURE = r"^[A-Z][A-Z0-9_]{1,39}$"
_TENANT = r"^[A-Za-z0-9_-]{1,64}$"
_DATE = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"
_DECIMAL = r"^[0-9]{1,9}(\.[0-9]{1,6})?$"
_NO_CONTROL = r"^[^\x00-\x1f\x7f]{1,64}$"
_MODEL_CODE = Path(min_length=1, max_length=128, pattern=_CODE)
_FEATURE_CODE = Path(min_length=2, max_length=40, pattern=_FEATURE)
_SUMMARY_QUERY = frozenset({"from", "to", "tenant_id", "feature", "model"})
_RECORDS_QUERY = _SUMMARY_QUERY | {"limit", "before"}

_UNCONFIGURED = (503, "BILLING_UNAVAILABLE", "收费服务未配置")
_UNAVAILABLE = (503, "BILLING_UNAVAILABLE", "收费服务暂时不可用，请稍后再试")
_INVALID = (422, "BILLING_REQUEST_INVALID", "填写的内容不符合要求")


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ModelSaveRequest(_Body):
    provider: str = Field(pattern=r"^[a-z0-9][a-z0-9_.-]{0,31}$")
    meter_kind: Literal["TOKEN", "CALL", "IMAGE", "SECOND"]
    display_name: str = Field(min_length=1, max_length=64, pattern=_NO_CONTROL)
    # 分档原样交给收费服务（它是单价规则的唯一裁判）；这里只限个数。
    tiers: list[dict[str, Any]] | None = Field(default=None, min_length=1, max_length=20)
    unit_price: str | None = Field(default=None, pattern=_DECIMAL)


class FeatureSaveRequest(_Body):
    name: str = Field(min_length=1, max_length=64, pattern=_NO_CONTROL)
    payer: Literal["TENANT", "PLATFORM"]
    # 倍率本期只存不算；数字或数字字符串原样交给收费服务。NaN / 无穷大一律 422。
    multiplier: StrictInt | Annotated[StrictFloat, Field(allow_inf_nan=False)] | Annotated[
        str, Field(pattern=_DECIMAL)
    ] = Field(union_mode="left_to_right")


def install_billing_routes(
    app, *, billing_client, clock, authenticated_dependency, write_dependency, success, api_error,
    record_event,
) -> None:
    require_platform, idempotency_key, _command_value = platform_write_helpers(
        clock=clock, api_error=api_error, record_event=record_event
    )

    def forward(method: str, path: str, *, query: dict[str, str] | None = None, body: dict | None = None):
        if billing_client is None:
            raise api_error(*_UNCONFIGURED)
        try:
            return billing_client.admin(method, path, query=query, body=body)
        except BillingError as exc:
            if exc.status == 422:
                raise api_error(*_INVALID) from None
            # 401/403/503 等一律按“暂时不可用”给页面，不透出收费服务的内部原因。
            logger.warning("billing admin %s %s failed: %s %s", method, path, exc.status, exc.code)
            raise api_error(*_UNAVAILABLE) from None

    def only_known_query(request: Request, allowed: frozenset[str]) -> None:
        keys = [key for key, _value in request.query_params.multi_items()]
        if len(keys) != len(set(keys)) or not set(keys) <= allowed:
            raise api_error(422, "VALIDATION_FAILED", "查询条件不完整或格式不对")

    def usage_query(**values: Any) -> dict[str, str]:
        return {key: str(value) for key, value in values.items() if value is not None}

    def actor(principal) -> str:
        return str(principal.user.user_id)

    @app.get(f"{PREFIX}/billing/models")
    def billing_models(request: Request, principal=authenticated_dependency):
        require_platform(request, principal, "billing.model.read")
        return success(request, forward("GET", "/v1/admin/models"))

    @app.put(f"{PREFIX}/billing/models/{{model_code}}")
    def billing_model_save(
        request: Request, payload: ModelSaveRequest, model_code: str = _MODEL_CODE,
        principal=write_dependency,
    ):
        require_platform(request, principal, "billing.model.save")
        idempotency_key(request)
        fields = payload.model_dump(exclude_unset=True)
        body = {key: value for key, value in fields.items() if value is not None}
        body["actor"] = actor(principal)
        value = forward("PUT", f"/v1/admin/models/{model_code}", body=body)
        record_event(
            request, action="billing.model.save", result="SUCCESS", reason_code="BILLING_MODEL_SAVED",
            actor_hint=principal.user.user_id, target_hint=model_code,
        )
        return success(request, value)

    @app.get(f"{PREFIX}/billing/features")
    def billing_features(request: Request, principal=authenticated_dependency):
        require_platform(request, principal, "billing.feature.read")
        return success(request, forward("GET", "/v1/admin/features"))

    @app.put(f"{PREFIX}/billing/features/{{feature_code}}")
    def billing_feature_save(
        request: Request, payload: FeatureSaveRequest, feature_code: str = _FEATURE_CODE,
        principal=write_dependency,
    ):
        require_platform(request, principal, "billing.feature.save")
        idempotency_key(request)
        body = {
            "name": payload.name,
            "payer": payload.payer,
            "multiplier": payload.multiplier,
            "actor": actor(principal),
        }
        value = forward("PUT", f"/v1/admin/features/{SYSTEM}/{feature_code}", body=body)
        record_event(
            request, action="billing.feature.save", result="SUCCESS", reason_code="BILLING_FEATURE_SAVED",
            actor_hint=principal.user.user_id, target_hint=f"{SYSTEM}/{feature_code}",
        )
        return success(request, value)

    @app.get(f"{PREFIX}/billing/usage/summary")
    def billing_usage_summary(
        request: Request,
        date_from: str = Query(alias="from", pattern=_DATE),
        date_to: str = Query(alias="to", pattern=_DATE),
        tenant_id: str | None = Query(default=None, pattern=_TENANT),
        feature: str | None = Query(default=None, pattern=_FEATURE),
        model: str | None = Query(default=None, pattern=_CODE),
        principal=authenticated_dependency,
    ):
        require_platform(request, principal, "billing.usage.read")
        only_known_query(request, _SUMMARY_QUERY)
        query = usage_query(**{"from": date_from, "to": date_to, "tenant_id": tenant_id,
                               "feature": feature, "model": model})
        return success(request, forward("GET", "/v1/admin/usage/summary", query=query))

    @app.get(f"{PREFIX}/billing/usage/records")
    def billing_usage_records(
        request: Request,
        date_from: str = Query(alias="from", pattern=_DATE),
        date_to: str = Query(alias="to", pattern=_DATE),
        tenant_id: str | None = Query(default=None, pattern=_TENANT),
        feature: str | None = Query(default=None, pattern=_FEATURE),
        model: str | None = Query(default=None, pattern=_CODE),
        limit: int | None = Query(default=None, ge=1, le=200),
        before: str | None = Query(default=None, pattern=r"^[0-9A-Za-z:.+ -]{1,64}$"),
        principal=authenticated_dependency,
    ):
        require_platform(request, principal, "billing.usage.read")
        only_known_query(request, _RECORDS_QUERY)
        query = usage_query(**{"from": date_from, "to": date_to, "tenant_id": tenant_id, "feature": feature,
                               "model": model, "limit": limit, "before": before})
        return success(request, forward("GET", "/v1/admin/usage/records", query=query))
