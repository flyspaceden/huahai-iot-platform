"""塘编号与旧号投影的纯测试；不连接数据库。"""
from uuid import uuid4
import pytest
from huahai_iot_farm import models, unit_profiles, pond_map_service

@pytest.mark.parametrize('code', ['0034#', '0034＃', ' 0034 # '])
def test_manual_pond_codes_match_map_normalization(code):
    from huahai_iot_farm.service import FarmService
    from test_unit_profiles import Tx
    tx = Tx()
    created = models.UnitCreate(client_command_id=uuid4(), group_id=tx.unit['group_id'],
        name='塘', code=code, area_value='24', area_unit='亩')
    service = object.__new__(FarmService)
    tx.require = lambda *args: None
    tx.resource = lambda *args: tx.unit.copy()
    saved = []
    tx.insert = lambda table, values: saved.append(dict(values)) or values
    tx.command = lambda kind, body, apply: apply()
    service.create_catalog(tx, 'units', created)
    assert saved[0]['code'] == pond_map_service.recognition_code(code) == '0034'
    # 原body用于幂等哈希，不能因规范化破坏旧未知结果的重放。
    assert created.code == code.strip()
    tx = Tx()
    changed = unit_profiles.UnitPatch(client_command_id=uuid4(), expected_version=2,
        code=code, reason='核对塘号')
    unit_profiles.patch(tx, tx.unit['unit_id'], changed)
    assert tx.unit['code'] == '0034'
    assert changed.code == code.strip()

def test_other_unit_codes_remain_literal():
    assert models.UnitCreate(client_command_id=uuid4(), group_id=uuid4(), name='单元',
        unit_type='OTHER', code='rack#').code == 'rack#'

def test_alias_projection_is_company_and_unit_bound_and_keeps_ambiguous_old_codes():
    org, a, b, foreign = [uuid4() for _ in range(4)]
    class Tx:
        def __init__(self): self.org, self.calls = org, []
        def all(self, query, params):
            self.calls.append((query, params))
            return [{'unit_id': str(a), 'code': '0012'}, {'unit_id': str(a), 'code': '0013'},
                {'unit_id': str(a), 'code': '0012'}, {'unit_id': str(b), 'code': '0012'},
                {'unit_id': str(foreign), 'code': '不得泄露'}]
    tx = Tx()
    rows = [{'unit_id': a, 'unit_type': 'POND', 'code': '0013'},
            {'unit_id': b, 'unit_type': 'POND', 'code': '0014'}]
    projected = unit_profiles.with_code_aliases(tx, rows)
    assert projected[0]['code_aliases'] == projected[1]['code_aliases'] == ['0012']
    assert 'code_aliases' not in rows[0]
    query, params = tx.calls[0]
    assert 'unit_profile_revisions' in query and 'pond_map_decisions' in query
    assert params == (org, [a, b], org, [str(a), str(b)])
    assert str(foreign) not in str(params)

def test_empty_or_nonpond_alias_projection_does_not_read_histories():
    class Tx:
        def all(self, *args): raise AssertionError('must not query')
    assert unit_profiles.with_code_aliases(Tx(), []) == []
    rows = [{'unit_id': uuid4(), 'unit_type': 'OTHER', 'code': 'rack#'}]
    assert unit_profiles.with_code_aliases(Tx(), rows) == rows

def test_alias_projection_preserves_signed_pagination():
    from huahai_iot_farm.repository import PageRows, items
    identity = uuid4()
    tx = type('Tx', (), {'org': uuid4(), 'all': lambda *_: []})()
    page = PageRows([{'unit_id': identity, 'unit_type': 'POND', 'code': '0013'}], 'signed-next', True)
    result = items(unit_profiles.with_code_aliases(tx, page))
    assert result['next_cursor'] == 'signed-next' and result['has_more'] is True

@pytest.mark.parametrize('code', ['#', '＃', '0034##'])
def test_bare_or_repeated_marker_is_rejected_before_new_unit_update(code):
    from test_unit_profiles import Tx
    from huahai_iot_farm.repository import FarmError
    tx = Tx()
    body = unit_profiles.UnitPatch(client_command_id=uuid4(), expected_version=2, code=code, reason='核对')
    with pytest.raises(FarmError) as caught:
        unit_profiles.patch(tx, tx.unit['unit_id'], body)
    assert caught.value.status == 422 and tx.audit == [] and tx.updates == []

def test_prior_literal_code_receipt_replays_without_rewriting_old_command_hash():
    from test_unit_profiles import Tx
    from huahai_iot_farm.repository import digest
    tx = Tx()
    body = unit_profiles.UnitPatch(client_command_id=uuid4(), expected_version=1, code='0008#', reason='旧请求')
    old = {**unit_profiles.static_value(tx.unit), 'code': '0008#', 'receipt_id': 'old-receipt', 'replayed': False}
    tx.commands[body.client_command_id] = (digest({'route': 'patch:production_units:' + str(tx.unit['unit_id']), 'body': body.model_dump()}), old)
    result = unit_profiles.patch(tx, tx.unit['unit_id'], body)
    assert result['replayed'] and result['code'] == '0008#' and tx.audit == []
