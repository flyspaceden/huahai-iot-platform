"""生产装配契约使用替身连接，不访问数据库、微信或设备。"""

from types import SimpleNamespace

import pytest

from huahai_iot_admin import production
from huahai_iot_admin.function_permissions import PostgresFunctionPermissionStore
from huahai_iot_admin.repository import InMemoryAdminRepository
from huahai_iot_admin.runtime_metric_catalog import load_farm_metric_catalog
from huahai_iot_farm import alert_notifications
from huahai_iot_farm.service import FarmService

ADMIN_DSN = "host=127.0.0.1 port=55461 dbname=huahai_farm_audit_pond_alerts_startup user=huahai_admin_login"
FARM_DSN = ADMIN_DSN.replace("huahai_admin_login", "huahai_farm_runtime")
IDENTITY = ("huahai_farm_runtime", "huahai_farm_runtime", "huahai_farm_audit_pond_alerts_startup",
            False, False, False, False, False, "on", False, False)


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    for key in ("PGSERVICE", "PGHOSTADDR", "PGOPTIONS", "HUAI_FARM_ALLOW_REMOTE",
                "HUAI_FARM_ALERT_SETTINGS_FILE", "HUAI_FARM_WECHAT_LOGIN_FILE",
                "HUAI_FARM_LAB_ACCEPTANCE_AUTHORITY", "HUAI_FARM_LAB_DISPATCH_CONNECTED",
                "HUAI_FARM_LAB_STATUS_SOCKET", "HUAI_FARM_LAB_EGRESS_UID"):
        monkeypatch.delenv(key, raising=False)

    def secret(name, value):
        path = tmp_path / name
        path.write_text(value)
        path.chmod(0o600)
        return path

    dsn_path = secret("farm.dsn", FARM_DSN)
    password_path = secret("farm.password", "fixture-password")
    storage = tmp_path / "private"
    storage.mkdir(mode=0o700)
    monkeypatch.setenv("HUAI_FARM_ENABLED", "true")
    monkeypatch.setenv("HUAI_FARM_POSTGRES_DSN_FILE", str(dsn_path))
    monkeypatch.setenv("HUAI_FARM_POSTGRES_PASSWORD_FILE", str(password_path))
    monkeypatch.setenv("HUAI_FARM_PRIVATE_STORAGE_ROOT", str(storage))
    scene = SimpleNamespace(identity=IDENTITY, tables=True, functions=True, permissions=True, preflight=True,
                            acceptance_authority=True, receipt_contract=True,
                            missing_tables=set(), cycle_lifecycle=True, alert_report_trigger=True,
                            koi_fish_video=True, koi_score=True, lab_category=True,
                            queries=[], connections=[], rpc=[], dsn=dsn_path, password=password_path,
                            storage=storage)

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute(self, sql, parameters=()):
            scene.queries.append((sql, parameters))
            assert sql.startswith(("SELECT ", "SET TRANSACTION READ ONLY"))
            if "SELECT current_user" in sql:
                value = scene.identity
            elif "lab_dispatch_authorization_source" in sql:
                value = (scene.acceptance_authority,)
            elif "lab_dispatch_in_flight" in sql:
                value = (scene.receipt_contract,)
            elif "lab_document_scope_shape" in sql:
                value = (scene.lab_category,)
            elif "lab_preflight_counter" in sql:
                value = (scene.preflight,)
            elif "koi_score_service" in sql:
                value = (scene.koi_score,)
            elif "koi_fish_photos" in sql and "media_kind" in sql:
                value = (scene.koi_fish_video,)
            elif "quality_report_alert_update" in sql:
                value = (scene.alert_report_trigger,)
            elif "FROM pg_trigger" in sql and "farm.cycle_lifecycle_events" in sql:
                value = (scene.cycle_lifecycle,)
            elif "to_regclass" in sql:
                value = (scene.tables and not (scene.missing_tables & set(parameters[0])),)
            else:
                value = (scene.functions,)
            return SimpleNamespace(fetchone=lambda: value)

    def connect(dsn, **kwargs):
        scene.connections.append((dsn, kwargs))
        return Connection()

    repo = InMemoryAdminRepository.demo()
    repo._protected_rpc = lambda *_args, **_kwargs: None

    def rpc(sql, parameters=()):
        scene.rpc.append((sql, parameters))
        return scene.permissions

    repo._rpc = rpc
    scene.repository = repo
    monkeypatch.setattr(production.psycopg, "connect", connect)
    return scene


