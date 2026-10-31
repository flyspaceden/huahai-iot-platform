from copy import deepcopy

import pytest
from test_lab_documents_v2 import MemoryTx, request, sample, seal, unpack

from huahai_iot_farm import lab_documents as documents
from huahai_iot_farm.repository import FarmError
from huahai_iot_farm.service import FarmService


def configured(monkeypatch, allowed=True):
    tx = MemoryTx()
    tx.lab_dispatch_authority = True
    issued = []
    one, insert = tx.one, tx.insert

    def query(sql, params=()):
        if "to_regrole('huahai_lab_api_authority')" in sql:
            return {"allowed": allowed}
        if sql.startswith("SELECT status FROM farm.business_users"):
            assert params == (tx.actor,)
            return {"status": tx.user_status}
        return one(sql, params)

    def write(table, row):
        if table == "lab_dispatch_authorizations":
            issued.append({key: unpack(value) for key, value in row.items()})
            return deepcopy(issued[-1])
        return insert(table, row)

    monkeypatch.setattr(tx, "one", query)
    monkeypatch.setattr(tx, "insert", write)
    return tx, issued


def test_api_acceptance_is_issued_in_original_save_and_replay_does_not_duplicate(monkeypatch):
    tx, issued = configured(monkeypatch)
    asset, unit = tx.asset(), tx.unit()
    body = request(asset, [sample(unit, sample_number="S01")])
    result = documents.save_v2(tx, body, source_evidence=seal(tx, asset))
    repeated = documents.save_v2(tx, body, source_evidence=seal(tx, asset))
    assert repeated["replayed"] is True and repeated["document_id"] == result["document_id"]
    assert len(issued) == 1
    item, job = issued[0], tx.jobs[result["extraction_job_id"]]
    for key in ("organization_id", "job_id", "document_id", "source_generation", "source_asset_id",
                "source_sha256", "byte_size", "content_type"):
        assert item[key] == job[key]
    assert item["accepted_by"] == tx.actor and item["accepted_version"] == 1
    assert item["unit_ids"] == [unit] and item["evidence_sha256"] == job["source_evidence"]["evidence_sha256"]


def test_non_authority_cannot_commit_acceptance_or_the_document(monkeypatch):
    tx, issued = configured(monkeypatch, allowed=False)
    asset, unit = tx.asset(), tx.unit()
    with pytest.raises(FarmError) as error:
        documents.save_v2(tx, request(asset, [sample(unit)]), source_evidence=seal(tx, asset))
    assert error.value.status == 503
    assert not tx.docs and not tx.jobs and not tx.receipts and not issued


def test_default_path_does_not_require_new_role_or_write_authorization(monkeypatch):
    tx, issued = configured(monkeypatch, allowed=False)
    tx.lab_dispatch_authority = False
    asset, unit = tx.asset(), tx.unit()
    documents.save_v2(tx, request(asset, [sample(unit)]), source_evidence=seal(tx, asset))
    assert len(tx.docs) == 1 and not issued


def test_permissions_and_current_pond_scope_are_checked_before_acceptance(monkeypatch):
    tx, issued = configured(monkeypatch)
    asset, unit = tx.asset(), tx.unit()
    tx.write_units.clear()
    with pytest.raises(FarmError):
        documents.save_v2(tx, request(asset, [sample(unit)]), source_evidence=seal(tx, asset))
    assert not issued and not tx.docs


def test_account_disabled_before_acceptance_rolls_back_new_document(monkeypatch):
    tx, issued = configured(monkeypatch)
    asset, unit = tx.asset(), tx.unit()
    tx.user_status = "DISABLED"
    with pytest.raises(FarmError) as error:
        documents.save_v2(tx, request(asset, [sample(unit)]), source_evidence=seal(tx, asset))
    assert error.value.status == 401 and not issued and not tx.docs and not tx.jobs


def test_background_task_cannot_borrow_api_authority(tmp_path):
    tx = MemoryTx()
    seen = []

    class Repository:
        def run(self, actor, company, callback, **kwargs):
            assert actor == tx.actor and company == tx.org
            return callback(tx)

    service = FarmService(Repository(), private_storage_root=tmp_path,
                          load_alert_provider_from_environment=False, lab_dispatch_authority=True)
    service.run({"user_id": tx.actor}, tx.org, lambda value: seen.append(value.lab_dispatch_authority))
    # Use the actual independent-task account and membership checks.
    original = tx.one

    def query(sql, params=()):
        if sql.startswith("SELECT status,linked_admin_user_id FROM farm.business_users"):
            return {"status": "ACTIVE", "linked_admin_user_id": None}
        return original(sql, params)

    tx.one = query
    service.run({"user_id": tx.actor, "_independent_runtime_task": True}, tx.org,
                lambda value: seen.append(value.lab_dispatch_authority))
    assert seen == [True, False]
