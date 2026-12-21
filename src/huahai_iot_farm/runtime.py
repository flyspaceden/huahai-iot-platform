"""农事API与独立任务共用的显式运行装配；构造不启动任务或外部请求。"""

from __future__ import annotations

import hashlib
import hmac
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
        None, "evaluate", "notifications", "weather", "pond-map", "quality-reports", "lab-documents",
        "koi-routine", "kb-recognition", "ai-reports", "camera-routine", "camera-ai",
    }:
        raise ValueError("运行任务类型无效")
    if task in {"evaluate", "camera-routine"}:  # 只读写本库，不装配外部服务
        return {}
    from .billing_meter import farm_transport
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
        pond_map = (build_pond_map_provider_from_env(transport=farm_transport())
                    if task in {None, "pond-map"} else None)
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
    if task in {None, "kb-recognition"}:
        # 病虫害拍照识别：两个开关都开才装配；API 只要配置（建任务冻结模型），识别进程另要单价和调用客户端。
        # 密钥文件先读一次核对可读，不留存、不输出路径或内容。
        from huahai_iot.vision_provider import protected_model_key

        from .kb_recognition_provider import KbRecognitionProvider, settings_from_env

        try:
            kb_settings = settings_from_env(require_prices=task == "kb-recognition")
        except ValueError:
            raise RuntimeError("病虫害识别配置无效，未启动") from None
        if kb_settings is not None:
            try:
                protected_model_key(kb_settings.key_file)
            except Exception:
                raise RuntimeError("病虫害识别密钥文件不可用，未启动") from None
            options["kb_recognition_settings"] = kb_settings
            if task == "kb-recognition":
                options["kb_recognition_provider"] = KbRecognitionProvider(
                    kb_settings, transport=farm_transport()
                )
    if task == "camera-ai":
        # 果园摄像头 AI 看照片：两个开关都开才装配。密钥和图像依赖先核对一次，不留存、不输出路径或内容
        from huahai_iot.vision_provider import protected_model_key

        from .camera_ai_provider import CameraAiProvider
        from .camera_ai_provider import settings_from_env as camera_ai_settings_from_env

        try:
            camera_ai_settings = camera_ai_settings_from_env()
        except ValueError:
            raise RuntimeError("果园摄像头 AI 看照片配置无效，未启动") from None
        if camera_ai_settings is not None:
            try:
                __import__("PIL.Image")
                protected_model_key(camera_ai_settings.key_file)
            except Exception:
                raise RuntimeError("果园摄像头 AI 看照片的密钥文件或图像依赖不可用，未启动") from None
            options["camera_ai_provider"] = CameraAiProvider(camera_ai_settings, transport=farm_transport())
    if task in {None, "quality-reports"}:
        from .quality_report_llm import build_from_environment
        report_provider = build_from_environment(transport=farm_transport())
        if report_provider is not None:
            options["quality_report_provider"] = report_provider
    if task in {None, "ai-reports"}:
        # AI 分析报告的模型客户端：两个开关都开、连接配置齐全才有；没有时报告照常生成，AI 小结记“未开启”
        from . import ai_report_llm

        ai_report_provider = ai_report_llm.build_from_environment(transport=farm_transport())
        if ai_report_provider is not None:
            options["ai_report_provider"] = ai_report_provider
    if task == "koi-routine":
        # 锦鲤每日摘要：三个开关都开才装配模型客户端；不开时例行任务照常运行，出规则文字
        from .koi_summary import build_from_environment as build_koi_summary

        try:
            koi_summary_provider = build_koi_summary(transport=farm_transport())
        except (ValueError, TypeError):
            raise RuntimeError("锦鲤每日摘要模型配置无效，未启动例行任务") from None
        if koi_summary_provider is not None:
            options["koi_summary_provider"] = koi_summary_provider
    if task in {None, "lab-documents"} and os.getenv("HUAI_FARM_LAB_DISPATCH_CONNECTED", "false") != "true":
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



def camera_storage_root():
    """摄像头照片目录（收图服务写、这里只读），可以不设。启动时只核对是绝对路径：目录在数据盘上，
    数据盘出事不能让整个后台起不来；目录本身在每次看照片时核对（camera_section.photo_path）。"""
    raw = os.getenv("HUAI_FARM_CAMERA_STORAGE_ROOT", "")
    if not raw:
        return None
    root = Path(raw)
    if not root.is_absolute():
        raise RuntimeError("HUAI_FARM_CAMERA_STORAGE_ROOT must be an absolute directory")
    return root