def build(scene, **kwargs):
    return production.build_farm_runtime(
        scene.repository, admin_database_dsn=ADMIN_DSN,
        load_alert_provider_from_environment=False, **kwargs,
    )


def test_explicit_acceptance_authority_uses_separate_api_database_identity(runtime, monkeypatch):
    monkeypatch.setenv("HUAI_FARM_LAB_ACCEPTANCE_AUTHORITY", "true")
    runtime.dsn.write_text(FARM_DSN.replace("huahai_farm_runtime", "huahai_farm_api"))
    runtime.identity = ("huahai_farm_api", "huahai_farm_api", *IDENTITY[2:])
    farm, _ = build(runtime)
    assert farm.lab_dispatch_authority is True
    query = next(sql for sql, _ in runtime.queries if "lab_dispatch_authorization_source" in sql)
    assert "huahai_lab_api_authority" in query and "immutable_history" in query
    assert "has_any_column_privilege" in query and "relforcerowsecurity" in query


def test_acceptance_authority_cannot_reuse_worker_database_identity(runtime, monkeypatch):
    monkeypatch.setenv("HUAI_FARM_LAB_ACCEPTANCE_AUTHORITY", "true")
    with pytest.raises(RuntimeError, match="独立数据库身份"):
        build(runtime)
    assert not runtime.connections


def test_acceptance_authority_contract_missing_or_mutable_fails_startup(runtime, monkeypatch):
    monkeypatch.setenv("HUAI_FARM_LAB_ACCEPTANCE_AUTHORITY", "true")
    runtime.dsn.write_text(FARM_DSN.replace("huahai_farm_runtime", "huahai_farm_api"))
    runtime.identity = ("huahai_farm_api", "huahai_farm_api", *IDENTITY[2:])
    runtime.acceptance_authority = False
    with pytest.raises(RuntimeError, match="受理权限或数据库结构未就绪"):
        build(runtime)


def test_background_runtime_cannot_start_with_api_acceptance_authority(runtime, monkeypatch):
    from huahai_iot_farm.runtime import build_farm_service

    monkeypatch.setenv("HUAI_FARM_LAB_ACCEPTANCE_AUTHORITY", "true")
    with pytest.raises(RuntimeError, match="不能用于任务进程"):
        build_farm_service(task="lab-documents")
    assert not runtime.connections


def test_disabled_farm_does_not_read_private_files_or_connect(runtime, monkeypatch):
    monkeypatch.delenv("HUAI_FARM_ENABLED")
    monkeypatch.setenv("HUAI_FARM_POSTGRES_DSN_FILE", "/missing/do-not-read")
    assert build(runtime) == (None, None)
    assert production.build_farm_runtime(
        runtime.repository, admin_database_dsn="not parsed when disabled"
    ) == (None, None)
    assert runtime.connections == [] and runtime.rpc == []


@pytest.mark.parametrize("value", ["TRUE", "1", "enabled", ""])
def test_feature_flag_typo_fails_closed(runtime, monkeypatch, value):
    monkeypatch.setenv("HUAI_FARM_ENABLED", value)
    with pytest.raises(RuntimeError, match="HUAI_FARM_ENABLED"):
        build(runtime)
    assert runtime.connections == []


