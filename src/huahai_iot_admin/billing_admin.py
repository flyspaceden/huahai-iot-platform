"""AI 用量与模型成本（收费服务第一期，只平台超管）：8081 把请求原样转发给本机收费服务的管理接口。

- GET  /billing/models                      模型与当前单价 + 未登记模型
- PUT  /billing/models/{model_code}         登记 / 修改模型（带 tiers 或 unit_price 时新增一条即时生效的价格）
- GET  /billing/features                    功能清单 + 未登记功能
- PUT  /billing/features/{feature_code}     登记 / 修改功能（system 固定 IOT）
- GET  /billing/usage/summary               按日 × 公司 × 功能 × 模型 × 结果 × 谁出钱汇总
- GET  /billing/usage/records               用量明细（倒序分页）

第二期（AI 会员开通与额度，共用约定 E）：
- GET  /billing/settings · PUT /billing/settings/{key}             总开关等参数（改总开关必须写原因）
- GET  /billing/categories · PUT /billing/categories/{code}        计费类别（apply_now 同时改此刻有效的权益）
- GET  /billing/promotions · PUT /billing/promotions/{code}        优惠活动
- GET  /billing/tenants                     收费服务的公司列表 + 公司名 + 还没核定的塘/地块个数
- GET  /billing/tenants/{organization_id}   单家总览（权益、订单、赠送）
- GET  /billing/tenants/{organization_id}/objects            农事单元 × 核定结果，带建议类别
- PUT  /billing/tenants/{organization_id}/objects/{unit_id}  核定面积（单元须属于这家公司，名字取农事库）
- POST /billing/tenants/{organization_id}/quote              报价
- POST /billing/tenants/{organization_id}/orders             建单（confirm=true：平台代办，建完立刻确认）
- GET  /billing/orders · POST /billing/orders/{order_id}/confirm|cancel|refund
- POST /billing/grants · GET /billing/watchlist

回应数据就是收费服务对应接口的回应体（套现有 success 外壳）。路由无条件注册（nginx 路由表逐行对照）；
没配置收费服务 → 503。写接口要 CSRF + Idempotency-Key，转发时请求体里的 actor 一律换成当前后台用户编号
（页面带 actor / actor_kind 一律 422），actor_kind 固定 PLATFORM；要幂等编号的接口（建单、退款、赠送）
用“人 + 操作 + 对象 + Idempotency-Key”算出的固定编号当 command_id，重试只生效一次。
"""

from __future__ import annotations

import logging
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt

from huahai_billing.client import BillingError

from .insurer_admin import platform_write_helpers
from .metadata_repository import MetadataRepositoryError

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
_NOT_FOUND = (404, "BILLING_NOT_FOUND", "没有找到")
_FARM_UNCONFIGURED = (503, "BILLING_UNAVAILABLE", "农事数据未配置")
_CONFLICTS = {
    "BILLING_CONFLICT": "当前状态不允许这样操作，请刷新后再试",
    "BILLING_NOT_VERIFIED": "所选的塘或地块还没核定面积",
}
_ORDERS_QUERY = frozenset({"tenant_id", "status"})
_SETTING_KEY = Path(min_length=2, max_length=40, pattern=_FEATURE)
_CATEGORY_CODE = Path(min_length=2, max_length=40, pattern=_FEATURE)
_OBJECT_ID = r"^[A-Za-z0-9_-]{1,64}$"
_TIMESTAMP = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}([T ][0-9:.]{5,15}(Z|[+-][0-9]{2}(:?[0-9]{2})?)?)?$"
_LONG_TEXT = r"^[^\x00-\x1f\x7f]{1,200}$"
# 数字或数字字符串原样交给收费服务（它是取值范围的唯一裁判）；NaN / 无穷大一律 422。
_Number = (
    StrictInt
    | Annotated[StrictFloat, Field(allow_inf_nan=False)]
    | Annotated[str, Field(pattern=_DECIMAL)]
)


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


class SettingSaveRequest(_Body):
    value: Any
    reason: str | None = Field(default=None, min_length=1, max_length=200, pattern=_LONG_TEXT)


class CategorySaveRequest(_Body):
    name: str = Field(min_length=1, max_length=64, pattern=_NO_CONTROL)
    unit_size: _Number = Field(union_mode="left_to_right")
    unit_measure: Literal["MU", "SQM"]
    monthly_price_fen: StrictInt
    multiplier: _Number = Field(union_mode="left_to_right")
    weekly_points_per_unit: _Number | None = Field(default=None, union_mode="left_to_right")
    enabled: bool
    apply_now: bool | None = None
    expected_version: StrictInt


