"""Fail-closed production factory for the administration service."""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime
from typing import Any

import psycopg
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from huahai_iot_farm.runtime import protected_file as _protected_file

from .api import AdminSettings, create_admin_app
from .postgres_repository import PostgresAdminRepository, PostgresPgpTotpDecryptor
from .request_paths import install_private_request_path_filter
from .runtime_metric_catalog import (
    install_runtime_metric_catalog,
    load_admin_metric_catalog,
)
from .tdengine_read_proxy import AdminTDengineProxyQuery
from .tdengine_repository import PostgresTdengineAdminRepository

logger = logging.getLogger(__name__)

API_PREFIX = "/api/iot/admin/v1"


def _load_connection_material() -> tuple[str, str, dict[str, str]]:
    dsn = _protected_file("HUAI_ADMIN_POSTGRES_DSN_FILE", maximum_bytes=4096).decode("utf-8").strip()
    password_bytes = _protected_file("HUAI_ADMIN_POSTGRES_PASSWORD_FILE", maximum_bytes=4096)
    stripped_password = password_bytes.rstrip(b"\r\n")
    if b"\n" in stripped_password or b"\r" in stripped_password:
        raise RuntimeError("HUAI_ADMIN_POSTGRES_PASSWORD_FILE must contain one value")
    password = password_bytes.decode("utf-8").rstrip("\r\n")
    try:
        parsed = psycopg.conninfo.conninfo_to_dict(dsn)
    except psycopg.ProgrammingError as exc:
        raise RuntimeError("HUAI_ADMIN_POSTGRES_DSN_FILE is not valid conninfo") from exc
    if parsed.get("password"):
        raise RuntimeError("PostgreSQL password must not be embedded in the DSN file")
    if parsed.get("user") != "huahai_admin_login":
        raise RuntimeError("PostgreSQL DSN must use huahai_admin_login")
    if not password:
        raise RuntimeError("PostgreSQL password file is empty")

    raw_keys = _protected_file("HUAI_ADMIN_TOTP_KEYS_FILE")
    try:
        keys_value: Any = json.loads(raw_keys)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("HUAI_ADMIN_TOTP_KEYS_FILE must be a JSON object") from exc
    if (
        not isinstance(keys_value, dict)
        or not keys_value
        or any(
            not isinstance(key, str) or not isinstance(value, str) or not key or not value
            for key, value in keys_value.items()
        )
    ):
        raise RuntimeError("HUAI_ADMIN_TOTP_KEYS_FILE must contain versioned string keys")
    return dsn, password, keys_value


def build_farm_runtime(
    repository, *, admin_database_dsn: str, load_alert_provider_from_environment=True,
    require_mfa: bool = True,
):
    """后台会话RPC与受限农事连接分开，并坚持同库。"""
    from huahai_iot_farm.runtime import build_farm_service

    from .function_permissions import FunctionPermissionService

    farm = build_farm_service(
        admin_database_dsn=admin_database_dsn,
        load_alert_provider_from_environment=load_alert_provider_from_environment,
    )
    if farm is None:
        return None, None
    permission_functions = [
        "admin_rpc.get_function_permissions(uuid,uuid)",
        "admin_rpc.set_function_permissions(uuid,uuid,bigint,jsonb,text,text,uuid)",
        "admin_rpc.is_company_permission_owner(uuid,uuid)",
        "admin_rpc.list_function_users(uuid,uuid,integer)",
        "admin_rpc.list_company_permission_owners(uuid)",
        "admin_rpc.set_company_permission_owner(uuid,uuid,bigint,text,text,uuid)",
    ]
    if repository._rpc(
        "SELECT coalesce(bool_and(to_regprocedure(name) IS NOT NULL AND "
        "has_function_privilege(current_user,to_regprocedure(name),'EXECUTE')),false) "
        "FROM unnest(%s::text[]) AS required(name)", (permission_functions,),
    ) is not True:
        raise RuntimeError("FARM_FUNCTION_PERMISSION_CONTRACT_REQUIRED")
    return farm, FunctionPermissionService(repository, require_mfa=require_mfa)


