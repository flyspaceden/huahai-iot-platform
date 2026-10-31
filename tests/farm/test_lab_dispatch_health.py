import socket
import threading
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from huahai_iot_farm import lab_dispatch_health as health
from huahai_iot_farm import lab_source_handoff as source


@pytest.mark.parametrize('state,caller,publisher,expected', [
    (True, 21001, 21002, True), (False, 21001, 21002, False),
    (True, 999, 21002, False), (True, 21001, 999, False),
])
def test_live_status_requires_peer_identities_and_readiness(monkeypatch, state, caller, publisher, expected):
    seen = []
    with TemporaryDirectory(prefix='lab-health-', dir='/tmp') as directory:
        path = Path(directory).resolve() / 's'
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(path))
        listener.listen(1)
        def serve():
            with listener, listener.accept()[0] as connection, suppress(OSError):
                health.handle(connection, client_uid=21001,
                              readiness=lambda: seen.append('probe') or state)
        thread = threading.Thread(target=serve)
        monkeypatch.setattr(health, 'peer_uid', lambda *_: caller
                            if threading.current_thread() is thread else publisher)
        thread.start()
        try:
            assert health.available(path, expected_uid=21002) is expected
        finally:
            thread.join(4)
            assert not thread.is_alive()
    if caller != 21001 or publisher != 21002:
        assert not seen


def test_source_probe_checks_database_identity_without_reading_any_original(monkeypatch):
    first, second = socket.socketpair()
    queries = []
    class Database:
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def execute(self, sql):
            queries.append(sql)
            return self
        def fetchone(self): return {'allowed': True, 'rolsuper': False, 'rolbypassrls': False}
    monkeypatch.setattr(source, 'peer_uid', lambda *_: 21002)
    monkeypatch.setattr(source, 'snapshot', lambda *_: pytest.fail('探针不能读取原件'))
    def serve():
        with second:
            source.handle(second, egress_uid=21002, connect_factory=Database, storage=None)
    thread = threading.Thread(target=serve)
    thread.start()
    with first:
        source._send_json(first, {'check': True})
        assert source._receive_json(first, 128) == {'ok': True}
    thread.join(4)
    assert queries[0] == 'SET TRANSACTION READ ONLY'
    assert len(queries) == 2 and 'pg_roles' in queries[1]


def test_absent_status_socket_is_unavailable_without_exceptions(tmp_path):
    assert health.available(tmp_path / 'missing', expected_uid=21002) is False
