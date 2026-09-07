import pytest

from huahai_iot.config import Settings


def test_default_settings_are_local_demo(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in tuple(__import__("os").environ):
        if key.startswith("HUAI_"):
            monkeypatch.delenv(key, raising=False)
    settings = Settings.from_env()
    assert settings.environment == "demo"
    assert settings.storage_backend == "memory"
    assert settings.api_host == "127.0.0.1"
    assert settings.allow_test_source is True


def test_production_disables_test_source_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HUAI_ENV", "production")
    _configure_database_env(monkeypatch)
    monkeypatch.delenv("HUAI_ALLOW_TEST_SOURCE", raising=False)
    assert Settings.from_env().allow_test_source is False


def test_invalid_backend_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HUAI_STORAGE_BACKEND", "magic")
    with pytest.raises(ValueError, match="memory or database"):
        Settings.from_env()


def test_unknown_environment_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HUAI_ENV", "prod")
    with pytest.raises(ValueError, match="demo, test, or production"):
        Settings.from_env()


def test_production_cannot_reenable_test_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HUAI_ENV", "production")
    _configure_database_env(monkeypatch)
    monkeypatch.setenv("HUAI_ALLOW_TEST_SOURCE", "true")
    with pytest.raises(ValueError, match="cannot enable"):
        Settings.from_env()


def test_production_cannot_enable_demo_generator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HUAI_ENV", "production")
    _configure_database_env(monkeypatch)
    monkeypatch.setenv("HUAI_ALLOW_TEST_SOURCE", "false")
    monkeypatch.setenv("HUAI_DEMO_GENERATOR_ENABLED", "true")
    with pytest.raises(ValueError, match="production cannot enable"):
        Settings.from_env()


def test_demo_generator_requires_test_source_and_known_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HUAI_DEMO_GENERATOR_ENABLED", "true")
    monkeypatch.setenv("HUAI_ALLOW_TEST_SOURCE", "false")
    with pytest.raises(ValueError, match="requires HUAI_ALLOW_TEST_SOURCE"):
        Settings.from_env()

    monkeypatch.setenv("HUAI_ALLOW_TEST_SOURCE", "true")
    monkeypatch.setenv("HUAI_DEMO_GENERATOR_PROFILE", "invented")
    with pytest.raises(ValueError, match="must be aquaculture or multi_site"):
        Settings.from_env()

    monkeypatch.setenv("HUAI_DEMO_GENERATOR_PROFILE", "multi_site")
    assert Settings.from_env().demo_generator_profile == "multi_site"


def _configure_database_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HUAI_STORAGE_BACKEND", "database")
    monkeypatch.setenv("HUAI_POSTGRES_DSN", "host=127.0.0.1 dbname=huahai_iot")
    monkeypatch.setenv("HUAI_POSTGRES_PASSWORD_FILE", "/protected/postgres.secret")
    monkeypatch.setenv("HUAI_TDENGINE_URL", "http://127.0.0.1:6041")
    monkeypatch.setenv("HUAI_TDENGINE_PASSWORD_FILE", "/protected/td.secret")


def test_production_rejects_memory_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HUAI_ENV", "production")
    monkeypatch.setenv("HUAI_STORAGE_BACKEND", "memory")
    with pytest.raises(ValueError, match="requires.*database"):
        Settings.from_env()


def test_direct_settings_construction_cannot_bypass_production_invariants() -> None:
    with pytest.raises(ValueError, match="production requires database"):
        Settings(
            environment="production",
            api_host="127.0.0.1",
            api_port=8080,
            tcp_host="127.0.0.1",
            tcp_port=10010,
            max_jsonl_bytes=16_384,
            storage_backend="memory",
            postgres_dsn=None,
            tdengine_url=None,
            tdengine_database="huahai_telemetry",
            allow_test_source=True,
        )


def test_test_tcp_cannot_bind_wildcard() -> None:
    with pytest.raises(ValueError, match="loopback-only"):
        Settings(
            environment="demo",
            api_host="127.0.0.1",
            api_port=8080,
            tcp_host="0.0.0.0",
            tcp_port=10010,
            max_jsonl_bytes=16_384,
            storage_backend="memory",
            postgres_dsn=None,
            tdengine_url=None,
            tdengine_database="huahai_telemetry",
            allow_test_source=True,
        )


def test_database_backend_requires_both_connections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HUAI_STORAGE_BACKEND", "database")
    monkeypatch.setenv("HUAI_POSTGRES_DSN", "postgresql://configured")
    monkeypatch.delenv("HUAI_TDENGINE_URL", raising=False)
    with pytest.raises(ValueError, match="requires"):
        Settings.from_env()


def test_control_api_requires_file_backed_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HUAI_ENABLE_CONTROL_API", "true")
    monkeypatch.delenv("HUAI_ADMIN_TOKEN_FILE", raising=False)
    with pytest.raises(ValueError, match="ADMIN_TOKEN_FILE"):
        Settings.from_env()


def test_database_settings_require_file_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HUAI_STORAGE_BACKEND", "database")
    monkeypatch.setenv("HUAI_POSTGRES_DSN", "host=127.0.0.1 dbname=huahai_iot")
    monkeypatch.setenv("HUAI_TDENGINE_URL", "http://127.0.0.1:6041")
    monkeypatch.delenv("HUAI_POSTGRES_PASSWORD_FILE", raising=False)
    with pytest.raises(ValueError, match="POSTGRES_PASSWORD_FILE"):
        Settings.from_env()


def test_database_mode_control_api_is_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HUAI_STORAGE_BACKEND", "database")
    monkeypatch.setenv("HUAI_POSTGRES_DSN", "host=127.0.0.1 dbname=huahai_iot")
    monkeypatch.setenv("HUAI_POSTGRES_PASSWORD_FILE", "/protected/postgres.secret")
    monkeypatch.setenv("HUAI_TDENGINE_URL", "http://127.0.0.1:6041")
    monkeypatch.setenv("HUAI_TDENGINE_PASSWORD_FILE", "/protected/td.secret")
    monkeypatch.setenv("HUAI_ENABLE_CONTROL_API", "true")
    monkeypatch.setenv("HUAI_ADMIN_TOKEN_FILE", "/protected/admin.secret")
    with pytest.raises(ValueError, match="database control API is disabled"):
        Settings.from_env()
