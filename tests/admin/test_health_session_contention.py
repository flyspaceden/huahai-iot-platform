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


# ---- 磁盘一项：照片存放目录的真实容量检查（八成警告、九成严重，只在健康页显示） ----

def fake_statvfs(used_percent, *, total_blocks=1000, frsize=4096):
    """造一个“已用 used_percent%、无保留块”的假 statvfs 结果。"""
    used = total_blocks * used_percent // 100
    free = total_blocks - used
    def statvfs(path):
        return SimpleNamespace(f_blocks=total_blocks, f_bfree=free, f_bavail=free, f_frsize=frsize)
    return statvfs


DISK_AT = datetime(2026, 11, 26, 8, 0, tzinfo=UTC)


def test_disk_below_eighty_percent_is_healthy(tmp_path):
    from huahai_iot_admin.postgres_operations import disk_component

    row = disk_component(tmp_path, DISK_AT, statvfs=fake_statvfs(79))
    assert row["component"] == "disk"
    assert row["status"] == "HEALTHY"
    assert row["reason_code"] == "DISK_USAGE_OK"
    assert row["checked_at"] == DISK_AT.isoformat()
    assert row["evidence"] == {"used_percent": 79, "free_bytes": 210 * 4096, "total_bytes": 1000 * 4096}
    assert str(tmp_path) not in str(row)


def test_disk_at_eighty_percent_needs_attention(tmp_path):
    from huahai_iot_admin.postgres_operations import disk_component

    row = disk_component(tmp_path, DISK_AT, statvfs=fake_statvfs(80))
    assert row["status"] == "ATTENTION"
    assert row["reason_code"] == "DISK_USAGE_HIGH"
    assert row["evidence"]["used_percent"] == 80
    assert "80%" in row["message"]
    assert str(tmp_path) not in str(row)


def test_disk_at_ninety_percent_is_critical(tmp_path):
    from huahai_iot_admin.postgres_operations import disk_component

    row = disk_component(tmp_path, DISK_AT, statvfs=fake_statvfs(90))
    assert row["status"] == "ATTENTION"
    assert row["reason_code"] == "DISK_USAGE_CRITICAL"
    assert row["evidence"]["used_percent"] == 90
    assert "严重" in row["message"]


def test_disk_probe_error_is_unverified_without_leaking_path(tmp_path):
    from huahai_iot_admin.postgres_operations import disk_component

    def broken(path):
        raise OSError(f"cannot stat {path}")

    row = disk_component(tmp_path, DISK_AT, statvfs=broken)
    assert row["status"] == "UNVERIFIED"
    assert row["reason_code"] == "DISK_PROBE_FAILED"
    assert row["evidence"] == {}
    assert str(tmp_path) not in str(row)


def test_disk_without_storage_root_keeps_previous_placeholder():
    from huahai_iot_admin.postgres_operations import disk_component

    assert disk_component(None, DISK_AT) == {
        "component": "disk",
        "status": "UNVERIFIED",
        "reason_code": "DISK_PROBE_NOT_CONFIGURED",
        "checked_at": DISK_AT.isoformat(),
        "evidence": {},
    }


def test_health_snapshot_uses_configured_storage_root_for_disk(tmp_path, monkeypatch):
    from huahai_iot_admin import postgres_operations

    monkeypatch.setattr(postgres_operations.os, "statvfs", fake_statvfs(85))
    repository, _ = probe_repository(psycopg.errors.QueryCanceled("unused"), failure_stage="none")
    rows = repository.system_health_snapshot(checked_at=DISK_AT, disk_root=tmp_path)
    disk = next(row for row in rows if row["component"] == "disk")
    assert disk["status"] == "ATTENTION" and disk["reason_code"] == "DISK_USAGE_HIGH"
    unconfigured = repository.system_health_snapshot(checked_at=DISK_AT)
    assert next(row for row in unconfigured if row["component"] == "disk")["reason_code"] == "DISK_PROBE_NOT_CONFIGURED"


def test_health_route_passes_farm_storage_root_to_disk_probe(tmp_path):
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient

    from huahai_iot_admin.models import SystemRole
    from huahai_iot_admin.operations import install_operations_routes

    seen = []

    class Repo:
        def system_health_snapshot(self, **kwargs):
            seen.append(kwargs)
            return []

    def build(disk_root):
        app = FastAPI()
        principal = SimpleNamespace(user=SimpleNamespace(
            roles={SystemRole.PLATFORM_SUPER_ADMIN}, organization_scopes=(), user_id="u"))
        install_operations_routes(
            app, repo=Repo(), clock=lambda: DISK_AT,
            authenticated_dependency=Depends(lambda: principal),
            success=lambda request, value: value, api_error=RuntimeError,
            record_event=lambda *a, **k: None,
            can_access_organization=lambda *a: True, can_access_station=lambda *a: True,
            **({} if disk_root is None else {"disk_root": disk_root}),
        )
        return TestClient(app)

    assert build(tmp_path).get("/api/iot/admin/v1/system/health").status_code == 200
    assert build(None).get("/api/iot/admin/v1/system/health").status_code == 200
    assert seen == [{"checked_at": DISK_AT, "disk_root": tmp_path}, {"checked_at": DISK_AT}]
