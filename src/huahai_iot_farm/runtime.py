"""农事API与独立任务共用的显式运行装配；构造不启动任务或外部请求。"""

from __future__ import annotations

import json
import os
import stat
from math import isfinite
from pathlib import Path
from uuid import UUID

import psycopg


def provider_options(*, load_alert_provider_from_environment=True, task=None):
    """各能力独立配置；私密文件有效也不代表调用或发送已发生。"""
    if task not in {
        None, "evaluate", "notifications", "weather", "pond-map", "quality-reports", "lab-documents"
    }:
        raise ValueError("运行任务类型无效")
    if task == "evaluate":
        return {}
    from .pond_map_provider import build_pond_map_provider_from_env
    from .tencent_weather import TencentCurrentWeather
    from .wechat_auth import WechatCodeExchange

    options, login = {}, None
    if task in {None, "notifications"} and os.getenv("HUAI_FARM_WECHAT_LOGIN_FILE"):
        try:
            login = json.loads(protected_file("HUAI_FARM_WECHAT_LOGIN_FILE", maximum_bytes=4096))
            if not isinstance(login, dict) or set(login) != {"appid", "app_secret"}:
                raise ValueError
            options["wechat_code_exchange"] = WechatCodeExchange(**login)
        except (ValueError, TypeError, OSError, RuntimeError):
            raise RuntimeError("微信登录配置无效，请核对私密配置文件") from None

    key_name = "HUAI_FARM_TENCENT_WEATHER_KEY_FILE"
    proof_name = "HUAI_FARM_WEATHER_LOCATION_PROOFS_FILE"
    if task in {None, "weather"} and (os.getenv(key_name) or os.getenv(proof_name)):
        try:
            key = protected_file(key_name, maximum_bytes=4096).decode().strip()
            proofs = json.loads(protected_file(proof_name, maximum_bytes=1_000_000))
            if not key or not isinstance(proofs, list):
                raise ValueError
            index = {}
            for proof in proofs:
                if not isinstance(proof, dict):
                    raise ValueError
                identifiers = (proof["organization_id"], proof["station_id"])
                if not all(isinstance(value, str) for value in identifiers):
                    raise ValueError
                pair = tuple(str(UUID(value)) for value in identifiers)
                lat, lon = proof["latitude"], proof["longitude"]
                if (pair in index or isinstance(lat, bool) or isinstance(lon, bool)
                        or not isfinite(float(lat)) or not -90 <= float(lat) <= 90
                        or not isfinite(float(lon)) or not -180 <= float(lon) <= 180
                        or proof["coordinate_system"] not in {"GCJ02", "WGS84"}):
                    raise ValueError
                index[pair] = {**proof, "organization_id": pair[0], "station_id": pair[1]}
            options["weather_provider"] = TencentCurrentWeather(key=key)
            options["weather_coordinate_proof"] = lambda station: index.get(
                (str(station["organization_id"]), str(station["station_id"]))
            )
        except (ValueError, TypeError, KeyError, OSError, RuntimeError, OverflowError):
            raise RuntimeError("天气凭据或基地坐标依据无效，请核对私密配置文件") from None

    if (task in {None, "notifications"} and load_alert_provider_from_environment
            and os.getenv("HUAI_FARM_ALERT_SETTINGS_FILE")):
        from .alert_notifications import WechatAlertProvider

        try:
            settings = json.loads(protected_file("HUAI_FARM_ALERT_SETTINGS_FILE", maximum_bytes=8192))
            if (login is None or not isinstance(settings, dict) or settings.get("approved") is not True
                    or set(settings) != {"approved", "template_id", "field_map", "miniprogram_state"}):
                raise ValueError
            options["alert_notification_provider"] = WechatAlertProvider(
                **login, **{key: value for key, value in settings.items() if key != "approved"}
            )
        except (ValueError, TypeError, OSError, RuntimeError):
            raise RuntimeError("微信预警通知配置无效，未启用通知发送") from None

    try:
        pond_map = build_pond_map_provider_from_env() if task in {None, "pond-map"} else None
        approved = os.getenv("HUAI_POND_MAP_EXTERNAL_PROCESSING_APPROVED", "").strip().casefold() == "true"
        enabled = os.getenv("HUAI_SENSOR_VISION_ENABLED", "").strip().casefold() == "true"
        if task in {None, "pond-map"} and enabled and approved:
            if pond_map is None:
                raise ValueError
            from huahai_iot.vision_provider import protected_model_key

            __import__("PIL.Image")
            protected_model_key(pond_map.key_file)
            options["pond_map_provider"] = pond_map
    except (ValueError, TypeError, OSError, ImportError):
        raise RuntimeError("塘图识别配置或图像依赖不可用，未启动识别任务") from None
    if task in {None, "quality-reports"}:
        from .quality_report_llm import build_from_environment
        report_provider = build_from_environment()
        if report_provider is not None:
            options["quality_report_provider"] = report_provider
    if task in {None, "lab-documents"}:
        from .lab_document_provider import build_lab_document_provider_from_env

        try:
            lab_provider = build_lab_document_provider_from_env()
        except (ValueError, TypeError, OSError):
            raise RuntimeError("机构原件图片识别配置无效，未启用自动提取") from None
        if lab_provider is not None:
            options["lab_document_provider"] = lab_provider
    return options


def protected_file(environment_name: str, *, maximum_bytes: int = 65_536) -> bytes:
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



