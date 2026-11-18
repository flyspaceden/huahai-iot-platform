"""照片公司共享只收窄派生批次；内存SQL/正常ASGI，不连接PG。"""
from copy import deepcopy
from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_feed_source_options import MemoryTx
from test_photo_unit_only import StatefulCorrectionTx

from huahai_iot_farm import media, models
from huahai_iot_farm.api import install_farm_routes


class PhotoTx(MemoryTx):
    def __init__(self):
        super().__init__()
        self.codes = {'photos.read'}
        self.pid, self.assignment, self.batch, self.cycle_id = [uuid4() for _ in range(4)]
        self.photo_unit = self.unit
        self.batch_queries = []
        self.db.execute('CREATE TABLE farm.photo_batch_contexts(assignment_id TEXT,organization_id TEXT,batch_id TEXT,basis TEXT)')
        self.add('photo_batch_contexts', assignment_id=self.assignment, organization_id=self.org,
                 batch_id=self.batch, basis='CAPTURE_TIME_LINEAGE')

    def photo(self, _identity):
        self.require('photos.read')
        return dict(photo_id=self.pid, current_assignment_id=self.assignment, original_author_id=uuid4(),
                    operation='CREATE', unit_id=self.photo_unit, cycle_id=self.cycle_id,
                    note='公司共享原备注', unit_name='公司照片原塘', capture_local_date=date(2026, 11, 8))

    def all(self, query, params=()):
        if 'photo_batch_contexts' in query:
            self.batch_queries.append((query, params))
        return super().all(query, params)


@pytest.fixture
def scene():
    tx = PhotoTx()
    service = SimpleNamespace(context=lambda *_: {'user_id': tx.actor}, run=lambda _a, _o, fn: fn(tx))
    with TestClient(install_farm_routes(FastAPI(), service=service)) as client:
        yield tx, client, f'/api/iot/farm/v1/organizations/{tx.org}/photos/{tx.pid}'
    tx.db.close()


@pytest.mark.parametrize('production_read,in_scope', [(False, False), (False, True), (True, False), (True, True)])
def test_photo_batch_context_requires_production_read_and_current_pond_scope(scene, production_read, in_scope):
    tx, client, path = scene
    if production_read:
        tx.codes.add('production.read')
    tx.photo_unit = tx.unit if in_scope else tx.other_unit
    response = client.get(path)
    assert response.status_code == 200, response.text
    photo = response.json()['data']
    assert photo['note'] == '公司共享原备注' and photo['unit_id'] == str(tx.photo_unit)
    assert photo['cycle_id'] == str(tx.cycle_id) and photo['capture_local_date'] == '2026-11-08'
    expected = [str(tx.batch)] if production_read and in_scope else []
    assert [row['batch_id'] for row in photo['batch_contexts']] == expected
    if not production_read:
        assert tx.batch_queries == []


def test_scope_revoked_between_reads_hides_only_derived_batches(scene):
    tx, client, path = scene
    tx.codes.add('production.read')
    before = client.get(path).json()['data']
    assert len(before['batch_contexts']) == 1
    tx.db.execute('DELETE FROM farm.member_scopes')
    after = client.get(path).json()['data']
    assert after['batch_contexts'] == [] and after['cycle_id'] == before['cycle_id']
    assert after['note'] == before['note'] and after['capture_local_date'] == before['capture_local_date']


def test_unassigned_photo_stays_shared_without_derived_batch_lookup(scene):
    tx, client, path = scene
    tx.codes.add('production.read')
    tx.photo_unit = None
    photo = client.get(path).json()['data']
    assert photo['batch_contexts'] == [] and tx.batch_queries == []
    assert photo['note'] == '公司共享原备注'


@pytest.mark.parametrize('patch,expected', [({}, '原备注'), ({'note': ''}, ''), ({'note': None}, None)])
def test_note_omitted_or_explicitly_empty_keeps_metadata_and_only_appends_content(patch, expected):
    tx = StatefulCorrectionTx()
    original = deepcopy(tx.picture)
    body = models.PhotoCorrection(client_command_id=uuid4(), expected_version=1, reason='核对备注', **patch)
    media.correct_photo(tx, tx.picture['photo_id'], body)
    assert tx.contents[-1]['note'] == expected
    assert tx.contents[-1]['effective_capture_at'] == original['capture_at']
    assert tx.contents[-1]['category_code'] == original['category_code']
    assert len(tx.assignments) == 1 and tx.frozen == []