def test_enabled_builder_uses_separate_restricted_connection_and_admin_rpc_permissions(runtime, monkeypatch):
    monkeypatch.setattr(
        alert_notifications, "build_from_environment", lambda: pytest.fail("No provider expected")
    )
    farm, permissions = build(runtime)
    assert farm.repository.connect_factory is farm.iot_reader.connect_factory
    assert farm.repository.metric_catalog_loader is load_farm_metric_catalog
    assert farm.private_storage_root == runtime.storage
    assert farm.alert_notification_provider is None
    assert farm.local_test_mode is False
    assert isinstance(permissions.store, PostgresFunctionPermissionStore)
    assert permissions.store.repository is runtime.repository
    assert runtime.connections[0][0] == FARM_DSN
    assert runtime.connections[0][1] == {
        "password": "fixture-password", "autocommit": False, "connect_timeout": 3
    }
    assert runtime.queries[0][0] == "SET TRANSACTION READ ONLY"
    assert len(runtime.queries) == 12 and len(runtime.rpc) == 1
    tables, functions = runtime.queries[2][1][0], runtime.queries[3][1][0]
    assert {"farm.alert_rule_imports", "farm.alert_rule_import_segments",
            "farm.alert_rule_import_candidates", "farm.alert_rule_import_candidate_versions",
            "farm.alert_rule_source_references"} <= set(tables)
    assert "iot.runtime_metric_catalog()" in functions
    assert {"farm.alerts", "farm.alert_logs", "farm.alert_deliveries", "farm.alert_items",
            "farm.alert_recipients", "farm.alert_defaults", "farm.alert_channel_bindings",
            "farm.alert_evaluation_state", "farm.alert_test_sends", "farm.alert_evaluator_heartbeat"} <= set(tables)
    assert "farm.invalidate_quality_alerts()" in runtime.queries[9][0] and "quality_report_alert_update" in runtime.queries[9][0]
    assert {"farm.alert_seed_defaults(uuid)", "farm.alert_company_managers()",
            "farm.alert_subscription_remaining(uuid[],text,text)"} <= set(functions)
    assert {'farm.pond_source_stage_changes', 'farm.pond_source_stage_versions'} <= set(tables)
    assert {'farm.alert_point_profiles', 'farm.alert_point_profile_changes',
            'farm.alert_point_profile_versions'} <= set(tables)
    assert 'farm.alert_point_metadata(uuid,timestamp with time zone)' in functions
    assert ('farm.alert_weather_history_observations(uuid,uuid,bigint,timestamp with time zone,'
            'timestamp with time zone,integer)') in functions
    assert "farm.cycle_lifecycle_events" in tables
    lifecycle = runtime.queries[5][0]
    assert "'INSERT'" in lifecycle and "'UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER'" in lifecycle
    assert "has_any_column_privilege" in lifecycle and "tgtype=27" in lifecycle
    assert "current_setting('session_replication_role')='origin'" in lifecycle
    assert "farm.reject_history_mutation()" in lifecycle and "tgenabled IN('O','A')" in lifecycle
    assert 'iot.runtime_metric_reference(jsonb)' in runtime.queries[4][0]
    assert {"farm.wechat_identities", "farm.media_assets", "farm.pond_alert_outbox",
            "farm.pond_alert_subscriptions", "farm.pond_alert_deliveries",
            "farm.pond_map_jobs"} <= set(tables)
    assert {"farm.pond_map_claim(boolean,uuid)",
            "farm.pond_map_transition(uuid,uuid,text,jsonb)"} <= set(functions)


def test_builder_passes_mfa_policy_to_function_permissions(runtime):
    assert build(runtime)[1].require_mfa is True
    assert build(runtime, require_mfa=False)[1].require_mfa is False


def test_worker_service_uses_same_guards_without_admin_login_material(runtime):
    from huahai_iot_farm.runtime import build_farm_service

    farm = build_farm_service(load_alert_provider_from_environment=False)
    assert farm.repository.connect_factory is farm.iot_reader.connect_factory
    assert farm.local_test_mode is False
    assert runtime.rpc == []
    assert len(runtime.queries) == 12


def test_lab_contract_without_unused_verifier_is_not_a_startup_dependency(runtime):
    runtime.missing_tables.add("farm.lab_model_result_verifications")
    build(runtime)
    tables = runtime.queries[2][1][0]
    preflight = runtime.queries[7][0]
    assert "farm.lab_model_result_verifications" not in tables
    assert "farm.lab_model_result_verifications" not in preflight
    assert "huahai_lab_result_verifier" not in preflight
    assert "farm.lab_result_digest" not in preflight


@pytest.mark.parametrize("table", ["farm.lab_external_settings", "farm.lab_external_setting_versions"])
def test_missing_lab_external_settings_rejects_startup(runtime, table):
    runtime.missing_tables.add(table)
    with pytest.raises(RuntimeError, match="FARM_MIGRATION_CONTRACT_REQUIRED"):
        build(runtime)
    assert runtime.rpc == []


@pytest.mark.parametrize("guard", [
    "attname='preflight_failures'", "attname='preflight_retry_at'",
    "lab_preflight_failures_bounded", "farm.guard_lab_preflight_failures()",
    "farm.guard_lab_extraction_source()",
])
def test_missing_preflight_or_source_guard_rejects_startup(runtime, guard):
    runtime.preflight = False
    with pytest.raises(RuntimeError, match="FARM_LAB_PREFLIGHT_CONTRACT_REQUIRED"):
        build(runtime)
    query = next(query for query, _ in runtime.queries if "lab_preflight_counter" in query)
    assert guard in query
    assert runtime.rpc == []


