"""新增指标无旧版本；通用审批列表必须保留其原始审批证据。"""
from copy import deepcopy

import pytest

from huahai_iot_admin.phase2 import _change_request_json
from huahai_iot_admin.postgres_repository import PostgresAdminRepository


@pytest.mark.parametrize('base_version', [None, 1, 7])
def test_approval_read_preserves_nullable_version_and_reviews(base_version):
    value = {
        'request_id': 'request', 'action': 'metric:change', 'object_type': 'metric_definition',
        'object_id': '41120', 'organization_id': None, 'station_id': None,
        'payload': {'operation': 'ADD'}, 'payload_hash': 'a' * 64,
        'scope_hash': 'b' * 64, 'object_hash': 'c' * 64, 'base_version': base_version,
        'status': 'APPLIED', 'created_by': 'admin', 'expires_at': '2026-10-12T12:00:00Z',
        'version': 3, 'reviews': [{
            'review_id': 'review', 'reviewer_id': 'admin', 'decision': 'APPROVE',
            'action': 'metric:change', 'object_type': 'metric_definition', 'object_id': '41120',
            'base_version': base_version, 'payload_hash': 'a' * 64, 'scope_hash': 'b' * 64,
            'object_hash': 'c' * 64, 'reviewed_at': '2026-10-11T22:47:00Z',
        }],
    }
    original = deepcopy(value)
    repo = PostgresAdminRepository(connect_factory=lambda: None)
    repo._protected_rpc = lambda *args, **kwargs: {'items': [value], 'next_cursor': None}
    records, cursor = repo.page_change_requests(
        actor_id='admin', after_request_id=None, limit=200, status=None,
        organization_id=None, station_id=None,
    )
    result = _change_request_json(records[0])
    assert cursor is None and value == original
    assert result['base_version'] == base_version
    assert result['reviews'][0]['base_version'] == base_version
    assert result['reviews'][0]['review_id'] == 'review'
    assert result['status'] == 'APPLIED' and result['payload_hash'] == 'a' * 64
