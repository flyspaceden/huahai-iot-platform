"""独立indexer连接/执行协议；全部零网络。"""

from contextlib import nullcontext

import pytest

from huahai_iot_farm.history_projection_worker import (
    WorkerConfigurationError,
    connection_settings,
    process_once,
)


@pytest.fixture
def private_dsn(tmp_path, monkeypatch):
    for key in (
        "PGHOST",
        "PGPORT",
        "PGDATABASE",
        "PGUSER",
        "PGSERVICE",
        "PGSERVICEFILE",
        "PGOPTIONS",
        "PGHOSTADDR",
    ):
        monkeypatch.delenv(key, raising=False)
    path = tmp_path / "indexer.dsn"
    path.write_text(
        "host=127.0.0.1 port=55241 dbname=huahai_pre_release_20261107 user=huahai_history_indexer"
    )
    path.chmod(0o600)
    return path


def test_private_indexer_dsn_is_pinned_without_loading_providers(private_dsn):
    value = connection_settings(private_dsn)
    assert value["hostaddr"] == "127.0.0.1" and value["user"] == "huahai_history_indexer"
    assert value["dbname"] == "huahai_pre_release_20261107" and value["port"] == "55241"


@pytest.mark.parametrize(
    "key,value",
    [
        ("PGSERVICE", "remote"),
        ("PGOPTIONS", "-c role=owner"),
        ("PGHOSTADDR", "192.0.2.1"),
        ("PGDATABASE", "other"),
    ],
)
def test_environment_cannot_redirect_indexer(private_dsn, monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    with pytest.raises(WorkerConfigurationError):
        connection_settings(private_dsn)


@pytest.mark.parametrize(
    "change",
    [
        "user=huahai_owner",
        "host=192.0.2.1",
        "hostaddr=192.0.2.1",
        "options='-c role=huahai_owner'",
        "service=remote",
        "port=5432",
    ],
)
def test_dsn_cannot_escape_role_or_exact_local_target(private_dsn, change):
    key = change.split("=", 1)[0]
    base = {
        "host": "127.0.0.1",
        "port": "55241",
        "dbname": "huahai_pre_release_20261107",
        "user": "huahai_history_indexer",
    }
    base.pop(key, None)
    private_dsn.write_text(" ".join(f"{k}={v}" for k, v in base.items()) + " " + change)
    with pytest.raises(WorkerConfigurationError):
        connection_settings(private_dsn)


def test_world_readable_or_symlinked_dsn_is_rejected(private_dsn):
    private_dsn.chmod(0o644)
    with pytest.raises(WorkerConfigurationError):
        connection_settings(private_dsn)
    private_dsn.chmod(0o600)
    link = private_dsn.with_name("linked.dsn")
    link.symlink_to(private_dsn)
    with pytest.raises(WorkerConfigurationError):
        connection_settings(link)


class Connection:
    def __init__(self, role=("huahai_history_indexer", "huahai_history_indexer")):
        self.role = role
        self.calls = []

    def transaction(self):
        return nullcontext()

    def execute(self, statement, params=()):
        self.calls.append((statement, params))
        value = (
            self.role
            if "session_user" in statement
            else (
                {
                    "state": "READY",
                    "processed": 8,
                    "queued": 0,
                    "errors": 0,
                    "contract_hash": "a" * 64,
                    "private_event_ids": ["not public"],
                },
            )
        )
        return type("Cursor", (), {"fetchone": lambda self: value})()


def test_worker_only_executes_bounded_process_rpc_and_whitelists_result():
    connection = Connection()
    result = process_once(connection, 8)
    assert "private_event_ids" not in result and result["processed"] == 8
    assert connection.calls[-1] == ("SELECT farm.history_process_batch(%s)", (8,))
    assert len(connection.calls) == 4


def test_owner_or_set_role_connection_cannot_be_used_as_the_service_login():
    connection = Connection(("huahai_owner", "huahai_history_indexer"))
    with pytest.raises(WorkerConfigurationError):
        process_once(connection)
    assert len(connection.calls) == 1


@pytest.mark.parametrize("size", [True, 0, 33, 1.5])
def test_bad_batch_size_never_opens_transaction(size):
    connection = Connection()
    with pytest.raises(WorkerConfigurationError):
        process_once(connection, size)
    assert not connection.calls