def build_farm_service(*, admin_database_dsn=None, load_alert_provider_from_environment=True, task=None):
    """显式启用同库农事；业务连接与后台会话RPC连接保持独立。"""
    enabled = os.getenv("HUAI_FARM_ENABLED", "false")
    if enabled not in {"true", "false"}:
        raise RuntimeError("HUAI_FARM_ENABLED must be true or false")
    if enabled != "true":
        return None

    from huahai_iot_admin.farm_read import FarmIotReader
    from huahai_iot_admin.runtime_metric_catalog import load_farm_metric_catalog
    from huahai_iot_farm.repository import PostgresFarmRepository
    from huahai_iot_farm.service import FarmService

    dsn = protected_file("HUAI_FARM_POSTGRES_DSN_FILE", maximum_bytes=4096).decode().strip()
    password = protected_file("HUAI_FARM_POSTGRES_PASSWORD_FILE", maximum_bytes=4096).decode().rstrip("\r\n")
    if not password or "\n" in password or "\r" in password:
        raise RuntimeError("HUAI_FARM_POSTGRES_PASSWORD_FILE must contain one value")
    try:
        farm_database = psycopg.conninfo.conninfo_to_dict(dsn)
        admin_database = (psycopg.conninfo.conninfo_to_dict(admin_database_dsn)
                          if admin_database_dsn is not None else farm_database)
    except psycopg.ProgrammingError:
        raise RuntimeError("Farm PostgreSQL DSN is invalid") from None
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
            "farm.wechat_identities", "farm.media_assets",
            "farm.pond_alert_outbox", "farm.pond_alert_subscriptions", "farm.pond_alert_deliveries",
            "farm.pond_map_documents", "farm.pond_map_jobs", "farm.pond_map_items", "farm.pond_map_decisions",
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
            "farm.alert_point_profiles", "farm.alert_point_profile_changes",
            "farm.alert_point_profile_versions", "farm.cycle_lifecycle_events",
            "farm.quality_reports", "farm.quality_report_jobs", "farm.quality_report_versions",
            "farm.quality_report_sources", "farm.lab_documents", "farm.lab_document_versions",
            "farm.lab_document_samples", "farm.lab_extraction_jobs",
            "farm.report_standards", "farm.report_standard_versions",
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
            "farm.pond_map_claim(boolean,uuid)",
            "farm.pond_map_transition(uuid,uuid,text,jsonb)",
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
            "farm.queue_quality_report(uuid,text)", "farm.quality_report_point_context(uuid,uuid)",
            "farm.quality_report_window_context(uuid,uuid,text)",
            "farm.quality_report_channel_rows(uuid,uuid,uuid,bigint,bigint)",
            "farm.quality_report_weather_rows(uuid,uuid,uuid,bigint,bigint,bigint)",
            "farm.environment_source_point_options(uuid)",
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
        if connection.execute(
            "SELECT coalesce(current_setting('session_replication_role')='origin' "
            "AND has_table_privilege(current_user,to_regclass('farm.cycle_lifecycle_events'),'INSERT') "
            "AND NOT has_table_privilege(current_user,to_regclass('farm.cycle_lifecycle_events'),"
            "'UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') "
            "AND NOT has_any_column_privilege(current_user,"
            "to_regclass('farm.cycle_lifecycle_events'),'UPDATE') "
            "AND NOT has_any_column_privilege(current_user,"
            "to_regclass('farm.cycle_lifecycle_events'),'REFERENCES') "
            "AND EXISTS(SELECT 1 FROM pg_trigger WHERE tgrelid=to_regclass('farm.cycle_lifecycle_events') "
            "AND tgname='immutable_history' AND NOT tgisinternal AND tgtype=27 AND tgenabled IN('O','A') "
            "AND tgfoid=to_regprocedure('farm.reject_history_mutation()')),false)"
        ).fetchone()[0] is not True:
            raise RuntimeError("FARM_CYCLE_LIFECYCLE_CONTRACT_REQUIRED")
        immutable_reports = ["farm.quality_report_versions", "farm.quality_report_sources",
                             "farm.lab_document_versions", "farm.report_standard_versions"]
        if connection.execute(
            "SELECT coalesce(bool_and(has_table_privilege(current_user,to_regclass(name),'INSERT') "
            "AND NOT has_table_privilege(current_user,to_regclass(name),"
            "'UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') "
            "AND NOT has_any_column_privilege(current_user,to_regclass(name),'UPDATE') "
            "AND EXISTS(SELECT 1 FROM pg_trigger WHERE tgrelid=to_regclass(name) "
            "AND tgname='immutable_history' AND NOT tgisinternal AND tgtype=27 AND tgenabled IN('O','A') "
            "AND tgfoid=to_regprocedure('farm.reject_history_mutation()'))),false) "
            "FROM unnest(%s::text[]) AS required(name)", (immutable_reports,),
        ).fetchone()[0] is not True:
            raise RuntimeError("FARM_QUALITY_REPORT_CONTRACT_REQUIRED")
    return FarmService(
        PostgresFarmRepository(connect, metric_catalog_loader=load_farm_metric_catalog),
        private_storage_root=storage, iot_reader=FarmIotReader(connect),
        load_alert_provider_from_environment=False,
        **provider_options(
            load_alert_provider_from_environment=load_alert_provider_from_environment, task=task,
        ),
    )