def test_missing_lab_preflight_contract_rejects_startup(runtime):
    runtime.preflight = False
    with pytest.raises(RuntimeError, match="FARM_LAB_PREFLIGHT_CONTRACT_REQUIRED"):
        build(runtime)
    assert runtime.rpc == []


def test_missing_koi_monthly_reports_rejects_startup(runtime):
    runtime.missing_tables.add("farm.koi_monthly_reports")
    with pytest.raises(RuntimeError, match="FARM_MIGRATION_CONTRACT_REQUIRED"):
        build(runtime)
    assert runtime.rpc == []


def test_missing107_rejects_startup_before_constructing_business_service(runtime):
    runtime.missing_tables.add("farm.cycle_lifecycle_events")
    with pytest.raises(RuntimeError, match="FARM_MIGRATION_CONTRACT_REQUIRED"):
        build(runtime)
    assert runtime.rpc == []


def test_cycle_lifecycle_insert_privilege_or_immutable_trigger_missing_rejects_startup(runtime):
    runtime.cycle_lifecycle = False
    with pytest.raises(RuntimeError, match="FARM_CYCLE_LIFECYCLE_CONTRACT_REQUIRED"):
        build(runtime)
    assert runtime.rpc == []


def test_missing_alert_report_trigger_rejects_startup(runtime):
    runtime.alert_report_trigger = False
    with pytest.raises(RuntimeError, match="FARM_ALERT_REPORT_TRIGGER_CONTRACT_REQUIRED"):
        build(runtime)
    assert runtime.rpc == []


def test_missing_046_koi_fish_video_columns_rejects_startup(runtime):
    """新代码先于 046 上线（照片表没有 media_kind 等列）时启动即失败。"""
    runtime.koi_fish_video = False
    with pytest.raises(RuntimeError, match="FARM_KOI_FISH_VIDEO_CONTRACT_REQUIRED"):
        build(runtime)
    query = next(q for q, _ in runtime.queries if "koi_fish_photos" in q and "media_kind" in q)
    assert all(name in query for name in ("'media_kind'", "'duration_s'", "'cover_asset_id'",
                                          "'files_purged_at'"))
    assert runtime.rpc == []


def test_missing_048_koi_score_contract_rejects_startup(runtime):
    """新代码先于 048 上线（没有评分表或评分服务函数）时启动即失败。"""
    runtime.koi_score = False
    with pytest.raises(RuntimeError, match="FARM_KOI_SCORE_CONTRACT_REQUIRED"):
        build(runtime)
    query = next(q for q, _ in runtime.queries if "koi_score_service" in q)
    assert "farm.koi_photo_scores" in query and "farm.koi_score_service()" in query
    assert runtime.rpc == []


@pytest.mark.parametrize("key", ["HUAI_FARM_POSTGRES_DSN_FILE", "HUAI_FARM_POSTGRES_PASSWORD_FILE",
                                  "HUAI_FARM_PRIVATE_STORAGE_ROOT"])
def test_enabled_builder_requires_explicit_configuration(runtime, monkeypatch, key):
    monkeypatch.delenv(key)
    with pytest.raises(RuntimeError, match=key):
        build(runtime)
    assert runtime.connections == []


@pytest.mark.parametrize("change", ["user=huahai_admin_login", "dbname=other", "host=192.0.2.1",
    "password=forbidden", "passfile=/tmp/forbidden", "options=-crole=postgres", "hostaddr=192.0.2.2",
    "service=forbidden"])
def test_wrong_role_target_or_connection_overrides_are_rejected_before_connect(runtime, change):
    key = change.split("=", 1)[0]
    parts = [value for value in FARM_DSN.split() if not value.startswith(key + "=")]
    runtime.dsn.write_text(" ".join([*parts, change]))
    with pytest.raises(RuntimeError):
        build(runtime)
    assert runtime.connections == []


@pytest.mark.parametrize("override", ["hostaddr=192.0.2.2", "service=forbidden", "servicefile=/tmp/forbidden",
                                      "options=-csearch_path=other"])
