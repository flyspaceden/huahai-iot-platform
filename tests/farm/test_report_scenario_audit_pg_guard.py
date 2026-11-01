from types import SimpleNamespace

import psycopg
import pytest
from test_report_scenario_audit_postgres import report_pg_scene


@pytest.mark.parametrize('key,value', [
    ('PGSERVICE', 'redirect'), ('PGHOSTADDR', '192.0.2.10'), ('PGOPTIONS', '-c search_path=public'),
    ('dsn_host', '192.0.2.20'), ('dsn_hostaddr', '192.0.2.21'),
    ('dsn_port', '5432'), ('dsn_dbname', 'wrong_database'), ('dsn_options', '-c search_path=public'),
    ('dsn_service', 'external'),
])
@pytest.mark.parametrize('target', ['OWNER', 'RUNTIME'])
def test_report_database_guard_rejects_redirect_before_connect(tmp_path, monkeypatch, key, value, target):
    for name in ('PGSERVICE', 'PGHOSTADDR', 'PGOPTIONS'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('HUAI_FARM_REHEARSAL_PORT', '53425')
    settings = {'host': '127.0.0.1', 'port': '53425', 'dbname': 'huahai_farm_audit_20261031_f8f0bead'}
    if not key.startswith('dsn_'):
        monkeypatch.setenv(key, value)
    for name, user in (('OWNER', 'owner'), ('RUNTIME', 'huahai_farm_runtime')):
        path = tmp_path / (name + '.dsn')
        dsn = dict(settings)
        if key.startswith('dsn_') and name == target:
            dsn[key[4:]] = value
        parts = [f"{field}='{item}'" for field, item in dsn.items()]
        path.write_text(' '.join(parts + ['user=' + user]))
        monkeypatch.setenv('HUAI_FARM_REHEARSAL_' + name + '_DSN_FILE', str(path))
    monkeypatch.setattr(psycopg, 'connect', lambda *a, **kw: pytest.fail('重定向不能连接数据库'))
    request = SimpleNamespace(getfixturevalue=lambda *_: pytest.fail('重定向不能建公司'))
    with pytest.raises(AssertionError):
        report_pg_scene.__wrapped__(request)
