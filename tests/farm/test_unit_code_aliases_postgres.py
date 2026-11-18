"""显式clone验收；交付窗口由target.json精确限定到真实API LOGIN。"""
import os
from pathlib import Path
from uuid import uuid4

import pytest
from psycopg.conninfo import conninfo_to_dict
from test_pond_maps_postgres import cmd, data, isolated_scene, maps_scene  # noqa: F401
from test_photo_delivery_postgres import delivery_scene  # noqa: F401


@pytest.fixture
def alias_scene(request):
    if os.environ.get('HUAI_PHOTO_DELIVERY_TARGET'):
        return request.getfixturevalue('delivery_scene')
    if os.environ.get('HUAI_PHOTO_ALIAS_CLONE_APPROVED') != 'YES':
        pytest.skip('本轮只准备脚本；必须显式批准照片塘号一次性clone')
    names = ['HUAI_FARM_REHEARSAL_OWNER_DSN_FILE', 'HUAI_FARM_REHEARSAL_RUNTIME_DSN_FILE']
    databases = []
    for name in names:
        assert os.environ.get(name), '必须显式指定clone连接文件'
        path = Path(os.environ[name])
        assert path.is_file() and not path.is_symlink() and not path.stat().st_mode & 0o077
        config = conninfo_to_dict(path.read_text().strip())
        assert config.get('host') == '127.0.0.1' and not config.get('service')
        assert config.get('hostaddr') in {None, '127.0.0.1'}
        assert config.get('port') == os.environ.get('HUAI_FARM_REHEARSAL_PORT')
        assert config.get('port') not in {None, '55241'}
        assert config.get('dbname', '').startswith('huahai_farm_audit_photo_alias_')
        databases.append(config['dbname'])
    assert databases[0] == databases[1]
    return request.getfixturevalue('maps_scene')


def test_normalized_create_patch_same_id_aliases_and_scoped_pages(alias_scene):
    s = alias_scene
    old, new = 'ALIAS-' + uuid4().hex[:12], 'ALIAS-' + uuid4().hex[:12]
    create = cmd(group_id=s.ids['ga'], unit_type='POND', name='本轮合成塘',
                 code=old + '#', area_value='18', area_unit='亩')
    created = data(s.admin.post(s.base + '/units', json=create), 201)
    assert created['code'] == old
    duplicate = {**create, 'client_command_id': str(uuid4()), 'code': old}
    assert s.admin.post(s.base + '/units', json=duplicate).status_code == 409
    identity = created['unit_id']
    change = cmd(expected_version=created['version'], code=new + '＃', reason='合成编号核对')
    changed = data(s.admin.patch(s.base + '/units/' + identity, json=change))
    assert changed['unit_id'] == identity and changed['code'] == new
    replay = data(s.admin.patch(s.base + '/units/' + identity, json=change))
    assert replay['replayed'] and replay['version'] == changed['version']
    current = data(s.admin.get(s.base + '/units/' + identity))
    assert current['code_aliases'] == [old]
    pages, cursor = [], None
    while True:
        result = data(s.admin.get(s.base + '/units', params={'limit': 1, **({'cursor': cursor} if cursor else {})}))
        pages.extend(result['items'])
        if not result['has_more']:
            break
        assert result['next_cursor'] and result['next_cursor'] != cursor
        cursor = result['next_cursor']
    assert next(row for row in pages if row['unit_id'] == identity)['code_aliases'] == [old]
    assert s.peer.get(s.base + '/units/' + identity).status_code in {403, 404}
    history = data(s.admin.get(s.base + '/units/' + identity + '/profile-history'))['items']
    assert len(history) == 1 and history[0]['before_value']['code'] == old
    assert s.provider.calls == 0