def test_admin_connection_target_overrides_are_rejected_before_connect(runtime, override):
    with pytest.raises(RuntimeError):
        production.build_farm_runtime(
            runtime.repository, admin_database_dsn=ADMIN_DSN + " " + override,
            load_alert_provider_from_environment=False,
        )
    assert runtime.connections == [] and runtime.rpc == []


@pytest.mark.parametrize("key,value", [("host", "127.0.0.1,192.0.2.2"), ("port", "55461,5432"),
                                      ("dbname", "postgresql://192.0.2.2/other")])
def test_multi_host_and_nested_uri_do_not_qualify_as_a_shared_target(runtime, key, value):
    admin = " ".join(
        [*(part for part in ADMIN_DSN.split() if not part.startswith(key + "=")), key + "=" + value]
    )
    runtime.dsn.write_text(admin.replace("huahai_admin_login", "huahai_farm_runtime"))
    with pytest.raises(RuntimeError, match="one explicit database target"):
        production.build_farm_runtime(runtime.repository, admin_database_dsn=admin,
                                      load_alert_provider_from_environment=False)
    assert runtime.connections == [] and runtime.rpc == []


@pytest.mark.parametrize("key", ["PGSERVICE", "PGHOSTADDR", "PGOPTIONS"])
def test_inherited_connection_overrides_fail_closed(runtime, monkeypatch, key):
    monkeypatch.setenv(key, "forbidden")
    with pytest.raises(RuntimeError, match="inherit"):
        build(runtime)
    assert runtime.connections == []


@pytest.mark.parametrize("index,value", [(0, "postgres"), (1, "postgres"), (2, "other"),
    (3, True), (4, True), (5, True), (6, True), (7, True), (8, "off"), (9, True), (10, True)])
def test_actual_role_database_security_and_elevated_membership_are_checked(runtime, index, value):
    identity = list(IDENTITY)
    identity[index] = value
    runtime.identity = tuple(identity)
    with pytest.raises(RuntimeError, match="Farm runtime role"):
        build(runtime)
    assert len(runtime.queries) == 2


@pytest.mark.parametrize("item,reason", [("tables", "FARM_MIGRATION"), ("functions", "FARM_IOT_READ"),
                                         ("permissions", "FARM_FUNCTION_PERMISSION")])
def test_missing_migration_contract_fails_startup(runtime, item, reason):
    setattr(runtime, item, False)
    with pytest.raises(RuntimeError, match=reason):
        build(runtime)


def test_public_or_symlink_storage_and_public_secret_are_rejected(runtime, monkeypatch, tmp_path):
    runtime.storage.chmod(0o755)
    with pytest.raises(RuntimeError, match="private storage"):
        build(runtime)
    runtime.storage.chmod(0o700)
    link = tmp_path / "linked-storage"
    link.symlink_to(runtime.storage, target_is_directory=True)
    monkeypatch.setenv("HUAI_FARM_PRIVATE_STORAGE_ROOT", str(link))
    with pytest.raises(RuntimeError, match="private storage"):
        build(runtime)
    monkeypatch.setenv("HUAI_FARM_PRIVATE_STORAGE_ROOT", str(runtime.storage))
    runtime.dsn.chmod(0o644)
    with pytest.raises(RuntimeError, match="0600"):
        build(runtime)
    assert runtime.connections == []


def test_already_private_storage_can_be_read_only(runtime, monkeypatch):
    original = type(runtime.storage).chmod

    def chmod(path, *args, **kwargs):
        if path == runtime.storage:
            raise OSError("只读原件目录")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(type(runtime.storage), "chmod", chmod)
    farm, _ = build(runtime)
    assert farm.private_storage_root == runtime.storage


def test_remote_runtime_needs_explicit_opt_in_and_verified_tls(runtime, monkeypatch):
    remote_admin = ADMIN_DSN.replace("127.0.0.1", "db.example.invalid")
    remote_farm = FARM_DSN.replace("127.0.0.1", "db.example.invalid")
    runtime.dsn.write_text(remote_farm)
    with pytest.raises(RuntimeError, match="Remote farm"):
        production.build_farm_runtime(runtime.repository, admin_database_dsn=remote_admin)
    monkeypatch.setenv("HUAI_FARM_ALLOW_REMOTE", "true")
    with pytest.raises(RuntimeError, match="verify-full"):
        production.build_farm_runtime(runtime.repository, admin_database_dsn=remote_admin)
    runtime.dsn.write_text(remote_farm + " sslmode=verify-full")
    farm, _ = production.build_farm_runtime(runtime.repository, admin_database_dsn=remote_admin,
                                           load_alert_provider_from_environment=False)
    assert farm is not None


