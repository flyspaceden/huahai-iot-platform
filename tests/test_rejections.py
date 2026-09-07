from __future__ import annotations

from huahai_iot.rejections import PostgresRejectionSink


class _Cursor:
    def __init__(self, owner) -> None:
        self.owner = owner

    def execute(self, query, params) -> None:
        self.owner.executed = (query, params)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        return None


class _Connection:
    def __init__(self) -> None:
        self.executed = None
        self.committed = False
        self.rolled_back = False
        self.closed = False

    def cursor(self):
        return _Cursor(self)

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True

    def close(self) -> None:
        self.closed = True


def test_rejection_sink_persists_hash_descriptor_not_raw_packet() -> None:
    connection = _Connection()
    sink = PostgresRejectionSink(lambda: connection)
    raw = '{"password":"must-not-be-stored"}\n'

    sink.record(raw, reason_code="invalid_json", remote_address="10.0.0.8")

    query, params = connection.executed
    assert "INSERT INTO iot.ingest_rejections" in query
    assert params[1] == "invalid_json"
    assert params[2].startswith("sha256=")
    assert "must-not-be-stored" not in params[2]
    assert params[3] == "10.0.0.8"
    assert connection.committed is True
    assert connection.closed is True


def test_rejection_sink_discards_non_ip_remote_label() -> None:
    connection = _Connection()
    sink = PostgresRejectionSink(lambda: connection)

    sink.record("bad\n", reason_code="invalid_json", remote_address="testclient")

    assert connection.executed[1][3] is None
