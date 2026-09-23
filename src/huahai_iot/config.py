"""环境变量配置；不读取或记录任何明文密钥。"""

from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    value = int(raw)
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return value


@dataclass(frozen=True, slots=True)
class Settings:
    environment: str
    api_host: str
    api_port: int
    tcp_host: str
    tcp_port: int
    max_jsonl_bytes: int
    storage_backend: str
    postgres_dsn: str | None
    tdengine_url: str | None
    tdengine_database: str
    allow_test_source: bool
    demo_generator_enabled: bool = False
    demo_generator_profile: str = "aquaculture"
    demo_generator_tick_seconds: int = 5
    test_ingest_token_file: str | None = None
    postgres_password_file: str | None = None
    tdengine_username: str = "root"
    tdengine_password_file: str | None = None
    worker_poll_seconds: int = 1
    enable_control_api: bool = False
    admin_token_file: str | None = None
    admin_subject: str = "demo-admin"
    tcp_idle_timeout_seconds: int = 30
    tcp_max_connections: int = 100
    tcp_max_messages_per_minute: int = 600
    mqtt_enabled: bool = False
    public_dashboard_enabled: bool = True

    def __post_init__(self) -> None:
        if self.environment not in {"demo", "test", "production"}:
            raise ValueError("environment must be demo, test, or production")
        if self.storage_backend not in {"memory", "database"}:
            raise ValueError("storage_backend must be memory or database")
        if self.environment == "production":
            if self.storage_backend != "database":
                raise ValueError("production requires database storage")
            if self.allow_test_source:
                raise ValueError("production cannot enable TEST_GENERATOR ingestion")
            if self.demo_generator_enabled:
                raise ValueError("production cannot enable the demo generator")
        if self.demo_generator_enabled and not self.allow_test_source:
            raise ValueError("demo generator requires TEST_GENERATOR ingestion")
        if self.demo_generator_profile not in {"aquaculture", "multi_site"}:
            raise ValueError("demo generator profile must be aquaculture or multi_site")
        if self.storage_backend == "database":
            if not self.postgres_dsn or not self.postgres_password_file:
                raise ValueError("database storage requires PostgreSQL configuration")
            if not self.tdengine_url or not self.tdengine_password_file:
                raise ValueError("database storage requires TDengine configuration")
            if self.enable_control_api:
                raise ValueError("database control API requires persistent domain adapters")
        if self.enable_control_api and not self.admin_token_file:
            raise ValueError("control API requires an admin token file")
        if self.allow_test_source:
            try:
                tcp_address = ipaddress.ip_address(self.tcp_host)
            except ValueError as exc:
                raise ValueError("test TCP host must be a loopback IP address") from exc
            if not tcp_address.is_loopback:
                raise ValueError("test TCP host must be loopback-only")
        for field_name in (
            "api_port",
            "tcp_port",
            "max_jsonl_bytes",
            "worker_poll_seconds",
            "demo_generator_tick_seconds",
            "tcp_idle_timeout_seconds",
            "tcp_max_connections",
            "tcp_max_messages_per_minute",
        ):
            value = getattr(self, field_name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{field_name} must be a positive integer")

    @classmethod
    def from_env(cls) -> Settings:
        backend = os.getenv("HUAI_STORAGE_BACKEND", "memory").strip().lower()
        if backend not in {"memory", "database"}:
            raise ValueError("HUAI_STORAGE_BACKEND must be memory or database")
        environment = os.getenv("HUAI_ENV", "demo").strip().lower()
        if environment not in {"demo", "test", "production"}:
            raise ValueError("HUAI_ENV must be demo, test, or production")
        if environment == "production" and backend != "database":
            raise ValueError("production requires HUAI_STORAGE_BACKEND=database")
        allow_test_source = _env_bool(
            "HUAI_ALLOW_TEST_SOURCE", environment != "production"
        )
        if environment == "production" and allow_test_source:
            raise ValueError("production cannot enable TEST_GENERATOR ingestion")
        demo_generator_enabled = _env_bool("HUAI_DEMO_GENERATOR_ENABLED", False)
        if environment == "production" and demo_generator_enabled:
            raise ValueError("production cannot enable the demo generator")
        if demo_generator_enabled and not allow_test_source:
            raise ValueError("demo generator requires HUAI_ALLOW_TEST_SOURCE=true")
        demo_generator_profile = os.getenv(
            "HUAI_DEMO_GENERATOR_PROFILE", "aquaculture"
        ).strip().lower()
        if demo_generator_profile not in {"aquaculture", "multi_site"}:
            raise ValueError("HUAI_DEMO_GENERATOR_PROFILE must be aquaculture or multi_site")
        enable_control_api = _env_bool("HUAI_ENABLE_CONTROL_API", False)
        admin_token_file = os.getenv("HUAI_ADMIN_TOKEN_FILE") or None
        if enable_control_api and not admin_token_file:
            raise ValueError(
                "HUAI_ADMIN_TOKEN_FILE is required when control API is enabled"
            )
        postgres_dsn = os.getenv("HUAI_POSTGRES_DSN") or None
        postgres_password_file = os.getenv("HUAI_POSTGRES_PASSWORD_FILE") or None
        tdengine_url = os.getenv("HUAI_TDENGINE_URL") or None
        if backend == "database" and (not postgres_dsn or not tdengine_url):
            raise ValueError(
                "database backend requires HUAI_POSTGRES_DSN and HUAI_TDENGINE_URL"
            )
        if backend == "database" and not postgres_password_file:
            raise ValueError(
                "database backend requires HUAI_POSTGRES_PASSWORD_FILE"
            )
        tdengine_username = os.getenv("HUAI_TDENGINE_USERNAME", "root").strip()
        tdengine_password_file = os.getenv("HUAI_TDENGINE_PASSWORD_FILE") or None
        if backend == "database" and (
            not tdengine_username or not tdengine_password_file
        ):
            raise ValueError(
                "database backend requires HUAI_TDENGINE_USERNAME and "
                "HUAI_TDENGINE_PASSWORD_FILE"
            )
        if backend == "database" and enable_control_api:
            raise ValueError(
                "database control API is disabled until advice, calibration, and "
                "feeding transactions have persistent adapters"
            )
        return cls(
            environment=environment,
            mqtt_enabled=_env_bool("HUAI_MQTT_ENABLED", False),
            api_host=os.getenv("HUAI_API_HOST", "127.0.0.1"),
            api_port=_env_int("HUAI_API_PORT", 8080),
            tcp_host=os.getenv("HUAI_TCP_HOST", "127.0.0.1"),
            tcp_port=_env_int("HUAI_TCP_PORT", 10010),
            max_jsonl_bytes=_env_int("HUAI_MAX_JSONL_BYTES", 16_384, 256),
            storage_backend=backend,
            postgres_dsn=postgres_dsn,
            postgres_password_file=postgres_password_file,
            tdengine_url=tdengine_url,
            tdengine_database=os.getenv("HUAI_TDENGINE_DATABASE", "huahai_telemetry"),
            allow_test_source=allow_test_source,
            demo_generator_enabled=demo_generator_enabled,
            demo_generator_profile=demo_generator_profile,
            demo_generator_tick_seconds=_env_int(
                "HUAI_DEMO_GENERATOR_TICK_SECONDS", 5
            ),
            test_ingest_token_file=os.getenv("HUAI_TEST_INGEST_TOKEN_FILE") or None,
            tdengine_username=tdengine_username,
            tdengine_password_file=tdengine_password_file,
            worker_poll_seconds=_env_int("HUAI_WORKER_POLL_SECONDS", 1),
            public_dashboard_enabled=_env_bool("HUAI_PUBLIC_DASHBOARD_ENABLED", environment != "production"),
            enable_control_api=enable_control_api,
            admin_token_file=admin_token_file,
            admin_subject=os.getenv("HUAI_ADMIN_SUBJECT", "demo-admin"),
            tcp_idle_timeout_seconds=_env_int("HUAI_TCP_IDLE_TIMEOUT_SECONDS", 30),
            tcp_max_connections=_env_int("HUAI_TCP_MAX_CONNECTIONS", 100),
            tcp_max_messages_per_minute=_env_int(
                "HUAI_TCP_MAX_MESSAGES_PER_MINUTE", 600
            ),
        )
