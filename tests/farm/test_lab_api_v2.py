from contextlib import contextmanager
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from huahai_iot_farm import lab_candidate_access, lab_documents, lab_source, quality_reports
from huahai_iot_farm.api import PREFIX, install_farm_routes
from huahai_iot_farm.lab_models import LabSaveV2
from huahai_iot_farm.quality_report_models import LabSample, LabSave
from huahai_iot_farm.service import FarmService


def client_for(tmp_path):
    class Repository:
        active = 0

        @contextmanager
        def transaction(self):
            self.active += 1
            try:
                yield self
            finally:
                self.active -= 1

        def run(self, actor, org, callback, **kwargs):
            with self.transaction():
                return callback(self)

    repo = Repository()
    service = FarmService(repo, private_storage_root=tmp_path, load_alert_provider_from_environment=False)
    actor = {"user_id": uuid4()}
    service.context = lambda *args, **kwargs: actor
    client = TestClient(install_farm_routes(FastAPI(), service=service))
    return client, repo


def v2_body():
    return {"schema_version": 2, "client_command_id": str(uuid4()), "expected_version": 0,
            "asset_id": str(uuid4()), "title": "检测原件", "filename": "检测.pdf", "status": "ACTIVE",
            "samples": [{"sample_id": str(uuid4()), "unit_id": str(uuid4()), "batch_id": None,
                         "sample": LabSample().model_dump(mode="json"), "results": [], "dirty_paths": []}],
            "reason": "上传检测原件并直接引用"}


def test_v2_keeps_same_route_and_materializes_only_outside_database_transaction(tmp_path, monkeypatch):
    client, repo = client_for(tmp_path)
    calls = []

    def prepare(tx, body, doc):
        assert repo.active == 1 and tx is repo and isinstance(body, LabSaveV2)
        calls.append("prepare")
        return {"asset": "private"}

    def materialize(storage, prepared):
        assert repo.active == 0 and storage == tmp_path and prepared == {"asset": "private"}
        calls.append("parse")
        return "sealed"

    def save(tx, body, doc, **kwargs):
        assert repo.active == 1 and isinstance(body, LabSaveV2) and kwargs["source_evidence"] == "sealed"
        assert kwargs["extractor_profile"].startswith("LAB_FIELDS_V2:")
        calls.append("save")
        return {"schema_version": 2, "document_id": str(uuid4()), "version": 1}

    monkeypatch.setattr(lab_source, "prepare", prepare)
    monkeypatch.setattr(lab_source, "materialize", materialize)
    monkeypatch.setattr(lab_documents, "save_v2", save)
    response = client.post(f"{PREFIX}/organizations/{uuid4()}/lab-documents", json=v2_body())
    assert response.status_code == 201 and calls == ["prepare", "parse", "save"]


def test_legacy_body_and_idempotency_shape_go_to_unchanged_manual_writer(tmp_path, monkeypatch):
    client, repo = client_for(tmp_path)
    original = LabSave(client_command_id=uuid4(), unit_id=uuid4(), asset_id=uuid4(), title="旧草稿")
    expected = original.model_dump(mode="json")

    def save(tx, body, doc):
        assert repo.active == 1 and type(body) is LabSave and body.model_dump(mode="json") == expected
        return {"document_id": str(uuid4()), "version": 1}

    monkeypatch.setattr(quality_reports, "save_lab", save)
    response = client.post(f"{PREFIX}/organizations/{uuid4()}/lab-documents", json=expected)
    assert response.status_code == 201


