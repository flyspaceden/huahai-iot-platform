import importlib.util
from pathlib import Path
from unittest.mock import Mock

import pytest

spec = importlib.util.spec_from_file_location(
    "real_case_prepare", Path(__file__).parents[1] / "scripts/prepare_real_case_test_database.py"
)
prepare = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prepare)


@pytest.mark.parametrize(
    "dsn",
    [
        "host=localhost hostaddr=198.51.100.1 dbname=huahai_real_cases_test_dummy",
        "host=198.51.100.1 dbname=huahai_real_cases_test_dummy",
        "host=127.0.0.1 dbname=huahai_iot",
    ],
)
def test_preparer_never_connects_to_remote_or_production_names(monkeypatch, dsn):
    connect = Mock()
    monkeypatch.setattr(prepare.psycopg, "connect", connect)
    monkeypatch.setenv("REAL_CASE_TEST_DSN", dsn)
    with pytest.raises(RuntimeError, match="DISPOSABLE_LOCAL"):
        prepare.prepare()
    connect.assert_not_called()


def test_preparer_pins_loopback_and_rejects_any_existing_user_table(monkeypatch):
    db = Mock()
    db.execute.return_value.fetchone.return_value = [True]
    context = Mock()
    context.__enter__ = Mock(return_value=db)
    context.__exit__ = Mock(return_value=False)
    connect = Mock(return_value=context)
    monkeypatch.setattr(prepare.psycopg, "connect", connect)
    monkeypatch.setenv("REAL_CASE_TEST_DSN", "host=localhost dbname=huahai_real_cases_test_dummy")
    with pytest.raises(RuntimeError, match="EMPTY_DATABASE"):
        prepare.prepare()
    assert connect.call_args.kwargs["hostaddr"] == "127.0.0.1"
    assert db.execute.call_count == 1
    assert "pg_class" in db.execute.call_args.args[0] and "'iam'" in db.execute.call_args.args[0]