def _disable_unimplemented_routes(app: FastAPI, capabilities: dict[str, bool]) -> None:
    disabled_paths = {
        f"{API_PREFIX}/telemetry/latest": "phase5.tdengine_read",
        f"{API_PREFIX}/telemetry/series": "phase5.tdengine_read",
        f"{API_PREFIX}/system/td-cleanup-dry-runs": ("phase5.tdengine_cleanup_dry_run"),
    }
    disabled: list[tuple[str, set[str], str]] = []
    retained = []
    for route in app.router.routes:
        if not isinstance(route, APIRoute):
            retained.append(route)
            continue
        disabled_capability = disabled_paths.get(route.path)
        phase_disabled = disabled_capability is not None and not capabilities.get(
            str(disabled_capability), False
        )
        if not phase_disabled:
            retained.append(route)
            continue
        capability = str(disabled_capability)
        disabled.append((route.path, set(route.methods), capability))
    app.router.routes = retained

    def unavailable_endpoint(capability: str):
        async def unavailable(request: Request):
            trace_id = getattr(request.state, "trace_id", "")
            return JSONResponse(
                status_code=503,
                content={
                    "error": {
                        "reason_code": "ADMIN_CAPABILITY_DISABLED",
                        "message": "此项功能尚未启用，请联系平台管理员。",
                    },
                    "trace_id": trace_id,
                },
            )

        return unavailable

    for path, methods, capability in disabled:
        app.add_api_route(
            path,
            unavailable_endpoint(capability),
            methods=sorted(methods),
            name=f"disabled_{capability}_{len(app.router.routes)}",
            tags=["disabled-capability"],
        )

    # Phase 3 intentionally exposes quarantined metadata registration only.
    # Explicit stubs keep object upload/scan fail-closed until an isolated OSS
    # pipeline and malware scanner are configured and reviewed.
    for path in (
        f"{API_PREFIX}/inspections/{{inspection_id}}/attachments/{{attachment_id}}/upload",
        f"{API_PREFIX}/inspections/{{inspection_id}}/attachments/{{attachment_id}}/scan",
    ):
        app.add_api_route(
            path,
            unavailable_endpoint("phase3.object_upload_scan"),
            methods=["POST"],
            name=f"disabled_phase3_object_pipeline_{len(app.router.routes)}",
            tags=["disabled-capability"],
        )
    app.openapi_schema = None


def _billing_admin_client():
    """AI 用量与模型成本页面用的收费服务客户端。两个变量要么都设要么都不设；
    不做就绪检查：收费服务没起来，8081 照样启动，页面接口返回 503。
    配错（只设一个、地址不对、令牌文件读不了或不合格）也不拦 8081 启动：记一条 ERROR，
    收费页面按“未配置”返回 503，其余后台功能照常。日志只写原因类别，不写令牌内容和路径。"""
    url = os.getenv("HUAI_ADMIN_BILLING_URL", "").strip()
    token_file = os.getenv("HUAI_ADMIN_BILLING_TOKEN_FILE", "").strip()
    if bool(url) != bool(token_file):
        logger.error("admin billing disabled: billing URL and token file must be configured together")
        return None
    if not url:
        return None
    from huahai_billing.client import client_from_env

    try:
        # 管理查询（汇总最多 92 天）比计量慢得多，超时放宽到 10 秒。
        return client_from_env(prefix="HUAI_ADMIN_BILLING", timeout=10.0)
    except (ValueError, RuntimeError, OSError) as exc:
        logger.error("admin billing disabled: invalid configuration (%s)", type(exc).__name__)
        return None


