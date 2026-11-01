"""两个审计夹具在任何连接/共享fixture前拒绝环境和DSN重定向；不发网络。"""

import pytest
from psycopg.conninfo import make_conninfo
from test_inventory_scenario_audit_returns import audited_inventory
from test_production_scenario_audit_close import production_scene

GUARDS = [audited_inventory.__wrapped__, production_scene.__wrapped__]


class NoFixture:
    def getfixturevalue(self, name):
        pytest.fail("守卫未拒绝之前不得进入共享数据库fixture")


@pytest.mark.parametrize("guard", GUARDS)
@pytest.mark.parametrize(
    "key,value",
    [("PGHOSTADDR", "192.0.2.10"), ("PGSERVICE", "external"), ("PGOPTIONS", "-c search_path=public")],
)
def test_environment_redirect_stops_before_read_or_connection(monkeypatch, guard, key, value):
    for name in ("PGHOSTADDR", "PGSERVICE", "PGOPTIONS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HUAI_FARM_REHEARSAL_OWNER_DSN_FILE", "must-not-read")
    monkeypatch.setenv("HUAI_FARM_REHEARSAL_RUNTIME_DSN_FILE", "must-not-read")
    monkeypatch.setenv("HUAI_FARM_REHEARSAL_PORT", "53425")
    monkeypatch.setenv(key, value)
    with pytest.raises(AssertionError):
        guard(NoFixture())


@pytest.mark.parametrize("guard", GUARDS)
@pytest.mark.parametrize(
    "overrides", [{"hostaddr": "192.0.2.10"}, {"service": "external"}, {"options": "-c search_path=public"}]
)
def test_dsn_redirect_stops_before_shared_fixture(tmp_path, monkeypatch, guard, overrides):
    for name in ("PGHOSTADDR", "PGSERVICE", "PGOPTIONS"):
        monkeypatch.delenv(name, raising=False)
    for role in ("OWNER", "RUNTIME"):
        path = tmp_path / (role + ".dsn")
        value = dict(
            host="127.0.0.1",
            port="53425",
            dbname="huahai_farm_audit_20261031_f8f0bead",
            user="huahai_farm_runtime" if role == "RUNTIME" else "postgres",
        )
        if role == "RUNTIME":
            value.update(overrides)
        path.write_text(make_conninfo(**value))
        monkeypatch.setenv("HUAI_FARM_REHEARSAL_" + role + "_DSN_FILE", str(path))
    monkeypatch.setenv("HUAI_FARM_REHEARSAL_PORT", "53425")
    with pytest.raises(AssertionError):
        guard(NoFixture())