def test_candidate_selection_revalidates_original_outside_transaction(tmp_path, monkeypatch):
    client, repo = client_for(tmp_path)
    proof = {"asset_id": str(uuid4()), "source_sha256": "a" * 64, "candidates": []}
    calls = []
    monkeypatch.setattr(lab_source, "prepare", lambda *_: {"asset": "private"})
    monkeypatch.setattr(lab_source, "materialize", lambda *_: "sealed")

    def verify(storage, seal):
        assert repo.active == 0 and storage == tmp_path and seal == "sealed"
        calls.append("verify")
        return proof

    def save(tx, body, doc, **kwargs):
        assert repo.active == 1 and kwargs["local_candidate_proof"] == proof
        calls.append("save")
        return {"schema_version": 2, "document_id": str(uuid4()), "version": 1}

    monkeypatch.setattr(lab_candidate_access, "local_candidates", verify)
    def recheck(storage, seal):
        assert repo.active == 1 and storage == tmp_path and seal == "sealed"
        calls.append("recheck")
        return True

    monkeypatch.setattr(lab_candidate_access, "source_unchanged", recheck)
    monkeypatch.setattr(lab_documents, "save_v2", save)
    body = v2_body()
    body["samples"][0]["candidate_id"] = "local:1"
    response = client.post(f"{PREFIX}/organizations/{uuid4()}/lab-documents", json=body)
    assert response.status_code == 201 and calls == ["verify", "recheck", "save"]


def test_candidate_save_rejects_file_changed_after_verification_before_commit(tmp_path, monkeypatch):
    client, repo = client_for(tmp_path)
    monkeypatch.setattr(lab_source, "prepare", lambda *_: {"asset": "private"})
    monkeypatch.setattr(lab_source, "materialize", lambda *_: "sealed")
    monkeypatch.setattr(lab_candidate_access, "local_candidates", lambda *_: {"candidates": []})
    monkeypatch.setattr(lab_candidate_access, "source_unchanged", lambda *_: False)
    monkeypatch.setattr(lab_documents, "save_v2", lambda *_a, **_k: pytest.fail("原件变化时不能保存"))
    body = v2_body()
    body["samples"][0]["candidate_id"] = "local:1"
    response = client.post(f"{PREFIX}/organizations/{uuid4()}/lab-documents", json=body)
    assert response.status_code == 409 and repo.active == 0


def test_candidate_receipt_replay_never_reextracts_or_resends(tmp_path, monkeypatch):
    client, repo = client_for(tmp_path)
    monkeypatch.setattr(lab_source, "prepare", lambda *_: {"replayed": True})
    monkeypatch.setattr(lab_source, "materialize", lambda *_: None)
    monkeypatch.setattr(
        lab_candidate_access, "local_candidates", lambda *_: pytest.fail("重放不能重提取原件")
    )

    def replay(tx, body, doc, **kwargs):
        assert repo.active == 1 and kwargs["local_candidate_proof"] is None
        return {"schema_version": 2, "document_id": str(uuid4()), "version": 1, "replayed": True}

    monkeypatch.setattr(lab_documents, "save_v2", replay)
    body = v2_body()
    body["samples"][0]["candidate_id"] = "local:1"
    assert client.post(f"{PREFIX}/organizations/{uuid4()}/lab-documents", json=body).status_code == 201


def test_client_cannot_supply_or_override_server_local_candidate_proof(tmp_path, monkeypatch):
    client, repo = client_for(tmp_path)
    monkeypatch.setattr(lab_source, "prepare", lambda *_: pytest.fail("伪造字段不能进入保存"))
    body = v2_body()
    body["samples"][0]["candidate_id"] = "local:1"
    body["local_candidate_proof"] = {"candidates": [{"candidate_id": "local:1"}]}
    response = client.post(f"{PREFIX}/organizations/{uuid4()}/lab-documents", json=body)
    assert response.status_code == 422 and repo.active == 0


def test_v2_missing_sample_snapshot_is_chinese_validation_without_any_transaction(tmp_path):
    client, repo = client_for(tmp_path)
    body = v2_body()
    body["samples"][0]["sample"].pop("sample_date")
    response = client.post(f"{PREFIX}/organizations/{uuid4()}/lab-documents", json=body)
    assert response.status_code == 422 and repo.active == 0
    fields = response.json()["error"]["fields"]
    assert any("快照未完整" in row["message"] for row in fields)
    assert all("input" not in row and "ctx" not in row for row in fields)
