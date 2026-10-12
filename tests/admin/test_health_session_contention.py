"""健康探针不能把正常的并发管理会话锁等待误报为系统故障。"""
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
from datetime import UTC, datetime
from threading import Event
from types import SimpleNamespace

import psycopg
from test_mqtt_admin_postgres import actor_repo
from test_mqtt_admin_postgres import db as db

from huahai_iot_admin.postgres_repository import PostgresAdminRepository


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
