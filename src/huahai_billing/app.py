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

import psycopg
from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from psycopg.conninfo import conninfo_to_dict
from pydantic import BaseModel, ConfigDict

from huahai_billing.files import read_protected
from huahai_billing.store import PostgresBillingStore, StoreError

logger = logging.getLogger(__name__)

_BEARER = re.compile(r"Bearer ([!-~]{32,256})")
_MAX_RANGE_DAYS = 92
_LOGIN_USER = "huahai_billing_login"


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

    return app
