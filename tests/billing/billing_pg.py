"""收费服务（billing 区）数据库测试的共用夹具。

前提：本地专用测试库（scripts/dev/live_test_db.sh up，写好 .local/farm-dev/owner-dsn）。
每个用例在一个事务里执行 110（去掉 BEGIN/COMMIT），产出连接，结束整体回滚，不在库里留下任何东西。"""

import hashlib
import secrets
from pathlib import Path

import psycopg
import pytest

ROOT = Path(__file__).resolve().parents[2]
OWNER_DSN_FILE = ROOT / ".local/farm-dev/owner-dsn"
MIGRATION = "sql/baseline/next/110_billing_core.sql"


def strip_transaction(text):
    return "\n".join(line for line in text.splitlines() if line.strip() not in {"BEGIN;", "COMMIT;"})


def apply(connection, relative_sql_path):
    connection.execute(strip_transaction((ROOT / relative_sql_path).read_text()))


@pytest.fixture
def billing_db():
    if not OWNER_DSN_FILE.exists():
        pytest.skip("专用本地PostgreSQL未配置")
    with psycopg.connect(OWNER_DSN_FILE.read_text().strip()) as connection:
        assert connection.info.dbname == "huahai_farm_local_20261015"
        assert connection.info.host == "127.0.0.1"
        try:
            apply(connection, MIGRATION)
            yield connection
        finally:
            connection.rollback()


def register(connection, caller, scope):
    """以属主身份登记调用方，返回令牌的 sha256（函数的第一个参数）。"""
    digest = hashlib.sha256(secrets.token_hex(32).encode()).hexdigest()
    connection.execute("SELECT billing.register_caller(%s,'IOT',%s,%s)", (caller, scope, digest))
    return digest


def as_service(connection):
    connection.execute("SET LOCAL ROLE huahai_billing_service")
