"""健康探针不能把正常的并发管理会话锁等待误报为系统故障。"""
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
from datetime import UTC, datetime
from threading import Event
from types import SimpleNamespace

import psycopg
import pytest
from test_mqtt_admin_postgres import actor_repo
from test_mqtt_admin_postgres import db as db

from huahai_iot_admin.postgres_repository import PostgresAdminRepository
from huahai_iot_admin.metadata_repository import MetadataRepositoryError


def probe_repository(error, *, failure_stage="probe"):
    statements = []

    @contextmanager
    def connect():
        if failure_stage == "connect":
            raise error

        def execute(statement, params=None):
            statements.append(statement)
            is_probe = statement.startswith("SELECT admin_rpc.postgres_operations_health")
            is_authentication = statement.startswith("SELECT iam.authorize_request")
            is_budget = statement.startswith("SET LOCAL")
            if (failure_stage == "probe" and is_probe
                    or failure_stage == "authentication" and is_authentication
                    or failure_stage == "budget" and is_budget):
                raise error
            return SimpleNamespace(fetchone=lambda: ({"worker_queue": {}},))

        yield SimpleNamespace(execute=execute)
        if failure_stage == "transaction_exit":
            raise error

    repository = PostgresAdminRepository(connect_factory=connect)
    repository._current_token_hash.set("isolated-health-test-token")
    return repository, statements


@pytest.mark.parametrize("error_type", [psycopg.errors.QueryCanceled, psycopg.errors.LockNotAvailable])
def test_probe_timeout_returns_unverified_dependencies_without_rejecting_request(error_type):
    repository, statements = probe_repository(error_type("private database diagnostic"))
    checked_at = datetime(2026, 11, 7, tzinfo=UTC)
    rows = repository.system_health_snapshot(checked_at=checked_at)
    assert [row["component"] for row in rows] == ["api", "postgresql", "tdengine", "worker", "disk", "backup"]
    assert rows[0]["status"] == "HEALTHY"
    assert rows[0]["reason_code"] == "PROCESS_RESPONDING"
    assert all(row["status"] == "UNVERIFIED" for row in rows[1:])
    assert all(row["reason_code"] == "HEALTH_PROBE_TIMEOUT" for row in rows[1:])
    assert all(row["message"] == "健康检查超时，请重试" for row in rows[1:])
    assert all(row["checked_at"] == checked_at.isoformat() and row["evidence"] == {} for row in rows)
    assert "private database diagnostic" not in str(rows)
    assert "iam.authorize_request" in statements[0]
    assert statements[1:3] == ["SET LOCAL statement_timeout = '3000ms'", "SET LOCAL lock_timeout = '1000ms'"]


@pytest.mark.parametrize("error_type", [psycopg.errors.QueryCanceled, psycopg.errors.LockNotAvailable])
def test_authentication_timeout_is_not_treated_as_probe_timeout(error_type):
    repository, statements = probe_repository(error_type("authentication did not complete"), failure_stage="authentication")
    with pytest.raises(MetadataRepositoryError) as error:
        repository.system_health_snapshot(checked_at=datetime.now(UTC))
    assert error.value.reason_code == "DATABASE_OPERATION_REJECTED"
    assert len(statements) == 1


def test_other_probe_database_error_is_still_rejected():
    repository, _ = probe_repository(psycopg.errors.UndefinedFunction("function does not exist"))
    with pytest.raises(MetadataRepositoryError) as error:
        repository.system_health_snapshot(checked_at=datetime.now(UTC))
    assert error.value.reason_code == "DATABASE_OPERATION_REJECTED"


@pytest.mark.parametrize("failure_stage", ["connect", "budget", "transaction_exit"])
@pytest.mark.parametrize("error_type", [psycopg.errors.QueryCanceled, psycopg.errors.LockNotAvailable])
def test_timeouts_outside_probe_query_are_not_downgraded(failure_stage, error_type):
    repository, _ = probe_repository(error_type("timeout outside health query"), failure_stage=failure_stage)
    with pytest.raises(MetadataRepositoryError) as error:
        repository.system_health_snapshot(checked_at=datetime.now(UTC))
    assert error.value.reason_code == "DATABASE_OPERATION_REJECTED"


def test_missing_session_is_rejected_before_connecting():
    repository, statements = probe_repository(psycopg.errors.QueryCanceled("unused"))
    repository._current_token_hash.set(None)
    with pytest.raises(MetadataRepositoryError) as error:
        repository.system_health_snapshot(checked_at=datetime.now(UTC))
    assert error.value.status_code == 401
    assert error.value.reason_code == "AUTH_SESSION_REQUIRED"
    assert statements == []


def test_health_probe_waits_for_same_session_read_then_keeps_probe_budgets(db):
    mqtt, _, _ = actor_repo(db, role='AUDITOR')
    token = mqtt.repository._current_token_hash.get()
    connected = Event()
    @contextmanager
    def connect():
        with psycopg.connect(db[1]) as connection:
            connected.set()
            def execute(statement, params=None):
                if 'SELECT admin_rpc.postgres_operations_health' in statement:
                    assert connection.execute('SHOW statement_timeout').fetchone()[0] == '3s'
                    assert connection.execute('SHOW lock_timeout').fetchone()[0] == '1s'
                return connection.execute(statement, params)
            yield SimpleNamespace(execute=execute)
    repo = PostgresAdminRepository(connect_factory=connect)
    repo._current_token_hash.set(token)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with psycopg.connect(db[0]) as lock:
            lock.execute('SELECT session_id FROM iam.admin_sessions WHERE token_hash=%s FOR UPDATE', (token,))
            future = pool.submit(
                copy_context().run, lambda: repo.system_health_snapshot(checked_at=datetime.now(UTC))
            )
            assert connected.wait(5)
            time.sleep(1.3)
            assert not future.done(), '健康探针不应在会话锁等待1秒时失败'
        rows = future.result(timeout=6)
    assert next(row for row in rows if row['component']=='postgresql')['status']=='HEALTHY'
    with psycopg.connect(db[1]) as connection:
        assert connection.execute("SHOW lock_timeout").fetchone()[0] != '1s'
