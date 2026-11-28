"""全平台“详细用药”开关农事侧读取：只有明确 true 才算开；出错按关闭，串行化冲突 / 死锁照常抛出。"""

from contextlib import nullcontext
from types import SimpleNamespace

import psycopg
import pytest

from huahai_iot_farm import drug_detail_switch


def tx_returning(value=None, error=None):
    seen = []

    def one(sql, params=()):
        seen.append(sql)
        if error is not None:
            raise error
        return value

    return SimpleNamespace(one=one, connection=SimpleNamespace(transaction=nullcontext)), seen


@pytest.mark.parametrize(
    ("row", "expected"),
    [({"enabled": True}, True), ({"enabled": False}, False), (None, False), ({"enabled": "true"}, False)],
)
def test_enabled_reads_function_and_only_true_counts(row, expected):
    tx, seen = tx_returning(row)
    assert drug_detail_switch.enabled(tx) is expected
    assert seen == ["SELECT farm.pathogen_drug_detail_enabled() AS enabled"]


def test_ordinary_database_error_is_treated_as_off(caplog):
    tx, _ = tx_returning(error=psycopg.errors.UndefinedFunction("missing"))
    assert drug_detail_switch.enabled(tx) is False
    assert "按关闭处理" in caplog.text


@pytest.mark.parametrize(
    "error", [psycopg.errors.SerializationFailure("retry"), psycopg.errors.DeadlockDetected("retry")]
)
def test_serialization_conflicts_are_raised(error):
    tx, _ = tx_returning(error=error)
    with pytest.raises(type(error)):
        drug_detail_switch.enabled(tx)


def test_works_without_connection_attribute():
    assert drug_detail_switch.enabled(SimpleNamespace(one=lambda sql, params=(): {"enabled": True})) is True
