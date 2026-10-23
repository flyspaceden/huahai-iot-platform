"""Fail-closed production factory for the administration service."""

from __future__ import annotations

import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from .api import AdminSettings, create_admin_app
from .postgres_repository import PostgresAdminRepository, PostgresPgpTotpDecryptor
from .runtime_metric_catalog import (
    install_runtime_metric_catalog,
    load_admin_metric_catalog,
    load_farm_metric_catalog,
)
from .tdengine_read_proxy import AdminTDengineProxyQuery
from .tdengine_repository import PostgresTdengineAdminRepository

API_PREFIX = "/api/iot/admin/v1"


def _protected_file(environment_name: str, *, maximum_bytes: int = 65_536) -> bytes:
    raw_path = os.getenv(environment_name, "").strip()
    if not raw_path:
        # Keep the old deployment-candidate test fail closed while making the
        # actual missing contract explicit.
        raise RuntimeError(
            f"POSTGRES_ADMIN_ADAPTER_NOT_IMPLEMENTED_FOR_CONFIGURATION: {environment_name} is required"
        )
    path = Path(raw_path)
    if not path.is_absolute():
        raise RuntimeError(f"{environment_name} must be an absolute path")
    before = path.lstat()
    if stat.S_ISLNK(before.st_mode) or not stat.S_ISREG(before.st_mode):
        raise RuntimeError(f"{environment_name} must reference a regular non-symlink file")
    if before.st_uid != os.geteuid() or before.st_nlink != 1:
        raise RuntimeError(f"{environment_name} must be owned by the service user and have one link")
    if before.st_mode & 0o077:
        raise RuntimeError(f"{environment_name} permissions must be 0600 or stricter")
    if before.st_size <= 0 or before.st_size > maximum_bytes:
        raise RuntimeError(f"{environment_name} has an invalid size")
    opened = path.open("rb")
    try:
        after = os.fstat(opened.fileno())
        if (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino):
            raise RuntimeError(f"{environment_name} changed during validation")
        value = opened.read(maximum_bytes + 1)
    finally:
        opened.close()
    if not value or len(value) > maximum_bytes or b"\x00" in value:
        raise RuntimeError(f"{environment_name} content is invalid")
    return value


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


