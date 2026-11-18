"""专库验收须真实API LOGIN；纯守卫测试，不连接数据库。"""

import pytest
from test_opening_corrections_postgres import opening_scene


def configured(monkeypatch, tmp_path, user):
    for key in ("PGSERVICE", "PGHOSTADDR", "PGOPTIONS"):
        monkeypatch.delenv(key, raising=False)
    database = "huahai_farm_audit_photo_alias_delivery_20261108"
    for name, role in (("HUAI_FARM_REHEARSAL_OWNER_DSN_FILE", "owner"), ("HUAI_OPENING_API_DSN_FILE", user)):
        path = tmp_path / name
        path.write_text(f"host=127.0.0.1 port=55241 dbname={database} user={role}")
        monkeypatch.setenv(name, str(path))
    monkeypatch.setenv("HUAI_OPENING_AUDIT_DBNAME", database)
    monkeypatch.setenv("HUAI_FARM_REHEARSAL_PORT", "55241")


def test_runtime_only_fixture_is_rejected_before_connecting(monkeypatch, tmp_path):
    configured(monkeypatch, tmp_path, "huahai_farm_runtime")

    def forbidden(*_args, **_kwargs):
        raise AssertionError("connection must not be attempted")

    monkeypatch.setattr("psycopg.connect", forbidden)
    with pytest.raises(AssertionError, match="必须使用真实API LOGIN"):
        next(opening_scene.__wrapped__(tmp_path, None))


@pytest.mark.parametrize("proof", [
    ("huahai_farm_runtime", "huahai_farm_api", True, False, False, True, 42369),
    ("huahai_farm_api", "huahai_farm_api", True, False, True, False, 42369),
    ("huahai_farm_api", "huahai_farm_api", False, False, False, True, 42369),
])
def test_set_role_bypassrls_or_nonlogin_proof_does_not_reach_fixture_writes(monkeypatch, tmp_path, proof):
    configured(monkeypatch, tmp_path, "huahai_farm_api")
    calls = []

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def execute(self, sql):
            calls.append(sql)
            assert sql.startswith("SELECT session_user,current_user")
            return self

        def fetchone(self):
            return proof

    monkeypatch.setattr("psycopg.connect", lambda *_args, **_kwargs: Connection())
    with pytest.raises(AssertionError):
        next(opening_scene.__wrapped__(tmp_path, None))
    assert len(calls) == 1
