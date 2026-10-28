"""无演示资料的首次安装补充；历史函数体和后叠校验不得被降级。"""

import hashlib
import os
from pathlib import Path

import psycopg
import pytest

from huahai_iot_farm.runtime import protected_file

ROOT = Path(__file__).resolve().parents[2]
BOOTSTRAP = ROOT / "sql/postgresql/bootstrap/001_sensor_state_without_demo.sql"
LEGACY = ROOT / "sql/postgresql/migrations/016_demo_multisite_test_metadata.sql"
BODY_SHA = "da1cf192103bfa59f13ed5a7da8c7099ea160e62ff640e0c5d62bfd52289dc92"
OLD_BODY_SHA = "2648611174d65b48a6932afa3005cb7295a5b8e8972273b129d7fc3c2766c8e0"


def function_body(text):
    tail = text.split("CREATE OR REPLACE FUNCTION iot.enforce_sensor_state()", 1)[1]
    return tail.split("AS $$", 1)[1].split("$$;", 1)[0]


def test_clean_install_preserves_exact_legacy_calibration_and_state_logic():
    actual, original = function_body(BOOTSTRAP.read_text()), function_body(LEGACY.read_text())
    assert actual == original
    assert hashlib.sha256(actual.encode()).hexdigest() == BODY_SHA
    assert "SECURITY INVOKER" in BOOTSTRAP.read_text()


def test_schema_only_supplement_never_installs_fixed_demo_business_or_credentials():
    text = BOOTSTRAP.read_text()
    assert "INSERT INTO iam.schema_migrations" in text
    assert "VALUES('bootstrap_001_sensor_state_without_demo'" in text
    assert "INSERT INTO iot." not in text and "UPDATE iot." not in text
    assert "GRANT " not in text and "00000000-0000-0000-0000-" not in text


def test_installed_successor_guard_is_rejected_without_any_database_write():
    names = ("HUAI_FARM_CLEAN_BOOTSTRAP_OWNER_DSN_FILE", "HUAI_FARM_CLEAN_BOOTSTRAP_PASSWORD_FILE")
    if not all(os.getenv(name) for name in names):
        pytest.skip("仅显式指定本轮独立实例时运行真实SQL拒回退检查")
    dsn = protected_file(names[0], maximum_bytes=4096).decode().strip()
    password = protected_file(names[1], maximum_bytes=4096).decode().strip()
    config = psycopg.conninfo.conninfo_to_dict(dsn)
    assert config == {"host": "127.0.0.1", "port": "55527", "dbname": "readiness_primary", "user": "postgres"}
    query = ("SELECT p.oid,pg_get_userbyid(p.proowner),p.proacl::text,p.prosecdef,p.proconfig,"
             "encode(public.digest(p.prosrc,'sha256'),'hex') FROM pg_proc p "
             "WHERE p.oid='iot.enforce_sensor_state()'::regprocedure")
    with psycopg.connect(dsn, password=password, autocommit=True, connect_timeout=3) as connection:
        assert connection.execute("SELECT current_database(),current_user").fetchone() == (
            "readiness_primary", "postgres",
        )
        before = connection.execute(query).fetchone()
        assert before and before[-1] not in {BODY_SHA, OLD_BODY_SHA}
        table_exists = connection.execute("SELECT to_regclass('iot.simple_device_management') IS NOT NULL")
        assert table_exists.fetchone()[0]
        raw = BOOTSTRAP.read_text()
        assert raw.count("\nBEGIN;") == raw.count("\nCOMMIT;") == 1
        body = raw.replace("\nBEGIN;", "", 1).rsplit("\nCOMMIT;", 1)[0]
        with (
            pytest.raises(psycopg.errors.RaiseException, match="禁止覆盖或回退后叠校验"),
            connection.transaction(),
        ):
            connection.execute("SET TRANSACTION READ ONLY")
            connection.execute(body, prepare=False)
        assert connection.execute(query).fetchone() == before