class PromotionSaveRequest(_Body):
    name: str = Field(min_length=1, max_length=64, pattern=_NO_CONTROL)
    discount_ratio: _Number = Field(union_mode="left_to_right")
    threshold_units: StrictInt | None = None
    starts_at: str | None = Field(default=None, pattern=_TIMESTAMP)
    ends_at: str | None = Field(default=None, pattern=_TIMESTAMP)
    enabled: bool
    expected_version: StrictInt


class ObjectSaveRequest(_Body):
    # display_name 不收：一律取农事库里这个单元的名字
    category_code: str = Field(pattern=_FEATURE)
    area_value: _Number = Field(union_mode="left_to_right")
    area_unit: Literal["MU", "SQM", "HA"]
    retired: bool | None = None
    reason: str = Field(min_length=1, max_length=200, pattern=_LONG_TEXT)
    expected_version: StrictInt


class QuoteRequest(_Body):
    kind: Literal["OPEN", "RENEW", "ADD_OBJECT", "ADDON"]
    cycle: Literal["MONTH", "YEAR"] | None = None
    object_ids: list[Annotated[str, Field(pattern=_OBJECT_ID)]] | None = Field(default=None, max_length=1000)
    addon_ratio: _Number | None = Field(default=None, union_mode="left_to_right")


class OrderCreateRequest(QuoteRequest):
    confirm: bool = False


class OrderConfirmRequest(_Body):
    paid_fen: StrictInt | None = None
    reason: str | None = Field(default=None, min_length=1, max_length=200, pattern=_LONG_TEXT)


class OrderCancelRequest(_Body):
    reason: str | None = Field(default=None, min_length=1, max_length=200, pattern=_LONG_TEXT)


class OrderRefundRequest(_Body):
    amount_fen: StrictInt
    ends_at: str | None = Field(default=None, pattern=_TIMESTAMP)
    drop_object_ids: list[Annotated[str, Field(pattern=_OBJECT_ID)]] | None = Field(
        default=None, max_length=1000
    )
    reason: str = Field(min_length=1, max_length=200, pattern=_LONG_TEXT)


class GrantRequest(_Body):
    scope: Literal["TENANT", "ALL_ACTIVE"]
    tenant_id: str | None = Field(default=None, pattern=_TENANT)
    kind: Literal["OBJECT_DAYS", "WEEK_POINTS", "WEEK_RATIO", "EXTEND_DAYS", "RESET"]
    object_ids: list[Annotated[str, Field(pattern=_OBJECT_ID)]] | None = Field(default=None, max_length=1000)
    days: StrictInt | None = None
    points: _Number | None = Field(default=None, union_mode="left_to_right")
    ratio: _Number | None = Field(default=None, union_mode="left_to_right")
    campaign: str = Field(min_length=1, max_length=64, pattern=_NO_CONTROL)
    reason: str = Field(min_length=1, max_length=200, pattern=_LONG_TEXT)


def _suggested_category(unit: dict[str, Any]) -> str | None:
    if unit.get("unit_type") != "POND":
        return None
    return "KOI" if unit.get("business_type") == "KOI" else "FISH"