def create_production_admin_app() -> FastAPI:
    install_private_request_path_filter()
    if os.getenv("HUAI_ADMIN_REPOSITORY") != "postgresql":
        raise RuntimeError("HUAI_ADMIN_REPOSITORY=postgresql is required")
    dsn, postgres_password, totp_keys = _load_connection_material()

    def connect():
        return psycopg.connect(dsn, password=postgres_password, autocommit=False, connect_timeout=3)

    decryptor = PostgresPgpTotpDecryptor(connect, totp_keys)
    repository_kwargs = {"connect_factory": connect, "totp_decryptor": decryptor}
    proxy_url = os.getenv("HUAI_ADMIN_READ_PROXY_URL", "").strip()
    token_path = os.getenv("HUAI_ADMIN_READ_PROXY_TOKEN_FILE", "").strip()
    if bool(proxy_url) != bool(token_path):
        raise RuntimeError("admin read proxy URL and token file must be configured together")
    if proxy_url:
        token = _protected_file("HUAI_ADMIN_READ_PROXY_TOKEN_FILE", maximum_bytes=4096).decode().strip()
        query = AdminTDengineProxyQuery(proxy_url, token=token, timeout_seconds=5)
        if not query.is_ready():
            raise RuntimeError("ADMIN_TDENGINE_READINESS_FAILED")
        repository = PostgresTdengineAdminRepository(tdengine_query=query, **repository_kwargs)
    else:
        repository = PostgresAdminRepository(**repository_kwargs)
    contract = repository.validate_contract()
    if repository._rpc(
        "SELECT to_regprocedure('admin_rpc.runtime_metric_catalog()') IS NOT NULL AND "
        "has_function_privilege(current_user,'admin_rpc.runtime_metric_catalog()','EXECUTE')"
    ) is not True:
        raise RuntimeError("RUNTIME_METRIC_CATALOG_CONTRACT_REQUIRED")
    aquaculture_enabled = repository.aquaculture_available()
    if aquaculture_enabled:
        repository.validate_aquaculture_contract()
    disease_demo_check = getattr(repository, "disease_demo_available", None)
    disease_demo_available = disease_demo_check() if callable(disease_demo_check) else False
    disease_demo_enabled = os.getenv("HUAI_DISEASE_DEMO_ENABLED") == "true"
    if disease_demo_enabled and not disease_demo_available:
        raise RuntimeError("DISEASE_DEMO_MIGRATION_REQUIRED")
    if disease_demo_available:
        repository.validate_disease_demo_contract()
    # The project owner selected password-only login for the production admin UI.
    # TOTP enrollment data remains available if the policy is re-enabled later.
    from huahai_iot.vision_provider import build_vision_provider_from_env

    sensor_enabled = os.getenv("HUAI_SENSOR_CONFIG_ENABLED") == "true"
    diagnostic_enabled = os.getenv("HUAI_SENSOR_DIAGNOSTIC_ENABLED") == "true"
    address_enabled = os.getenv("HUAI_SENSOR_ADDRESS_ENABLED") == "true"
    if diagnostic_enabled and not sensor_enabled:
        raise RuntimeError("SENSOR_DIAGNOSTIC_REQUIRES_CONFIG")
    if address_enabled and not sensor_enabled:
        raise RuntimeError("SENSOR_ADDRESS_REQUIRES_CONFIG")
    if address_enabled and not diagnostic_enabled:
        raise RuntimeError("SENSOR_ADDRESS_REQUIRES_DIAGNOSTIC")
    if sensor_enabled:
        repository.validate_sensor_configuration_contract()
    if diagnostic_enabled and not repository._rpc(
        "SELECT to_regprocedure("
        "'admin_rpc.sensor_diagnostic_create(uuid,uuid,text,integer,integer,integer,integer,uuid)'"
        ") IS NOT NULL"
    ):
        raise RuntimeError("SENSOR_DIAGNOSTIC_MIGRATION_REQUIRED")
    if address_enabled and not repository._rpc(
        "SELECT to_regprocedure("
        "'admin_rpc.sensor_address_change_create(uuid,uuid,text,text,integer,integer,boolean,uuid)'"
        ") IS NOT NULL AND to_regprocedure("
        "'admin_rpc.sensor_address_change_reconcile(uuid,uuid,uuid,uuid,boolean,uuid)'"
        ") IS NOT NULL"
    ):
        raise RuntimeError("SENSOR_ADDRESS_MIGRATION_REQUIRED")
    from .phone_runtime import load_phone_runtime
    from .qr_login import wxacode_from_environment

    screens_enabled = os.getenv("HUAI_SCREENS_ENABLED") == "true"
    phone_service = load_phone_runtime(
        repo=repository, connect_factory=connect, envelope=decryptor,
        clock=lambda: datetime.now(UTC),
        require_mfa=False,  # 与下方 AdminSettings(require_login_mfa=False) 保持一致
    )
    # 每个已登录请求都经 admin_rpc.insurer_screen_identity 判断保险电脑账号（迁移 075）：没执行就不启动
    if not repository._rpc("SELECT to_regprocedure('admin_rpc.insurer_screen_identity(uuid)') IS NOT NULL"):
        raise RuntimeError("INSURER_SCREEN_MIGRATION_REQUIRED")
    if (screens_enabled or phone_service is not None) and not repository._rpc(
        "SELECT to_regprocedure('iam.station_scope_is_restricted(uuid)') IS NOT NULL"
    ):
        raise RuntimeError("SCREEN_IAM_ISOLATION_MIGRATION_REQUIRED")
    if phone_service is not None:
        if not repository._rpc("SELECT to_regprocedure('admin_rpc.phone_contract()') IS NOT NULL"):
            raise RuntimeError("PHONE_AUTH_MIGRATION_REQUIRED")
        phone_contract = repository._rpc("SELECT admin_rpc.phone_contract()")
        if (not isinstance(phone_contract, dict) or phone_contract.get("complete") is not True
                or phone_contract.get("contract") != "phone_auth_001:v1:proof-bound-onboarding"):
            raise RuntimeError("PHONE_AUTH_CONTRACT_INVALID")
    onboarding_enabled = os.getenv("HUAI_GATEWAY_ONBOARDING_ENABLED") == "true"
    delivery_client = None
    if onboarding_enabled:
        if not sensor_enabled or not repository._rpc(
            "SELECT to_regprocedure('admin_rpc.gateway_onboarding_get(uuid)') IS NOT NULL"
        ):
            raise RuntimeError("GATEWAY_ONBOARDING_CONTRACT_REQUIRED")
        from .gateway_delivery_client import GatewayDeliveryClient
        socket_path = os.getenv("HUAI_GATEWAY_DELIVERY_SOCKET", "")
        if not socket_path.startswith("/"):
            raise RuntimeError("GATEWAY_DELIVERY_SOCKET_REQUIRED")
        delivery_client = GatewayDeliveryClient(socket_path)
    settings = AdminSettings(require_login_mfa=False, gateway_onboarding_enabled=onboarding_enabled,
                             sensor_config_enabled=sensor_enabled,
                             sensor_diagnostic_enabled=diagnostic_enabled,
                             sensor_address_enabled=address_enabled,
                             screens_enabled=screens_enabled,
                             disease_demo_enabled=disease_demo_enabled)
    billing_client = _billing_admin_client()
    farm_service, function_permission_service = build_farm_runtime(
        repository, admin_database_dsn=dsn, require_mfa=settings.require_login_mfa
    )
    app = create_admin_app(
        repository=repository,
        settings=settings,
        sensor_extraction_provider=build_vision_provider_from_env(),
        phone_service=phone_service,
        gateway_delivery_client=delivery_client,
        farm_service=farm_service,
        function_permission_service=function_permission_service,
        qr_code_generator=wxacode_from_environment(),
        billing_client=billing_client,
    )
    if screens_enabled:
        app.state.screen_store.validate_contract()
    app.state.admin_capabilities = {
        **repository.capabilities,
        "aquaculture": aquaculture_enabled,
        "disease_demo": disease_demo_enabled and disease_demo_available,
    }
    app.state.admin_database_contract = contract
    _disable_unimplemented_routes(app, repository.capabilities)
    install_runtime_metric_catalog(
        app, admin_loader=lambda: load_admin_metric_catalog(repository),
        farm_loader=farm_service.repository.runtime_metric_catalog if farm_service is not None else None,
    )
    return app


__all__ = ["build_farm_runtime", "create_production_admin_app"]
