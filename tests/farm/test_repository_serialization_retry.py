"""有限事务重试避开同批写入重撞，仍保持原上下文和三次预算。"""

from types import SimpleNamespace

import psycopg
import pytest

from huahai_iot_farm import repository
from huahai_iot_farm.repository import FarmError, PostgresFarmRepository


def harness(monkeypatch, failure, *, stage="body"):
    connections, waits, operations = [], [], []

    class Connection:
        active = False

        def __enter__(self):
            self.active = True
            return self

        def execute(self, sql, params=None):
            operations.append((sql, params))

        def __exit__(self, kind, error, traceback):
            self.active = False
            if kind is None and stage == "commit" and len(connections) <= failure[0]:
                raise failure[1]()

    def connect():
        connection = Connection()
        connections.append(connection)
        return connection

    def sleep(delay):
        assert not any(connection.active for connection in connections)
        waits.append(delay)

    # 安装在原模块已导入的标准库；旧实现没有导入time/random也能先验证红例。
    monkeypatch.setattr(repository, "time", SimpleNamespace(sleep=sleep), raising=False)
    monkeypatch.setattr(repository, "random", SimpleNamespace(uniform=lambda lower, upper: (lower + upper) / 2), raising=False)
    repo = PostgresFarmRepository(connect)
    calls = []

    def operation(tx):
        calls.append((tx.actor, tx.org))
        if stage == "body" and len(connections) <= failure[0]:
            raise failure[1]()
        return {"saved": True}

    return repo, operation, connections, waits, calls, operations


@pytest.mark.parametrize("error", [psycopg.errors.SerializationFailure, psycopg.errors.DeadlockDetected])
@pytest.mark.parametrize("stage", ["body", "commit"])
def test_transient_conflicts_wait_after_rollback_then_retry_same_context(monkeypatch, error, stage):
    repo, operation, connections, waits, calls, operations = harness(monkeypatch, (2, error), stage=stage)
    assert repo.run("actor-1", None, operation, token_hash="same-token", admin_id="same-admin") == {"saved": True}
    assert len(connections) == 3 and calls == [("actor-1", None)] * 3
    assert waits == pytest.approx([0.15, 0.3])
    assert all(sql == "SET TRANSACTION ISOLATION LEVEL SERIALIZABLE" for sql, _ in operations[::3])
    assert [params for sql, params in operations if "farm.actor_id" in sql] == [
        ("actor-1", "", "same-token", "same-admin"),
    ] * 3


def test_retry_budget_stays_three_and_no_sleep_after_exhaustion(monkeypatch):
    repo, operation, connections, waits, calls, _ = harness(monkeypatch, (10, psycopg.errors.SerializationFailure))
    with pytest.raises(FarmError) as caught:
        repo.run("actor-1", None, operation)
    assert (caught.value.code, caught.value.status) == ("RETRYABLE_UNAVAILABLE", 503)
    assert len(connections) == len(calls) == 3
    assert waits == pytest.approx([0.15, 0.3])


@pytest.mark.parametrize("error", [psycopg.OperationalError, psycopg.errors.UniqueViolation, psycopg.errors.CheckViolation])
@pytest.mark.parametrize("stage", ["body", "commit"])
def test_nonserialization_errors_do_not_start_an_extra_attempt(monkeypatch, error, stage):
    repo, operation, connections, waits, _, _ = harness(monkeypatch, (10, error), stage=stage)
    with pytest.raises(FarmError):
        repo.run("actor-1", None, operation)
    assert len(connections) == 1 and waits == []


def test_business_conflict_does_not_repeat_operation(monkeypatch):
    repo, _, connections, waits, _, _ = harness(monkeypatch, (0, psycopg.errors.SerializationFailure))

    def conflict(tx):
        raise FarmError("VERSION_CONFLICT", "资料已更新，请核对", 409)

    with pytest.raises(FarmError) as caught:
        repo.run("actor-1", None, conflict)
    assert caught.value.code == "VERSION_CONFLICT" and caught.value.status == 409
    assert len(connections) == 1 and waits == []


def test_successful_read_only_has_no_delay_and_keeps_read_committed(monkeypatch):
    repo, operation, connections, waits, _, operations = harness(monkeypatch, (0, psycopg.errors.SerializationFailure))
    assert repo.run("actor-1", None, operation, read_only=True) == {"saved": True}
    assert len(connections) == 1 and waits == []
    assert operations[0][0] == "SET TRANSACTION ISOLATION LEVEL READ COMMITTED READ ONLY"
