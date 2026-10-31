from contextlib import contextmanager

import pytest

from huahai_iot_farm.lab_dispatch_queue import pending


@pytest.mark.parametrize("identity", [None, {"allowed": False, "rolsuper": False, "rolbypassrls": False},
    {"allowed": True, "rolsuper": True, "rolbypassrls": False},
    {"allowed": True, "rolsuper": False, "rolbypassrls": True}])
def test_no_source_lookup_for_untrusted_or_elevated_database_identity(identity):
    queries = []

    class Connection:
        def execute(self, query):
            queries.append(query)
            return self

        def fetchone(self):
            return identity

    @contextmanager
    def connection():
        yield Connection()

    with pytest.raises(RuntimeError, match="独立的受限读取身份"):
        pending(connection)
    assert queries[0] == "SET TRANSACTION READ ONLY"
    assert not any("lab_dispatch_pending()" in query for query in queries)


def test_only_approved_read_function_is_called_without_worker_supplied_scope():
    queries, accepted = [], [{"job_id": "accepted-job", "guard_state": "UNKNOWN_STOP"}]

    class Connection:
        def execute(self, query):
            queries.append(query)
            return self

        def fetchone(self):
            return {"allowed": True, "rolsuper": False, "rolbypassrls": False}

        def fetchall(self):
            return accepted

    @contextmanager
    def connection():
        yield Connection()

    assert pending(connection) == accepted
    assert queries[-1] == "SELECT * FROM farm.lab_dispatch_pending()"
    assert all(query.startswith(("SELECT ", "SET TRANSACTION READ ONLY")) for query in queries)
