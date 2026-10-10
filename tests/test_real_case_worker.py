from unittest.mock import patch

from huahai_iot import real_case_worker


class Database:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def execute(self, sql, args=()):
        assert "statement_timeout" in sql or sql == "SELECT service_rpc.pond_case_jobs(%s)"
        return self

    def fetchone(self):
        return [["first", "second"]]


def test_one_failing_pond_does_not_block_remaining_ponds():
    calls = []

    def evaluate(connect, id):
        calls.append(id)
        if id == "first":
            raise ValueError("test-only")
        return 1

    with patch.object(real_case_worker, "process_profile", evaluate):
        assert real_case_worker.process_once(Database) == 1
    assert calls == ["first", "second"]