@pytest.mark.parametrize("load", [True, False])
def test_service_preserves_explicit_provider_and_default_environment_contract(tmp_path, monkeypatch, load):
    provider, calls = object(), []
    monkeypatch.setattr(alert_notifications, "build_from_environment", lambda: calls.append(True) or provider)
    explicit = FarmService(
        None, private_storage_root=tmp_path / "explicit", alert_notification_provider=provider,
        load_alert_provider_from_environment=load,
    )
    assert explicit.alert_notification_provider is provider and calls == []
    implicit = FarmService(None, private_storage_root=tmp_path / "implicit",
                           load_alert_provider_from_environment=load)
    assert implicit.alert_notification_provider is (provider if load else None)
    assert calls == ([True] if load else [])


def test_production_factory_injects_farm_and_permissions_without_weakening_https(runtime, monkeypatch):
    from huahai_iot import vision_provider
    from huahai_iot_admin import phone_runtime

    repo = runtime.repository
    repo.capabilities = {}
    repo.validate_contract = lambda: {"test": True}
    repo.aquaculture_available = lambda: False
    repo.disease_demo_available = lambda: False
    monkeypatch.setenv("HUAI_ADMIN_REPOSITORY", "postgresql")
    monkeypatch.setenv("HUAI_SCREENS_ENABLED", "true")
    for key in ("HUAI_SENSOR_CONFIG_ENABLED", "HUAI_SENSOR_DIAGNOSTIC_ENABLED", "HUAI_SENSOR_ADDRESS_ENABLED",
                "HUAI_DISEASE_DEMO_ENABLED", "HUAI_GATEWAY_ONBOARDING_ENABLED", "HUAI_ADMIN_READ_PROXY_URL",
                "HUAI_ADMIN_READ_PROXY_TOKEN_FILE", "HUAI_ADMIN_BILLING_URL", "HUAI_ADMIN_BILLING_TOKEN_FILE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(
        production, "_load_connection_material", lambda: (ADMIN_DSN, "fixture", {"test": "fixture"})
    )
    monkeypatch.setattr(production, "PostgresAdminRepository", lambda **_kwargs: repo)
    monkeypatch.setattr(vision_provider, "build_vision_provider_from_env", lambda: None)
    monkeypatch.setattr(phone_runtime, "load_phone_runtime", lambda **_kwargs: None)
    monkeypatch.setattr(alert_notifications, "build_from_environment", lambda: None)
    built, original = {}, production.build_farm_runtime

    def capture(*args, **kwargs):
        built["result"] = original(*args, **kwargs)
        return built["result"]

    monkeypatch.setattr(production, "build_farm_runtime", capture)
    app = production.create_production_admin_app()
    # 生产登录不要求验证器，功能权限同一开关。
    assert built["result"][1].require_mfa is False
    paths = app.openapi()["paths"]
    assert "/api/iot/admin/v1/screen-overview/pond-alerts" in paths
    assert "/api/iot/farm/v1/organizations/{organization_id}/bootstrap" in paths
    assert "/api/iot/admin/v1/resource-options/stations" in paths
    # 旧的按人功能权限读写接口已删除（第五期）。
    assert not any(path.endswith("/function-permissions") for path in paths)
    assert app.state.farm_service.iam_authenticator is not None
    settings = app.state.admin_settings
    assert settings.cookie_secure and not settings.allow_insecure_loopback
    assert settings.allowed_origins == frozenset({"https://iot-admin.huahainongke.com"})
    assert not settings.sensor_config_enabled and not settings.gateway_onboarding_enabled
    assert app.state.runtime_metric_catalog_installed
    assert any("admin_rpc.runtime_metric_catalog()" in sql for sql, _ in runtime.rpc)