def install_billing_routes(
    app, *, billing_client, clock, authenticated_dependency, write_dependency, success, api_error,
    record_event, repository=None, list_company_units=None,
) -> None:
    """list_company_units(organization_id) -> 这家公司的全部生产单元（billing_units.list_company_units
    绑好连接后的样子）；没有农事库时为 None，核定相关接口回 503。repository 用来取公司名。"""
    require_platform, idempotency_key, command_value = platform_write_helpers(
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
            if exc.status == 404:
                raise api_error(*_NOT_FOUND) from None
            if exc.status == 409:
                code = exc.code if exc.code in _CONFLICTS else "BILLING_CONFLICT"
                raise api_error(409, code, _CONFLICTS[code]) from None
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

    # ---- 第二期：AI 会员开通与额度（共用约定 E）----

    _ORG = Path(description="公司编号")

    def write_body(payload: BaseModel, principal, **extra: Any) -> dict[str, Any]:
        # 页面只能给 schema 里有的字段；actor / actor_kind / command_id 一律由后台填
        body = payload.model_dump(exclude_unset=True)
        body.update(extra)
        body["actor"] = actor(principal)
        return body

    def command_id(request: Request, principal, route_key: str, target: str) -> str:
        # 同一人、同一操作与对象、同一 Idempotency-Key → 同一个编号；收费服务据此只生效一次
        return command_value(request, principal, route_key, target)["command_id"]

    def saved(request: Request, principal, action: str, reason_code: str, target: str, value):
        record_event(
            request, action=action, result="SUCCESS", reason_code=reason_code,
            actor_hint=principal.user.user_id, target_hint=target,
        )
        return success(request, value)

    def company_units(organization_id: str) -> list[dict[str, Any]]:
        if list_company_units is None:
            raise api_error(*_FARM_UNCONFIGURED)
        try:
            return list_company_units(organization_id)
        except Exception as exc:  # noqa: BLE001 - 不透出库内信息
            logger.warning("billing company units read failed: %s", type(exc).__name__)
            raise api_error(503, "BILLING_UNAVAILABLE", "农事数据暂时不可用，请稍后再试") from None

    def organizations() -> dict[str, Any]:
        if repository is None:
            return {}
        try:
            return {str(item.organization_id): item for item in repository.list_organizations()}
        except MetadataRepositoryError as exc:
            raise api_error(exc.status_code, exc.reason_code, exc.message) from exc

    def unverified_count(units: list[dict[str, Any]], objects: list[dict[str, Any]]) -> int:
        # 核定过（VERIFIED）或平台已判停用（RETIRED）的都算处理过，不再算“还没核定”
        handled = {
            str(item.get("object_id")) for item in objects if item.get("status") in ("VERIFIED", "RETIRED")
        }
        return sum(
            1 for unit in units
            if unit.get("status") == "ACTIVE" and unit.get("unit_type") in ("POND", "FIELD")
            and str(unit.get("unit_id")) not in handled
        )

    def order_id_of(order: Any) -> str:
        # 收费服务回的订单必须带合法编号，否则按“暂时不可用”处理，不让页面拿到 500
        try:
            return str(UUID(str(order["order_id"])))
        except (TypeError, KeyError, ValueError):
            logger.warning("billing order response without valid order_id")
            raise api_error(*_UNAVAILABLE) from None

    @app.get(f"{PREFIX}/billing/settings")
    def billing_settings(request: Request, principal=authenticated_dependency):
        require_platform(request, principal, "billing.setting.read")
        return success(request, forward("GET", "/v1/admin/settings"))

    @app.put(f"{PREFIX}/billing/settings/{{key}}")
    def billing_setting_save(
        request: Request, payload: SettingSaveRequest, key: str = _SETTING_KEY, principal=write_dependency,
    ):
        require_platform(request, principal, "billing.setting.save")
        idempotency_key(request)
        value = forward("PUT", f"/v1/admin/settings/{key}", body=write_body(payload, principal))
        return saved(request, principal, "billing.setting.save", "BILLING_SETTING_SAVED", key, value)

    @app.get(f"{PREFIX}/billing/categories")
    def billing_categories(request: Request, principal=authenticated_dependency):
        require_platform(request, principal, "billing.category.read")
        return success(request, forward("GET", "/v1/admin/categories"))

    @app.put(f"{PREFIX}/billing/categories/{{code}}")
    def billing_category_save(
        request: Request, payload: CategorySaveRequest, code: str = _CATEGORY_CODE,
        principal=write_dependency,
    ):
        require_platform(request, principal, "billing.category.save")
        idempotency_key(request)
        value = forward("PUT", f"/v1/admin/categories/{code}", body=write_body(payload, principal))
        return saved(request, principal, "billing.category.save", "BILLING_CATEGORY_SAVED", code, value)

    @app.get(f"{PREFIX}/billing/promotions")
    def billing_promotions(request: Request, principal=authenticated_dependency):
        require_platform(request, principal, "billing.promotion.read")
        return success(request, forward("GET", "/v1/admin/promotions"))

    @app.put(f"{PREFIX}/billing/promotions/{{code}}")
    def billing_promotion_save(
        request: Request, payload: PromotionSaveRequest, code: str = _CATEGORY_CODE,
        principal=write_dependency,
    ):
        require_platform(request, principal, "billing.promotion.save")
        idempotency_key(request)
        value = forward("PUT", f"/v1/admin/promotions/{code}", body=write_body(payload, principal))
        return saved(request, principal, "billing.promotion.save", "BILLING_PROMOTION_SAVED", code, value)

    @app.get(f"{PREFIX}/billing/tenants")
    def billing_tenants(request: Request, principal=authenticated_dependency):
        require_platform(request, principal, "billing.tenant.read")
        rows = {str(item["tenant_id"]): item for item in forward("GET", "/v1/admin/tenants").get("items", [])}
        names = organizations()
        items = []
        # 收费服务还不认识的公司也列出来（状态 NONE），平台才能给它核定面积、开通
        for tenant_id in sorted(set(rows) | set(names)):
            organization = names.get(tenant_id)
            row = rows.get(tenant_id) or {
                "tenant_id": tenant_id, "status": "NONE", "expires_at": None, "entitled_objects": 0,
                "verified_objects": 0, "percent": None, "pending_orders": [], "unverified_hint": False,
            }
            count = None
            if list_company_units is not None and organization is not None:
                # 一家读不出来（农事库或收费服务出错）只让这一家的个数为空，不连累整张列表
                try:
                    objects = (
                        forward("GET", f"/v1/admin/tenants/{tenant_id}/objects").get("items", [])
                        if tenant_id in rows else []
                    )
                    count = unverified_count(company_units(tenant_id), objects)
                except Exception as exc:  # noqa: BLE001 - 已在 forward / company_units 里记过日志
                    logger.warning("billing tenant row degraded: %s", type(exc).__name__)
                    count = None
            items.append({
                **row,
                "organization_name": organization.name if organization is not None else None,
                "business_type": organization.business_type if organization is not None else None,
                "unverified_count": count,
            })
        return success(request, {"items": items})

    @app.get(f"{PREFIX}/billing/tenants/{{organization_id}}")
    def billing_tenant(request: Request, organization_id: UUID = _ORG, principal=authenticated_dependency):
        require_platform(request, principal, "billing.tenant.read")
        tenant_id = str(organization_id)
        value = forward("GET", f"/v1/admin/tenants/{tenant_id}")
        organization = organizations().get(tenant_id)
        return success(request, {
            **value,
            "organization_name": organization.name if organization is not None else None,
            "business_type": organization.business_type if organization is not None else None,
        })

    @app.get(f"{PREFIX}/billing/tenants/{{organization_id}}/objects")
    def billing_tenant_objects(
        request: Request, organization_id: UUID = _ORG, principal=authenticated_dependency,
    ):
        require_platform(request, principal, "billing.object.read")
        tenant_id = str(organization_id)
        units = company_units(tenant_id)
        objects = {
            str(item["object_id"]): item
            for item in forward("GET", f"/v1/admin/tenants/{tenant_id}/objects").get("items", [])
        }
        items = [
            {**unit, "suggested_category": _suggested_category(unit),
             "billing": objects.pop(str(unit["unit_id"]), None)}
            for unit in units
        ]
        # 收费服务里有、农事库里已经没有的对象（单元被删）：单独列出，不丢
        return success(request, {"items": items, "unmatched": list(objects.values())})

    @app.put(f"{PREFIX}/billing/tenants/{{organization_id}}/objects/{{unit_id}}")
    def billing_tenant_object_save(
        request: Request, payload: ObjectSaveRequest, organization_id: UUID = _ORG,
        unit_id: str = Path(pattern=_OBJECT_ID), principal=write_dependency,
    ):
        require_platform(request, principal, "billing.object.save")
        idempotency_key(request)
        tenant_id = str(organization_id)
        unit_id = unit_id.lower()  # 农事库的单元编号是小写 UUID 文本
        unit = next((item for item in company_units(tenant_id) if str(item["unit_id"]) == unit_id), None)
        if unit is None:
            raise api_error(*_NOT_FOUND)
        body = write_body(payload, principal, display_name=str(unit["name"])[:64])
        value = forward("PUT", f"/v1/admin/tenants/{tenant_id}/objects/{unit_id}", body=body)
        return saved(request, principal, "billing.object.save", "BILLING_OBJECT_SAVED",
                     f"{tenant_id}/{unit_id}", value)

    @app.post(f"{PREFIX}/billing/tenants/{{organization_id}}/quote")
    def billing_tenant_quote(
        request: Request, payload: QuoteRequest, organization_id: UUID = _ORG, principal=write_dependency,
    ):
        require_platform(request, principal, "billing.order.quote")
        body = payload.model_dump(exclude_unset=True)
        return success(request, forward("POST", f"/v1/admin/tenants/{organization_id}/quote", body=body))

    @app.post(f"{PREFIX}/billing/tenants/{{organization_id}}/orders")
    def billing_tenant_order_create(
        request: Request, payload: OrderCreateRequest, organization_id: UUID = _ORG,
        principal=write_dependency,
    ):
        require_platform(request, principal, "billing.order.create")
        tenant_id = str(organization_id)
        confirm = payload.confirm
        body = write_body(
            payload, principal, actor_kind="PLATFORM",
            command_id=command_id(request, principal, "billing.order.create", tenant_id),
        )
        body.pop("confirm", None)
        order = forward("POST", f"/v1/admin/tenants/{tenant_id}/orders", body=body)
        order_id = order_id_of(order)
        record_event(
            request, action="billing.order.create", result="SUCCESS", reason_code="BILLING_ORDER_CREATED",
            actor_hint=principal.user.user_id, target_hint=f"{tenant_id}/{order_id}",
        )
        if confirm:
            # 平台代办：建完立刻确认（按应付全额到账）；重试时收费服务对已生效的订单原样返回
            order = forward("POST", f"/v1/admin/orders/{order_id}/confirm", body={"actor": actor(principal)})
            record_event(
                request, action="billing.order.confirm", result="SUCCESS",
                reason_code="BILLING_ORDER_CONFIRMED",
                actor_hint=principal.user.user_id, target_hint=order_id,
            )
        return success(request, order)

    @app.get(f"{PREFIX}/billing/orders")
    def billing_orders(
        request: Request,
        tenant_id: str | None = Query(default=None, pattern=_TENANT),
        status: Literal["PENDING", "ACTIVE", "CANCELLED", "REFUNDED", "PARTIALLY_REFUNDED"] | None = None,
        principal=authenticated_dependency,
    ):
        require_platform(request, principal, "billing.order.read")
        only_known_query(request, _ORDERS_QUERY)
        query = usage_query(tenant_id=tenant_id, status=status)
        return success(request, forward("GET", "/v1/admin/orders", query=query))

    @app.post(f"{PREFIX}/billing/orders/{{order_id}}/confirm")
    def billing_order_confirm(
        request: Request, payload: OrderConfirmRequest, order_id: UUID, principal=write_dependency,
    ):
        require_platform(request, principal, "billing.order.confirm")
        idempotency_key(request)
        value = forward("POST", f"/v1/admin/orders/{order_id}/confirm", body=write_body(payload, principal))
        return saved(request, principal, "billing.order.confirm", "BILLING_ORDER_CONFIRMED",
                     str(order_id), value)

    @app.post(f"{PREFIX}/billing/orders/{{order_id}}/cancel")
    def billing_order_cancel(
        request: Request, payload: OrderCancelRequest, order_id: UUID, principal=write_dependency,
    ):
        require_platform(request, principal, "billing.order.cancel")
        idempotency_key(request)
        body = write_body(payload, principal, actor_kind="PLATFORM")
        value = forward("POST", f"/v1/admin/orders/{order_id}/cancel", body=body)
        return saved(request, principal, "billing.order.cancel", "BILLING_ORDER_CANCELLED",
                     str(order_id), value)

    @app.post(f"{PREFIX}/billing/orders/{{order_id}}/refund")
    def billing_order_refund(
        request: Request, payload: OrderRefundRequest, order_id: UUID, principal=write_dependency,
    ):
        require_platform(request, principal, "billing.order.refund")
        body = write_body(
            payload, principal,
            command_id=command_id(request, principal, "billing.order.refund", str(order_id)),
        )
        value = forward("POST", f"/v1/admin/orders/{order_id}/refund", body=body)
        return saved(request, principal, "billing.order.refund", "BILLING_ORDER_REFUNDED",
                     str(order_id), value)

    @app.post(f"{PREFIX}/billing/grants")
    def billing_grant(request: Request, payload: GrantRequest, principal=write_dependency):
        require_platform(request, principal, "billing.grant.create")
        target = payload.tenant_id or payload.scope
        body = write_body(
            payload, principal, command_id=command_id(request, principal, "billing.grant.create", target),
        )
        value = forward("POST", "/v1/admin/grants", body=body)
        return saved(request, principal, "billing.grant.create", "BILLING_GRANT_CREATED", target, value)

    @app.get(f"{PREFIX}/billing/watchlist")
    def billing_watchlist(
        request: Request, days: int | None = Query(default=None, ge=1, le=92),
        principal=authenticated_dependency,
    ):
        require_platform(request, principal, "billing.watchlist.read")
        only_known_query(request, frozenset({"days"}))
        return success(request, forward("GET", "/v1/admin/watchlist", query=usage_query(days=days)))