def build_farm_service(*, admin_database_dsn=None, load_alert_provider_from_environment=True, task=None):
    """显式启用同库农事；业务连接与后台会话RPC连接保持独立。"""
    enabled = os.getenv("HUAI_FARM_ENABLED", "false")
    if enabled not in {"true", "false"}:
        raise RuntimeError("HUAI_FARM_ENABLED must be true or false")
    if enabled != "true":
        return None
    from . import billing_meter

    # 大模型用量计量：没设 HUAI_BILLING_URL 就不计量；配置有误只记日志，不影响启动。
    billing_meter.setup()

    acceptance = os.getenv("HUAI_FARM_LAB_ACCEPTANCE_AUTHORITY", "false")
    if acceptance not in {"true", "false"}:
        raise RuntimeError("后台资料受理身份设置须为true或false")
    if acceptance == "true" and task is not None:
        raise RuntimeError("后台资料受理身份不能用于任务进程")
    connected = os.getenv("HUAI_FARM_LAB_DISPATCH_CONNECTED", "false")
    if connected not in {"true", "false"}:
        raise RuntimeError("独立识别接入设置须为true或false")
    connected = connected == "true" and task in {None, "lab-documents"}
    if connected and task is None and acceptance != "true":
        raise RuntimeError("独立识别接入须同时使用独立后台受理身份")
    dispatch_status = None
    if connected and task is None:
        from functools import partial

        from .lab_dispatch_health import available

        status_path = Path(os.getenv("HUAI_FARM_LAB_STATUS_SOCKET", ""))
        try:
            egress_uid = int(os.environ["HUAI_FARM_LAB_EGRESS_UID"])
        except (KeyError, ValueError):
            raise RuntimeError("独立识别出口账号尚未配置") from None
        if not status_path.is_absolute() or egress_uid <= 0 or egress_uid == os.geteuid():
            raise RuntimeError("独立识别出口状态路径或系统账号无效")
        dispatch_status = partial(available, status_path, expected_uid=egress_uid)
    runtime_role = "huahai_farm_api" if acceptance == "true" else "huahai_farm_runtime"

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
    if farm_database.get("user") != runtime_role:
        raise RuntimeError("后台资料受理须使用独立数据库身份" if acceptance == "true"
                           else "Farm PostgreSQL DSN must use huahai_farm_runtime")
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
            or identity[:3] != (runtime_role, runtime_role, farm_database["dbname"])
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
            "farm.lab_external_settings", "farm.lab_external_setting_versions",
            "farm.report_standards", "farm.report_standard_versions",
            # 预警重做（迁移 next/005）：评价器、提醒设置、预警列表与通知都依赖这些表，缺迁移时启动即失败。
            "farm.alert_defaults", "farm.alert_items", "farm.alert_recipients", "farm.alerts",
            "farm.alert_logs", "farm.alert_deliveries", "farm.alert_channel_bindings",
            "farm.alert_evaluation_state", "farm.alert_test_sends", "farm.alert_evaluator_heartbeat",
            # 迁移 next/008：服务号“被管理员解除”提示
            "farm.alert_channel_unbinds",
            # 迁移 next/042：锦鲤默认预警自动开启记录、鱼池每日摘要（看板读摘要表）
            "farm.koi_alert_seeded", "farm.koi_daily_summaries",
            # 迁移 next/044：锦鲤鱼档案（鱼、换池与状态流水、参赛记录、照片）
            "farm.koi_fish", "farm.koi_fish_events", "farm.koi_fish_shows", "farm.koi_fish_photos",
            # 迁移 next/102：锦鲤月度养殖报告（列表接口、文件权限、koi-routine 生成任务都读这张表）
            "farm.koi_monthly_reports",
            # 迁移 next/140：自动算作基地气象的探头（预警评价任务每轮读写）
            "farm.alert_weather_auto_points",
            # 迁移 next/144：换一台新盒子的单子（设备清单、盒子页每次都读）
            "farm.device_replacements",
            # 迁移 next/153：摄像头 AI 结论、物候日记、每日存证摘要
            "farm.camera_ai_claims", "farm.camera_ai_judgments", "farm.camera_evidence_days",
            "farm.orchard_phenology_days",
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
            "farm.alert_seed_defaults(uuid)", "farm.alert_company_managers()",
            "farm.alert_subscription_remaining(uuid[],text,text)",
            # 迁移 next/006（预警遗留项）
            "farm.alert_test_sms_used(timestamp with time zone,timestamp with time zone)",
            # 迁移 next/009：设备中心探头按自己的通道算数据状态
            "farm.device_probe_last_data(uuid[])",
            # 迁移 next/132：设备中心分清盒子“还没装好”和“已上线，待加探头”
            "farm.device_gateway_link(uuid[])",
            # 迁移 next/134：设备资料一次取齐
            "farm.device_box_facts(uuid[])", "farm.device_probe_readings(uuid[])",
            # 迁移 next/135：盒子页的型号、程序、设置版本、校准
            "farm.device_box_records(uuid)",
            # 迁移 next/139：平台型号名单（设备清单里探头“用在哪”、改地址方式）
            "farm.sensor_platform_models()",
            # 迁移 next/138：没装完的盒子只能装回登记时那口塘
            "farm.gateway_unfinished_unit(uuid)",
            # 迁移 next/140：去掉气象测点前，看别的探头还在不在写它
            "farm.weather_point_in_use(uuid,uuid,text)",
            # 迁移 next/025：探头型号可读名
            "farm.sensor_template_model_names(text[])",
            # 迁移 next/026：盒子报废时隔离网关认证
            "farm.collection_scrap_gateway(uuid,uuid)",
            # 迁移 next/144：换一台新盒子
            "farm.device_replacement_allowed()", "farm.device_replacement_rename(uuid)",
            "farm.screen_followed_channels(uuid,jsonb)",
            # 迁移 next/143：盒子设置和实际接线差什么
            "farm.collection_box_configuration_gap(uuid)",
            # 迁移 next/142：取下只有登记计划的探头时，取它的计划起点和全部通道
            "farm.collection_probe_plan_span(uuid)",
            # 迁移 next/146：盒子接入凭据什么时候到期
            "farm.gateway_credential_expiry()",
            # 迁移 next/045：锦鲤曲线快速读取（结果同 farm.iot_unit_telemetry 历史分段）
            "farm.koi_unit_telemetry(uuid,integer,bigint,bigint,uuid,text,integer)",
            # 迁移 next/047：全平台“详细用药”开关读取（缺了启动即报错，不静默当关）
            "farm.pathogen_drug_detail_enabled()",
            # 迁移 next/090、092：病虫害拍照识别。四张表运行角色没有表权限（全部经这些函数读写），
            # 所以不进上面要求 SELECT 的表清单。
            "farm.kb_recognition_member()",
            "farm.kb_recognition_create(uuid,text,uuid,text,text,text,jsonb,text)",
            "farm.kb_recognition_retry(text,uuid,uuid,text,text,text)",
            "farm.kb_recognition_get(text,uuid)",
            "farm.kb_recognition_list(text,boolean,jsonb,jsonb,integer)",
            "farm.kb_recognition_add_review(text,uuid,uuid,text,jsonb,text)",
            "farm.kb_recognition_asset_visible(text,uuid)",
            "farm.kb_recognition_claim(text[])",
            "farm.kb_recognition_transition(uuid,uuid,text,jsonb)",
            "farm.kb_recognition_export_rows(uuid,timestamp with time zone,timestamp with time zone)",
            # 迁移 next/153：每日存证摘要的补算和核对
            "farm.camera_evidence_seal(integer)", "farm.camera_evidence_check(date)",
        ]
        if connection.execute(
            "SELECT coalesce(bool_and(to_regprocedure(name) IS NOT NULL AND "
            "has_function_privilege(current_user,to_regprocedure(name),'EXECUTE')),false) "
            "FROM unnest(%s::text[]) AS required(name)", (functions,),
        ).fetchone()[0] is not True:
            raise RuntimeError("FARM_IOT_READ_CONTRACT_REQUIRED")
        # 139 的旧稿不返回型号内容，名字参数一样，上面查不出来
        if connection.execute(
            "SELECT to_regprocedure('iot.runtime_metric_reference(jsonb)') IS NOT NULL "
            "AND EXISTS(SELECT 1 FROM pg_proc WHERE oid=to_regprocedure('farm.sensor_platform_models()') "
            "AND 'canonical_template'=ANY(proargnames))"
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
        if connection.execute(
            "SELECT coalesce("
            "EXISTS(SELECT 1 FROM pg_attribute WHERE attrelid=to_regclass('farm.lab_extraction_jobs') "
            "AND attname='preflight_failures' AND atttypid='integer'::regtype "
            "AND attnotnull AND atthasdef AND NOT attisdropped "
            "AND EXISTS(SELECT 1 FROM pg_attrdef WHERE adrelid=attrelid AND adnum=attnum "
            "AND pg_get_expr(adbin,adrelid)='0')) AND "
            "EXISTS(SELECT 1 FROM pg_attribute WHERE attrelid=to_regclass('farm.lab_extraction_jobs') "
            "AND attname='preflight_retry_at' AND atttypid='timestamptz'::regtype AND NOT attisdropped) AND "
            "EXISTS(SELECT 1 FROM pg_constraint WHERE conrelid=to_regclass('farm.lab_extraction_jobs') "
            "AND conname='lab_preflight_failures_bounded' AND contype='c' AND convalidated "
            "AND pg_get_constraintdef(oid)='CHECK (((preflight_failures >= 0) "
            "AND (preflight_failures <= attempts)))') AND "
            "EXISTS(SELECT 1 FROM pg_trigger WHERE tgrelid=to_regclass('farm.lab_extraction_jobs') "
            "AND tgname='lab_preflight_counter' AND NOT tgisinternal AND tgtype=19 "
            "AND tgenabled IN('O','A') AND tgfoid=to_regprocedure('farm.guard_lab_preflight_failures()')) "
            "AND (SELECT coalesce(bool_and(relrowsecurity AND relforcerowsecurity),false) "
            "FROM pg_class WHERE oid IN (to_regclass('farm.lab_external_settings'),"
            "to_regclass('farm.lab_external_setting_versions'))) "
            "AND NOT has_table_privilege(current_user,to_regclass('farm.lab_external_setting_versions'),"
            "'UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') "
            "AND EXISTS(SELECT 1 FROM pg_trigger WHERE tgrelid=to_regclass('farm.lab_extraction_jobs') "
            "AND tgname='lab_extraction_source' AND NOT tgisinternal AND tgtype=23 AND tgenabled IN('O','A') "
            "AND tgfoid=to_regprocedure('farm.guard_lab_extraction_source()')),false)"
        ).fetchone()[0] is not True:
            raise RuntimeError("FARM_LAB_PREFLIGHT_CONTRACT_REQUIRED")
        # 062：资料分类 / 归属四列与形状约束；缺了新代码的列表、大屏资料、保存都会逐个 500，启动时直接拒绝。
        if connection.execute(
            "SELECT coalesce((SELECT count(*) FROM pg_attribute WHERE attrelid=to_regclass('farm.lab_documents') "
            "AND attname IN('category','scope_level','station_ids','valid_until') AND NOT attisdropped)=4 "
            "AND EXISTS(SELECT 1 FROM pg_constraint WHERE conrelid=to_regclass('farm.lab_documents') "
            "AND conname='lab_document_scope_shape' AND contype='c'),false)"
        ).fetchone()[0] is not True:
            raise RuntimeError("FARM_LAB_DOCUMENT_CATEGORY_CONTRACT_REQUIRED")
        # 预警重做（005）：报告失效函数与两个触发器缺一个，报告就会悄悄不再随预警变化刷新；
        # 006：处理记录只增不改的触发器也一并核对。
        if connection.execute(
            "SELECT coalesce(to_regprocedure('farm.invalidate_quality_alerts()') IS NOT NULL "
            "AND (SELECT count(*) FROM pg_trigger WHERE tgrelid=to_regclass('farm.alerts') "
            "AND tgname IN('quality_report_alert_insert','quality_report_alert_update') "
            "AND NOT tgisinternal AND tgenabled IN('O','A') "
            "AND tgfoid=to_regprocedure('farm.invalidate_quality_alerts()'))=2 "
            "AND EXISTS(SELECT 1 FROM pg_trigger WHERE tgrelid=to_regclass('farm.alert_logs') "
            "AND tgname='alert_logs_append_only' AND NOT tgisinternal AND tgenabled IN('O','A') "
            "AND tgfoid=to_regprocedure('farm.alert_logs_append_only()')) "
            # 007：服务号绑定行的 AppID / 关注状态列
            "AND (SELECT count(*) FROM pg_attribute WHERE attrelid=to_regclass('farm.alert_channel_bindings') "
            "AND attname IN('appid','subscribed','checked_at') AND NOT attisdropped)=3,false)"
        ).fetchone()[0] is not True:
            raise RuntimeError("FARM_ALERT_REPORT_TRIGGER_CONTRACT_REQUIRED")
        # 迁移 next/046：锦鲤鱼的视频（照片表加 media_kind 等四列）。新代码先于 046 上线时，
        # 所有公司的媒体访问都会 500，所以缺列直接拒绝启动。
        if connection.execute(
            "SELECT coalesce((SELECT count(*) FROM pg_attribute "
            "WHERE attrelid=to_regclass('farm.koi_fish_photos') "
            "AND attname IN('media_kind','duration_s','cover_asset_id','files_purged_at') "
            "AND NOT attisdropped)=4,false)"
        ).fetchone()[0] is not True:
            raise RuntimeError("FARM_KOI_FISH_VIDEO_CONTRACT_REQUIRED")
        # 迁移 next/048：锦鲤品相评分（评分表 + 评分服务状态函数）。新代码先于 048 上线时，
        # 鱼详情会因查评分表 / 调 farm.koi_score_service() 而 500，所以缺了直接拒绝启动。
        if connection.execute(
            "SELECT coalesce(to_regclass('farm.koi_photo_scores') IS NOT NULL "
            "AND to_regprocedure('farm.koi_score_service()') IS NOT NULL,false)"
        ).fetchone()[0] is not True:
            raise RuntimeError("FARM_KOI_SCORE_CONTRACT_REQUIRED")
        if acceptance == "true" and connection.execute(
            "SELECT coalesce(pg_has_role(current_user,to_regrole('huahai_lab_api_authority'),'MEMBER') "
            "AND NOT pg_has_role('huahai_farm_runtime',to_regrole('huahai_lab_api_authority'),'MEMBER') "
            "AND has_table_privilege(current_user,to_regclass('farm.lab_dispatch_authorizations'),'INSERT') "
            "AND NOT has_table_privilege('huahai_farm_runtime',"
            "to_regclass('farm.lab_dispatch_authorizations'),"
            "'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') "
            "AND NOT has_any_column_privilege('huahai_farm_runtime',"
            "to_regclass('farm.lab_dispatch_authorizations'),'INSERT,UPDATE') "
            "AND NOT has_table_privilege('huahai_farm_runtime','farm.lab_external_settings','INSERT,UPDATE') "
            "AND NOT has_any_column_privilege('huahai_farm_runtime',"
            "'farm.lab_external_settings','INSERT,UPDATE') "
            "AND EXISTS(SELECT 1 FROM pg_class WHERE oid=to_regclass('farm.lab_dispatch_authorizations') "
            "AND relrowsecurity AND relforcerowsecurity) "
            "AND EXISTS(SELECT 1 FROM pg_trigger "
            "WHERE tgrelid=to_regclass('farm.lab_dispatch_authorizations') "
            "AND tgname='lab_dispatch_authorization_source' AND NOT tgisinternal AND tgenabled IN('O','A') "
            "AND tgfoid=to_regprocedure('farm.guard_lab_dispatch_authorization()')) "
            "AND EXISTS(SELECT 1 FROM pg_trigger "
            "WHERE tgrelid=to_regclass('farm.lab_dispatch_authorizations') "
            "AND tgname='immutable_history' AND NOT tgisinternal AND tgenabled IN('O','A') "
            "AND tgfoid=to_regprocedure('farm.reject_history_mutation()')),false)"
        ).fetchone()[0] is not True:
            raise RuntimeError("后台资料受理权限或数据库结构未就绪")
        if connected:
            from .lab_dispatch_results import require_contract

            require_contract(connection)
    return FarmService(
        PostgresFarmRepository(connect, metric_catalog_loader=load_farm_metric_catalog),
        private_storage_root=storage, camera_storage_root=camera_storage_root(), iot_reader=FarmIotReader(connect),
        load_alert_provider_from_environment=False,
        # 预警的服务号/短信通道只在 API 与通知任务里启用；其他任务不读这些私密文件。
        load_alert_channels_from_environment=task in {None, "notifications"},
        lab_dispatch_authority=acceptance == "true",
        lab_dispatch_receipts=connected, lab_dispatch_status=dispatch_status,
        # 预警列表游标签名密钥：由已配置的数据库口令按用途单独派生（域分离），重启 / 多进程一致，不新增配置
        alert_cursor_key=hmac.new(password.encode(), b"huahai-farm-alert-cursor-v1", hashlib.sha256).digest(),
        **provider_options(
            load_alert_provider_from_environment=load_alert_provider_from_environment, task=task,
        ),
    )
