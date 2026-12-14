"""收费服务进程（只听 127.0.0.1:8096）。

启动：uvicorn huahai_billing.app:create_billing_app --factory --host 127.0.0.1 --port 8096 --no-access-log
令牌只认 `Authorization: Bearer <32–256 个非空白字符>`，库里只存它的 sha256；令牌和请求体都不进日志。
请求体只做形状检查（字段名、类型、不许多字段），取值范围由数据库函数把关。
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
from datetime import date
from typing import Annotated
from uuid import UUID

import psycopg
from fastapi import FastAPI, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from psycopg.conninfo import conninfo_to_dict
from pydantic import BaseModel, ConfigDict, JsonValue

from huahai_billing.files import read_protected
from huahai_billing.store import PostgresBillingStore, StoreError

logger = logging.getLogger(__name__)

_BEARER = re.compile(r"Bearer ([!-~]{32,256})")
_MAX_RANGE_DAYS = 92
_LOGIN_USER = "huahai_billing_login"

# 路径参数的格式（与 SQL 里的校验一致）；订单号用 UUID
TenantId = Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
ObjectId = Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
Code = Annotated[str, Path(pattern=r"^[A-Z][A-Z0-9_]{1,39}$")]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class CallBody(_Body):
    system: str
    feature: str
    source_id: str
    attempt: int
    seq: int
    tenant_id: str | None
    object_ids: list[str]
    model: str


class UsageBody(CallBody):
    outcome: str
    input_tokens: int | None = None
    image_tokens: int | None = None
    output_tokens: int | None = None
    calls: int | None = None
    images: int | None = None
    seconds: float | None = None
    occurred_at: str | None = None


class TierBody(_Body):
    up_to_input_tokens: int | None
    input: str | float
    output: str | float


class ModelSaveBody(_Body):
    provider: str
    meter_kind: str
    display_name: str
    tiers: list[TierBody] | None = None
    unit_price: str | float | None = None
    actor: str


class FeatureSaveBody(_Body):
    name: str
    payer: str
    multiplier: str | float
    actor: str


# ---- 第二期：开通与额度（字段与 113–115 的 SQL 读取的完全一致）----


class CheckBody(_Body):
    system: str
    feature: str
    tenant_id: str | None = None
    object_ids: list[str] | None = None


class SettingSaveBody(_Body):
    value: JsonValue
    reason: str | None = None
    actor: str


class CategorySaveBody(_Body):
    name: str
    unit_size: str | float
    unit_measure: str
    monthly_price_fen: int
    multiplier: str | float
    weekly_points_per_unit: str | float | None = None
    enabled: bool
    apply_now: bool | None = None
    expected_version: int
    actor: str


class PromotionSaveBody(_Body):
    name: str
    discount_ratio: str | float
    threshold_units: int | None = None
    starts_at: str | None = None
    ends_at: str | None = None
    enabled: bool
    expected_version: int
    actor: str


class ObjectSaveBody(_Body):
    display_name: str
    category_code: str
    area_value: str | float
    area_unit: str
    retired: bool | None = None
    reason: str
    expected_version: int
    actor: str


class QuoteBody(_Body):
    kind: str
    cycle: str | None = None
    object_ids: list[str] | None = None
    addon_ratio: str | float | None = None


class OrderCreateBody(QuoteBody):
    command_id: str
    actor: str
    actor_kind: str


class OrderConfirmBody(_Body):
    paid_fen: int | None = None
    reason: str | None = None
    actor: str


class OrderCancelBody(_Body):
    reason: str | None = None
    actor: str
    actor_kind: str


class OrderRefundBody(_Body):
    amount_fen: int
    ends_at: str | None = None
    drop_object_ids: list[str] | None = None
    reason: str
    actor: str
    command_id: str


class GrantBody(_Body):
    scope: str
    tenant_id: str | None = None
    kind: str
    object_ids: list[str] | None = None
    days: int | None = None
    points: str | float | None = None
    ratio: str | float | None = None
    campaign: str
    reason: str
    actor: str
    command_id: str


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code}}, status_code=status)


def _run(function, *args):
    try:
        return function(*args)
    except StoreError as exc:
        return _error(exc.status, exc.code)
    except Exception as exc:  # noqa: BLE001 - 不透出内部信息
        logger.error("billing request failed: %s", type(exc).__name__)
        return _error(503, "BILLING_UNAVAILABLE")


def _range_filter(start: date, end: date, **optional) -> dict:
    if end < start or (end - start).days >= _MAX_RANGE_DAYS:
        raise RequestValidationError(
            [{"type": "value_error", "loc": ("query", "to"), "msg": "invalid range"}]
        )
    value = {"from": start.isoformat(), "to": end.isoformat()}
    value.update({key: item for key, item in optional.items() if item is not None})
    return value


def _store_from_env() -> PostgresBillingStore:
    try:
        dsn = read_protected(os.getenv("HUAI_BILLING_POSTGRES_DSN_FILE", "")).decode("utf-8").strip()
        password = (
            read_protected(os.getenv("HUAI_BILLING_POSTGRES_PASSWORD_FILE", "")).decode("utf-8").strip()
        )
        parsed = conninfo_to_dict(dsn)
    except (ValueError, psycopg.Error):
        raise RuntimeError("billing PostgreSQL DSN or password file is unreadable or invalid") from None
    if not password or parsed.get("password") or parsed.get("user") != _LOGIN_USER:
        raise RuntimeError(f"billing DSN must use user={_LOGIN_USER} and carry no password")

    def connect() -> psycopg.Connection:
        return psycopg.connect(dsn, password=password, autocommit=False, connect_timeout=3)

    return PostgresBillingStore(connect)


def create_billing_app(*, store=None) -> FastAPI:
    if store is None:
        store = _store_from_env()
        store.check_contract()
    app = FastAPI(title="huahai-billing", docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def require_token(request: Request, call_next):
        # 先验令牌再解析请求体：令牌不对一律 401，不碰数据库。
        if request.url.path != "/v1/health":
            match = _BEARER.fullmatch(request.headers.get("authorization", ""))
            if match is None:
                return _error(401, "BILLING_UNAUTHORIZED")
            request.state.token_sha256 = hashlib.sha256(match.group(1).encode("ascii")).hexdigest()
        return await call_next(request)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, _exc: RequestValidationError):
        return _error(422, "BILLING_REQUEST_INVALID")

    def body(value: BaseModel) -> dict:
        return value.model_dump(exclude_unset=True)

    @app.get("/v1/health")
    def health():
        return {"ok": True}

    @app.post("/v1/authorize")
    def authorize(request: Request, payload: CallBody):
        return _run(store.authorize, request.state.token_sha256, body(payload))

    @app.post("/v1/usage")
    def usage(request: Request, payload: UsageBody):
        return _run(store.record_usage, request.state.token_sha256, body(payload))

    @app.get("/v1/admin/models")
    def models(request: Request):
        return _run(store.models, request.state.token_sha256)

    @app.put("/v1/admin/models/{model_code}")
    def model_save(request: Request, model_code: str, payload: ModelSaveBody):
        return _run(store.model_save, request.state.token_sha256, model_code, body(payload))

    @app.get("/v1/admin/features")
    def features(request: Request):
        return _run(store.features, request.state.token_sha256)

    @app.put("/v1/admin/features/{system}/{feature_code}")
    def feature_save(request: Request, system: str, feature_code: str, payload: FeatureSaveBody):
        return _run(store.feature_save, request.state.token_sha256, system, feature_code, body(payload))

    @app.get("/v1/admin/usage/summary")
    def usage_summary(
        request: Request,
        start: Annotated[date, Query(alias="from")],
        end: Annotated[date, Query(alias="to")],
        tenant_id: str | None = None,
        feature: str | None = None,
        model: str | None = None,
    ):
        query = _range_filter(start, end, tenant_id=tenant_id, feature=feature, model=model)
        return _run(store.usage_summary, request.state.token_sha256, query)

    @app.get("/v1/admin/usage/records")
    def usage_records(
        request: Request,
        start: Annotated[date, Query(alias="from")],
        end: Annotated[date, Query(alias="to")],
        tenant_id: str | None = None,
        feature: str | None = None,
        model: str | None = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        before: str | None = None,
    ):
        query = _range_filter(start, end, tenant_id=tenant_id, feature=feature, model=model, before=before)
        query["limit"] = limit
        return _run(store.usage_records, request.state.token_sha256, query)

    # ---- 第二期：开通与额度 ----

    @app.post("/v1/check")
    def check(request: Request, payload: CheckBody):
        return _run(store.check, request.state.token_sha256, body(payload))

    @app.get("/v1/tenants/{tenant_id}/quota")
    def tenant_quota(request: Request, tenant_id: TenantId):
        return _run(store.tenant_quota, request.state.token_sha256, tenant_id)

    @app.get("/v1/admin/settings")
    def settings(request: Request):
        return _run(store.settings, request.state.token_sha256)

    @app.put("/v1/admin/settings/{key}")
    def setting_save(request: Request, key: Code, payload: SettingSaveBody):
        return _run(store.setting_save, request.state.token_sha256, key, body(payload))

    @app.get("/v1/admin/categories")
    def categories(request: Request):
        return _run(store.categories, request.state.token_sha256)

    @app.put("/v1/admin/categories/{code}")
    def category_save(request: Request, code: Code, payload: CategorySaveBody):
        return _run(store.category_save, request.state.token_sha256, code, body(payload))

    @app.get("/v1/admin/promotions")
    def promotions(request: Request):
        return _run(store.promotions, request.state.token_sha256)

    @app.put("/v1/admin/promotions/{code}")
    def promotion_save(request: Request, code: Code, payload: PromotionSaveBody):
        return _run(store.promotion_save, request.state.token_sha256, code, body(payload))

    @app.get("/v1/admin/tenants")
    def tenants(request: Request):
        return _run(store.tenants, request.state.token_sha256)

    @app.get("/v1/admin/tenants/{tenant_id}")
    def tenant(request: Request, tenant_id: TenantId):
        return _run(store.tenant, request.state.token_sha256, tenant_id)

    @app.get("/v1/admin/tenants/{tenant_id}/objects")
    def objects(request: Request, tenant_id: TenantId):
        return _run(store.objects, request.state.token_sha256, tenant_id)

    @app.put("/v1/admin/tenants/{tenant_id}/objects/{object_id}")
    def object_save(request: Request, tenant_id: TenantId, object_id: ObjectId, payload: ObjectSaveBody):
        return _run(store.object_save, request.state.token_sha256, tenant_id, object_id, body(payload))

    @app.post("/v1/admin/tenants/{tenant_id}/quote")
    def quote(request: Request, tenant_id: TenantId, payload: QuoteBody):
        return _run(store.quote, request.state.token_sha256, tenant_id, body(payload))

    @app.post("/v1/admin/tenants/{tenant_id}/orders")
    def order_create(request: Request, tenant_id: TenantId, payload: OrderCreateBody):
        return _run(store.order_create, request.state.token_sha256, tenant_id, body(payload))

    @app.get("/v1/admin/orders")
    def orders(request: Request, tenant_id: str | None = None, status: str | None = None):
        query = {
            key: value for key, value in (("tenant_id", tenant_id), ("status", status)) if value is not None
        }
        return _run(store.orders, request.state.token_sha256, query)

    @app.post("/v1/admin/orders/{order_id}/confirm")
    def order_confirm(request: Request, order_id: UUID, payload: OrderConfirmBody):
        return _run(store.order_confirm, request.state.token_sha256, str(order_id), body(payload))

    @app.post("/v1/admin/orders/{order_id}/cancel")
    def order_cancel(request: Request, order_id: UUID, payload: OrderCancelBody):
        return _run(store.order_cancel, request.state.token_sha256, str(order_id), body(payload))

    @app.post("/v1/admin/orders/{order_id}/refund")
    def order_refund(request: Request, order_id: UUID, payload: OrderRefundBody):
        return _run(store.order_refund, request.state.token_sha256, str(order_id), body(payload))

    @app.post("/v1/admin/grants")
    def grant(request: Request, payload: GrantBody):
        return _run(store.grant, request.state.token_sha256, body(payload))

    @app.get("/v1/admin/watchlist")
    def watchlist(request: Request, days: int | None = None):
        return _run(store.watchlist, request.state.token_sha256, {} if days is None else {"days": days})

    return app
