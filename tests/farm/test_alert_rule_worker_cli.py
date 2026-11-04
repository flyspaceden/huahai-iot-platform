"""worker只新增本轮专库前缀，保留主机、端口、身份和连接服务隔离。"""

from uuid import uuid4

import pytest

from huahai_iot_farm import pond_alert_worker as worker


def arguments(tmp_path, dsn):
    path = tmp_path / "runtime-dsn"
    path.write_text(dsn)
    path.chmod(0o600)
    return [
        "--dsn-file",
        str(path),
        "--company-id",
        str(uuid4()),
        "--actor-id",
        str(uuid4()),
        "--private-storage-root",
        str(tmp_path),
        "--once",
    ]


@pytest.mark.parametrize("prefix", ["huahai_farm_audit_pond_alerts_", "huahai_farm_audit_rulecenter_"])
def test_known_local_audit_prefixes_reach_explicit_once_without_network(tmp_path, monkeypatch, prefix):
    from huahai_iot_admin import farm_read
    from huahai_iot_farm import service

    monkeypatch.delenv("PGSERVICE", raising=False)
    monkeypatch.delenv("PGHOSTADDR", raising=False)
    monkeypatch.setattr(
        worker.psycopg, "connect", lambda *args, **kwargs: pytest.fail("不得在CLI前缀自检连接数据库")
    )
    monkeypatch.setattr(farm_read, "FarmIotReader", lambda *args: object())
    monkeypatch.setattr(service, "FarmService", lambda *args, **kwargs: object())
    seen = []
    monkeypatch.setattr(worker, "run_once", lambda *args: seen.append(args) or {"evaluated_units": 0})
    worker.main(arguments(tmp_path, f"host=127.0.0.1 port=55461 dbname={prefix}cli user=huahai_farm_runtime"))
    assert len(seen) == 1


@pytest.mark.parametrize(
    "changes",
    [
        "dbname=huahai_farm_audit_arbitrary_cli",
        "host=192.0.2.1",
        "port=5432",
        "user=postgres",
        "service=not_allowed",
    ],
)
def test_other_databases_hosts_ports_and_roles_still_rejected(tmp_path, monkeypatch, changes):
    monkeypatch.delenv("PGSERVICE", raising=False)
    monkeypatch.delenv("PGHOSTADDR", raising=False)
    monkeypatch.setattr(
        worker.psycopg, "connect", lambda *args, **kwargs: pytest.fail("被拒的CLI不能连接数据库")
    )
    values = {
        "host": "127.0.0.1",
        "port": "55461",
        "dbname": "huahai_farm_audit_rulecenter_cli",
        "user": "huahai_farm_runtime",
    }
    key, value = changes.split("=")
    values[key] = value
    with pytest.raises(SystemExit) as error:
        worker.main(arguments(tmp_path, " ".join(f"{key}={value}" for key, value in values.items())))
    assert error.value.code == 2
