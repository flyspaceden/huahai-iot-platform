"""Composition root for the PostgreSQL-inbox/TDengine database runtime."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .catalog import PostgresCatalog
from .config import Settings
from .database import PostgresInbox, TDengineRestQuery, TDengineRestWriter
from .metadata import PostgresMetadataResolver, PostgresObservationEventWriter
from .persistent_repository import DatabaseTelemetryRepository
from .rejections import PostgresRejectionSink
from .worker import TelemetryWorker


@dataclass(frozen=True, slots=True)
class DatabaseRuntime:
    repository: DatabaseTelemetryRepository
    inbox: PostgresInbox
    worker: TelemetryWorker
    rejection_sink: PostgresRejectionSink


def read_secret_file(path: str | None, *, label: str) -> str:
    if not path:
        raise RuntimeError(f"{label} secret file is not configured")
    secret_path = Path(path)
    try:
        value = secret_path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise RuntimeError(f"unable to read {label} secret file") from exc
    if secret_path.stat().st_mode & 0o077:
        raise RuntimeError(f"{label} secret file must not be group/world accessible")
    if not 32 <= len(value) <= 256 or "\x00" in value or "\n" in value or "\r" in value:
        raise RuntimeError(f"{label} secret file has an invalid value")
    return value


def postgres_connection_factory(dsn: str, password_file: str | None):
    if not dsn or not dsn.strip():
        raise RuntimeError("PostgreSQL DSN is not configured")
    password = read_secret_file(password_file, label="PostgreSQL runtime password")
    try:
        from psycopg.conninfo import conninfo_to_dict

        parsed = conninfo_to_dict(dsn)
    except Exception as exc:
        raise RuntimeError("PostgreSQL DSN is invalid") from exc
    if parsed.get("password"):
        raise RuntimeError(
            "PostgreSQL password must come from HUAI_POSTGRES_PASSWORD_FILE"
        )

    def connect():
        import psycopg

        return psycopg.connect(dsn, password=password)

    return connect


def build_database_runtime(settings: Settings) -> DatabaseRuntime:
    if settings.storage_backend != "database":
        raise RuntimeError("database runtime requires HUAI_STORAGE_BACKEND=database")
    if not settings.tdengine_url:
        raise RuntimeError("TDengine URL is not configured")
    connection_factory = postgres_connection_factory(
        settings.postgres_dsn or "",
        settings.postgres_password_file,
    )
    if settings.mqtt_enabled:
        base_connection_factory = connection_factory

        def connection_factory():
            connection = base_connection_factory()
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET huahai.mqtt_worker = 'on'")
                connection.commit()
                return connection
            except Exception:
                connection.close()
                raise
    tdengine_password = read_secret_file(
        settings.tdengine_password_file,
        label="TDengine password",
    )
    auth = (settings.tdengine_username, tdengine_password)
    inbox = PostgresInbox(connection_factory)
    query = TDengineRestQuery(
        settings.tdengine_url,
        auth=auth,
        database=settings.tdengine_database,
    )
    repository = DatabaseTelemetryRepository(
        inbox,
        query,
        catalog=PostgresCatalog(connection_factory),
    )
    resolver = PostgresMetadataResolver(connection_factory)
    if settings.mqtt_enabled:
        from .mqtt_storage import FrozenMQTTBindingResolver

        resolver = FrozenMQTTBindingResolver(connection_factory, resolver)
    worker = TelemetryWorker(
        inbox,
        TDengineRestWriter(
            settings.tdengine_url,
            auth=auth,
            database=settings.tdengine_database,
        ),
        resolver,
        event_writer=PostgresObservationEventWriter(connection_factory),
    )
    return DatabaseRuntime(
        repository=repository,
        inbox=inbox,
        worker=worker,
        rejection_sink=PostgresRejectionSink(connection_factory),
    )


__all__ = [
    "DatabaseRuntime",
    "build_database_runtime",
    "postgres_connection_factory",
    "read_secret_file",
]