def test_production_factory_starts_with_misconfigured_billing(runtime, monkeypatch, tmp_path):
    """收费服务配错（这里是令牌文件不存在）不拦 8081 启动；收费页面按未配置处理。"""
    from huahai_iot import vision_provider
    from huahai_iot_admin import phone_runtime

    repo = runtime.repository
    repo.capabilities = {}
    repo.validate_contract = lambda: {"test": True}
    repo.aquaculture_available = lambda: False
    repo.disease_demo_available = lambda: False
    monkeypatch.setenv("HUAI_ADMIN_REPOSITORY", "postgresql")
    for key in ("HUAI_SENSOR_CONFIG_ENABLED", "HUAI_SENSOR_DIAGNOSTIC_ENABLED", "HUAI_SENSOR_ADDRESS_ENABLED",
                "HUAI_DISEASE_DEMO_ENABLED", "HUAI_GATEWAY_ONBOARDING_ENABLED", "HUAI_ADMIN_READ_PROXY_URL",
                "HUAI_ADMIN_READ_PROXY_TOKEN_FILE", "HUAI_SCREENS_ENABLED"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HUAI_ADMIN_BILLING_URL", "http://127.0.0.1:8096")
    monkeypatch.setenv("HUAI_ADMIN_BILLING_TOKEN_FILE", str(tmp_path / "missing.token"))
    monkeypatch.setattr(
        production, "_load_connection_material", lambda: (ADMIN_DSN, "fixture", {"test": "fixture"})
    )
    monkeypatch.setattr(production, "PostgresAdminRepository", lambda **_kwargs: repo)
    monkeypatch.setattr(vision_provider, "build_vision_provider_from_env", lambda: None)
    monkeypatch.setattr(phone_runtime, "load_phone_runtime", lambda **_kwargs: None)
    monkeypatch.setattr(alert_notifications, "build_from_environment", lambda: None)
    seen, original = {}, production.create_admin_app

    def capture(**kwargs):
        seen["billing_client"] = kwargs.get("billing_client", "missing")
        return original(**kwargs)

    monkeypatch.setattr(production, "create_admin_app", capture)
    app = production.create_production_admin_app()
    assert seen["billing_client"] is None
    assert "/api/iot/admin/v1/billing/models" in app.openapi()["paths"]


def test_connected_receipts_require_independent_api_identity_and_contract(runtime, monkeypatch):
    monkeypatch.setenv('HUAI_FARM_LAB_DISPATCH_CONNECTED', 'true')
    with pytest.raises(RuntimeError, match='独立后台受理身份'):
        build(runtime)
    assert not runtime.connections
    monkeypatch.setenv('HUAI_FARM_LAB_ACCEPTANCE_AUTHORITY', 'true')
    runtime.dsn.write_text(FARM_DSN.replace('huahai_farm_runtime', 'huahai_farm_api'))
    runtime.identity = ('huahai_farm_api', 'huahai_farm_api', *IDENTITY[2:])
    monkeypatch.setenv('HUAI_FARM_LAB_STATUS_SOCKET', '/run/local-status.sock')
    monkeypatch.setenv('HUAI_FARM_LAB_EGRESS_UID', '21002')
    runtime.receipt_contract = False
    with pytest.raises(RuntimeError, match='识别回执'):
        build(runtime)
    runtime.receipt_contract = True
    service, _ = build(runtime)
    assert service.lab_dispatch_receipts and service.lab_document_provider is None
    assert callable(service.lab_dispatch_status)


def test_connected_worker_reads_receipts_without_a_model_provider_or_api_authority(runtime, monkeypatch):
    from huahai_iot_farm.runtime import build_farm_service

    monkeypatch.setenv('HUAI_FARM_LAB_DISPATCH_CONNECTED', 'true')
    service = build_farm_service(task='lab-documents')
    assert service.lab_dispatch_receipts and service.lab_document_provider is None
    assert service.lab_dispatch_authority is False and service.lab_dispatch_status is None


def test_alert_cursor_key_is_derived_not_random(runtime):
    """M10：预警游标密钥由已配置的数据库口令域分离派生：两次构建（≈重启 / 另一进程）相同，且不等于口令本身。"""
    import hashlib
    import hmac

    from huahai_iot_farm.runtime import build_farm_service

    first = build_farm_service(load_alert_provider_from_environment=False).alert_cursor_key
    second = build_farm_service(load_alert_provider_from_environment=False).alert_cursor_key
    expected = hmac.new(b"fixture-password", b"huahai-farm-alert-cursor-v1", hashlib.sha256).digest()
    assert first == second == expected and b"fixture-password" not in first


def test_missing062_lab_document_category_rejects_startup(runtime):
    runtime.lab_category = False
    with pytest.raises(RuntimeError, match="FARM_LAB_DOCUMENT_CATEGORY_CONTRACT_REQUIRED"):
        build(runtime)
    assert runtime.rpc == []