def build_farm_runtime(repository, *, admin_database_dsn: str, load_alert_provider_from_environment=True):
    """显式启用同库农事；业务连接与后台会话RPC连接保持独立。"""
    enabled = os.getenv("HUAI_FARM_ENABLED", "false")
    if enabled not in {"true", "false"}:
        raise RuntimeError("HUAI_FARM_ENABLED must be true or false")
    if enabled != "true":
        return None, None

    from huahai_iot_farm.repository import PostgresFarmRepository
    from huahai_iot_farm.service import FarmService

    from .farm_read import FarmIotReader
    from .function_permissions import FunctionPermissionService

    dsn = _protected_file("HUAI_FARM_POSTGRES_DSN_FILE", maximum_bytes=4096).decode().strip()
    password = _protected_file("HUAI_FARM_POSTGRES_PASSWORD_FILE", maximum_bytes=4096).decode().rstrip("\r\n")
    if not password or "\n" in password or "\r" in password:
        raise RuntimeError("HUAI_FARM_POSTGRES_PASSWORD_FILE must contain one value")
    try:
        farm_database = psycopg.conninfo.conninfo_to_dict(dsn)
        admin_database = psycopg.conninfo.conninfo_to_dict(admin_database_dsn)
    except psycopg.ProgrammingError as exc:
        raise RuntimeError("Farm PostgreSQL DSN is invalid") from exc
    if farm_database.get("user") != "huahai_farm_runtime":
        raise RuntimeError("Farm PostgreSQL DSN must use huahai_farm_runtime")
    routing_overrides = ("hostaddr", "service", "servicefile", "options")
    if any(admin_database.get(key) for key in routing_overrides):
        raise RuntimeError("Admin PostgreSQL DSN cannot override the shared farm database target")
    if any(farm_database.get(key) for key in ("password", "passfile", *routing_overrides)):
        raise RuntimeError("Farm PostgreSQL DSN cannot override credentials, routing or runtime settings")
    if any(os.getenv(key) for key in ("PGSERVICE", "PGHOSTADDR", "PGOPTIONS")):
        raise RuntimeError("Farm PostgreSQL runtime cannot inherit routing or role overrides")
    if any(not farm_database.get(key) for key in ("host", "port", "dbname")):
        raise RuntimeError("Farm PostgreSQL DSN must specify host, port and dbname")
    if any(
        "," in config.get("host", "") or "," in config.get("port", "")
        or config.get("dbname", "").startswith(("postgres://", "postgresql://"))
        for config in (farm_database, admin_database)
    ):
        raise RuntimeError("Farm and admin PostgreSQL DSNs must specify one explicit database target")
    if any(farm_database[key] != admin_database.get(key) for key in ("host", "port", "dbname")):
        raise RuntimeError("Farm and admin PostgreSQL connections must use the same database target")
    host = farm_database["host"]
    if host not in {"127.0.0.1", "localhost", "::1"} and (
        os.getenv("HUAI_FARM_ALLOW_REMOTE") != "true" or farm_database.get("sslmode") != "verify-full"
    ):
        raise RuntimeError(
            "Remote farm PostgreSQL requires HUAI_FARM_ALLOW_REMOTE=true and sslmode=verify-full"
        )

    raw_storage = os.getenv("HUAI_FARM_PRIVATE_STORAGE_ROOT", "")
    storage = Path(raw_storage)
    if not raw_storage or not storage.is_absolute():
        raise RuntimeError("HUAI_FARM_PRIVATE_STORAGE_ROOT must be an absolute private directory")
    metadata = storage.lstat()
    if (not stat.S_ISDIR(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode)
            or metadata.st_uid != os.geteuid() or stat.S_IMODE(metadata.st_mode) != 0o700
            or storage.resolve() != storage):
        raise RuntimeError("Farm private storage must be an owned, non-symlink directory with mode 0700")

    def connect():
        return psycopg.connect(dsn, password=password, autocommit=False, connect_timeout=3)

    with connect() as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        identity = connection.execute(
            "SELECT current_user,session_user,current_database(),rolsuper,rolbypassrls,rolcreaterole,"
            "rolcreatedb,rolreplication,current_setting('row_security'),"
            "pg_has_role(current_user,'huahai_admin_login','MEMBER'),EXISTS(SELECT 1 FROM pg_roles elevated "
            "WHERE elevated.rolname<>current_user AND (elevated.rolsuper OR elevated.rolbypassrls "
            "OR elevated.rolcreaterole OR elevated.rolcreatedb OR elevated.rolreplication "
            "OR elevated.rolname IN('pg_read_all_data','pg_write_all_data','pg_read_server_files',"
            "'pg_write_server_files','pg_execute_server_program')) "
            "AND pg_has_role(current_user,elevated.oid,'MEMBER')) "
            "FROM pg_roles WHERE rolname=current_user"
        ).fetchone()
        if (
            not identity
            or identity[:3] != ("huahai_farm_runtime", "huahai_farm_runtime", farm_database["dbname"])
            or any(identity[3:8]) or identity[8] != "on" or identity[9] or identity[10]
        ):
            raise RuntimeError(
                "Farm runtime role must be independent, restricted and subject to row security"
            )
        tables = [
            "farm.company_memberships", "farm.member_scopes", "farm.member_permission_overrides",
            "farm.production_units", "farm.business_records", "farm.command_receipts",
            "farm.pond_alert_settings", "farm.pond_alert_events", "farm.pond_alert_mutes",
            "farm.species_alert_standards", "farm.pond_species_alerts", "farm.production_record_locations",
            "farm.company_alert_rules", "farm.company_alert_rule_versions", "farm.company_alert_rule_states",
            "farm.alert_baselines", "farm.alert_baseline_versions", "farm.alert_simulations",
            "farm.alert_weather_sources", "farm.alert_weather_source_versions", "farm.alert_weather_batches",
            "farm.alert_weather_refreshes",
            "farm.alert_rule_imports", "farm.alert_rule_import_segments",
            "farm.alert_rule_import_candidates", "farm.alert_rule_import_candidate_versions",
            "farm.alert_rule_source_references",
            "farm.pond_source_stage_changes", "farm.pond_source_stage_versions",
            "farm.alert_point_profiles", "farm.alert_point_profile_changes", "farm.alert_point_profile_versions",
        ]
        if connection.execute(
            "SELECT coalesce(bool_and(to_regclass(name) IS NOT NULL AND "
            "has_table_privilege(current_user,to_regclass(name),'SELECT') AND EXISTS(SELECT 1 FROM pg_class "
            "WHERE oid=to_regclass(name) AND "
            "((relkind IN('r','p') AND relrowsecurity AND relforcerowsecurity) "
            "OR (relkind='v' AND 'security_invoker=true'=ANY(reloptions))))),false) "
            "FROM unnest(%s::text[]) AS required(name)", (tables,),
        ).fetchone()[0] is not True:
            raise RuntimeError("FARM_MIGRATION_CONTRACT_REQUIRED")
        functions = [
            "farm.iot_unit_telemetry(uuid,integer,bigint,bigint,boolean,uuid,text,integer)",
            "farm.pond_alert_observations(uuid,timestamp with time zone,integer)",
            "farm.alert_rule_observations(uuid,timestamp with time zone,timestamp with time zone,integer)",
            "farm.alert_weather_observations(uuid,uuid,timestamp with time zone,"
            "timestamp with time zone,integer)",
            "farm.alert_weather_point_options(uuid)",
            "farm.alert_weather_history_observations(uuid,uuid,bigint,timestamp with time zone,"
            "timestamp with time zone,integer)",
            "iot.runtime_metric_catalog()",
            "farm.alert_point_metadata(uuid,timestamp with time zone)",
        ]
        if connection.execute(
            "SELECT coalesce(bool_and(to_regprocedure(name) IS NOT NULL AND "
            "has_function_privilege(current_user,to_regprocedure(name),'EXECUTE')),false) "
            "FROM unnest(%s::text[]) AS required(name)", (functions,),
        ).fetchone()[0] is not True:
            raise RuntimeError("FARM_IOT_READ_CONTRACT_REQUIRED")
        if connection.execute(
            "SELECT to_regprocedure('iot.runtime_metric_reference(jsonb)') IS NOT NULL"
        ).fetchone()[0] is not True:
            raise RuntimeError("FARM_IOT_READ_CONTRACT_REQUIRED")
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
    farm = FarmService(
        PostgresFarmRepository(connect, metric_catalog_loader=load_farm_metric_catalog),
        private_storage_root=storage, iot_reader=FarmIotReader(connect),
        load_alert_provider_from_environment=load_alert_provider_from_environment,
    )
    return farm, FunctionPermissionService(repository)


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
                        "message": f"Production capability {capability} is not enabled.",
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


def create_production_admin_app() -> FastAPI:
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

    screens_enabled = os.getenv("HUAI_SCREENS_ENABLED") == "true"
    phone_service = load_phone_runtime(
        repo=repository, connect_factory=connect, envelope=decryptor,
        clock=lambda: datetime.now(UTC),
    )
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
    farm_service, function_permission_service = build_farm_runtime(repository, admin_database_dsn=dsn)
    app = create_admin_app(
        repository=repository,
        settings=AdminSettings(require_login_mfa=False, gateway_onboarding_enabled=onboarding_enabled,
                               sensor_config_enabled=sensor_enabled,
                               sensor_diagnostic_enabled=diagnostic_enabled,
                               sensor_address_enabled=address_enabled,
                               screens_enabled=screens_enabled,
                               disease_demo_enabled=disease_demo_enabled),
        sensor_extraction_provider=build_vision_provider_from_env(),
        phone_service=phone_service,
        gateway_delivery_client=delivery_client,
        farm_service=farm_service,
        function_permission_service=function_permission_service,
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
