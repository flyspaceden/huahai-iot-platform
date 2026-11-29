from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from huahai_iot_farm import lab_candidate_access, lab_documents, lab_source, quality_reports
from huahai_iot_farm.api import PREFIX, install_farm_routes
from huahai_iot_farm.lab_models import SourceEvidence
from huahai_iot_farm.quality_report_models import LabSample
from huahai_iot_farm.repository import fail, serializable
from huahai_iot_farm.service import FarmService


@pytest.fixture
def setup(tmp_path, monkeypatch):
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
                return serializable(callback(self))

    repo = Repository()
    service = FarmService(repo, private_storage_root=tmp_path, load_alert_provider_from_environment=False)
    org, doc, job_id, asset, actor = (uuid4() for _ in range(5))
    seal = SourceEvidence(asset_id=asset, source_sha256="a" * 64, byte_size=100,
                          content_type="application/pdf", extractor_version="LAB_DOCUMENT_EVIDENCE_V2",
                          state="READY", page_count=1, reference="local-evidence",
                          evidence_sha256="b" * 64)
    local = {"candidate_id": "local", "fields": {"sample.sample_number": "S01"},
             "evidence": {"sample.sample_number": [{"page_no": 1, "quote": "S01", "basis": "PDF_CELL"}]}}
    fake = {"candidate_id": "fake", "fields": {"sample.sample_number": "伪造候选"},
            "evidence": {"sample.sample_number": [{"page_no": 1, "quote": "伪造", "basis": "PDF_CELL"}]}}
    state = {"version": 1, "authorized": True, "current": True, "file_ok": True, "guard": None,
             "has_visual": False,
             "job": {"job_id": job_id, "document_id": doc, "source_asset_id": asset,
                     "source_sha256": seal.source_sha256,
                     "source_generation": uuid4(), "extractor_profile": "test", "source_evidence": seal,
                     "status": "PENDING", "phase": "VERIFICATION_WAIT", "target_version": 1,
                     "updated_at": datetime(2026, 10, 30, tzinfo=UTC),
                     "extraction_result": {"candidates": [local, fake], "issues": ["伪造问题"]}}}

    def context(*args, **kwargs):
        if not state["authorized"]:
            fail("SCOPE_FORBIDDEN", "权限已变化", 403)
        return {"user_id": actor}

    def job_read(tx, identity):
        assert repo.active == 1 and identity == job_id
        return {"job_id": job_id, "is_current_source": state["current"],
                "status": state["job"]["status"], "phase": state["job"]["phase"],
                "error_code": state["job"].get("error_code"), "error": state["job"].get("error", ""),
                "candidates": deepcopy((state["job"]["extraction_result"] or {}).get("candidates", [])),
                "issues": ["伪造问题"]}

    def detail(tx, identity, version=None):
        assert identity == doc
        return {"document": {"current_version": state["version"]},
                "version": {"version": version or state["version"], "title": "历史与手工填写保留"},
                "extraction_job": job_read(tx, job_id)}

    def local_read(storage, value):
        assert repo.active == 0 and storage == tmp_path and value == seal
        return {"asset_id": str(asset), "source_sha256": seal.source_sha256,
                "candidates": [deepcopy(local)], "issues": ["本地原文问题"],
                "has_visual": state["has_visual"]}

    service.context = context
    monkeypatch.setattr(lab_documents, "read_extraction_job", job_read)
    monkeypatch.setattr(quality_reports, "lab_detail", detail)
    monkeypatch.setattr(lab_documents, "_job", lambda tx, identity: deepcopy(state["job"]))
    monkeypatch.setattr(lab_documents, "source_guard_state", lambda tx, sha: state["guard"])
    monkeypatch.setattr(lab_documents, "_document", lambda tx, identity: {
        "current_version": state["version"]
    })
    monkeypatch.setattr(lab_documents, "_current_source", lambda *args: None)
    monkeypatch.setattr(lab_documents, "_asset", lambda *args, **kwargs: {})
    monkeypatch.setattr(lab_documents, "_seal", lambda asset, value: value.model_dump(mode="json"))
    monkeypatch.setattr(lab_candidate_access, "local_candidates", local_read)
    monkeypatch.setattr(lab_candidate_access, "source_unchanged", lambda *args: state["file_ok"])
    client = TestClient(install_farm_routes(FastAPI(), service=service))
    return client, repo, state, seal, local, fake, org, doc, job_id


@pytest.mark.parametrize("route", ["job", "detail", "history"])
def test_all_candidate_gets_return_only_exact_original_local_candidate(setup, route):
    client, _, _, _, local, _, org, doc, job = setup
    suffix = {"job": f"lab-extraction-jobs/{job}", "detail": f"lab-documents/{doc}",
              "history": f"lab-documents/{doc}/versions/1"}[route]
    response = client.get(f"{PREFIX}/organizations/{org}/{suffix}")
    assert response.status_code == 200
    value = response.json()["data"]
    current = value if route == "job" else value["extraction_job"]
    assert current["candidates"] == [local]
    assert "伪造候选" not in response.text and "伪造问题" not in response.text
    assert "本地原文问题" in current["issues"] and "手工填写" in current["issues"][-1]
    if route != "job":
        assert value["version"]["title"] == "历史与手工填写保留"


@pytest.mark.parametrize("route", ["job", "detail", "history"])
def test_waiting_job_exposes_original_local_candidates_without_finishing_model_task(setup, route):
    client, repo, state, _, local, _, org, doc, job = setup
    state["job"]["extraction_result"] = None
    state["guard"] = "VERIFICATION_WAIT"
    suffix = {"job": f"lab-extraction-jobs/{job}", "detail": f"lab-documents/{doc}",
              "history": f"lab-documents/{doc}/versions/1"}[route]
    response = client.get(f"{PREFIX}/organizations/{org}/{suffix}")
    assert response.status_code == 200 and repo.active == 0
    value = response.json()["data"]
    current = value if route == "job" else value["extraction_job"]
    assert current["status"] == "PENDING" and current["phase"] == "VERIFICATION_WAIT"
    assert current["candidates"] == [local]
    assert any("未重复发送；请先核对原件" in item for item in current["issues"])
    assert state["job"]["extraction_result"] is None


def test_waiting_job_change_during_reparse_hides_candidates(setup, monkeypatch):
    client, repo, state, seal, local, _, org, _, job = setup
    state["job"]["extraction_result"] = None

    def changed(storage, value):
        assert repo.active == 0 and value == seal
        state["job"]["phase"] = "RUNNING"
        return {"asset_id": str(seal.asset_id), "source_sha256": seal.source_sha256,
                "candidates": [local], "issues": []}

    monkeypatch.setattr(lab_candidate_access, "local_candidates", changed)
    response = client.get(f"{PREFIX}/organizations/{org}/lab-extraction-jobs/{job}")
    assert response.status_code == 200 and response.json()["data"]["candidates"] == []
    assert "手工填写" in response.text


@pytest.mark.parametrize("has_visual", [False, True])
def test_source_recheck_guides_image_split_without_trusting_old_issues(setup, has_visual):
    client, _, state, _, local, _, org, _, job = setup
    state["job"]["extraction_result"] = None
    state["has_visual"] = has_visual
    response = client.get(f"{PREFIX}/organizations/{org}/lab-extraction-jobs/{job}")
    assert response.status_code == 200
    current = response.json()["data"]
    assert current["candidates"] == [local]
    assert ("图片内容暂不能核对，可尝试拆分原件或手工填写" in current["issues"]) is has_visual
    assert "伪造问题" not in response.text


@pytest.mark.parametrize("changed", ["version", "source", "candidate", "file", "revoked"])
def test_slow_reparse_rechecks_permission_source_version_and_original_bytes(setup, monkeypatch, changed):
    client, repo, state, seal, local, _, org, _, job = setup

    def during_parse(storage, value):
        assert repo.active == 0 and value == seal
        if changed == "version":
            state["version"] += 1
        elif changed == "source":
            state["job"]["source_generation"] = uuid4()
        elif changed == "candidate":
            state["job"]["extraction_result"]["candidates"][0]["fields"]["sample.sample_number"] = "篡改"
        elif changed == "file":
            state["file_ok"] = False
        else:
            state["authorized"] = False
        return {"asset_id": str(seal.asset_id), "source_sha256": seal.source_sha256,
                "candidates": [local], "issues": []}

    monkeypatch.setattr(lab_candidate_access, "local_candidates", during_parse)
    response = client.get(f"{PREFIX}/organizations/{org}/lab-extraction-jobs/{job}")
    if changed == "revoked":
        assert response.status_code == 403
    else:
        assert response.status_code == 200
        assert response.json()["data"]["candidates"] == []
        assert "手工填写" in response.json()["data"]["issues"][-1]
        assert "篡改" not in response.text


def test_unverifiable_or_stale_source_does_not_leak_candidate_or_raw_issue(setup, monkeypatch):
    client, _, state, _, _, _, org, _, job = setup
    state["current"] = False
    monkeypatch.setattr(lab_candidate_access, "local_candidates", lambda *args: pytest.fail("不应读取旧原件"))
    response = client.get(f"{PREFIX}/organizations/{org}/lab-extraction-jobs/{job}")
    assert response.status_code == 200 and response.json()["data"]["candidates"] == []
    assert "伪造" not in response.text and "手工填写" in response.text


@pytest.mark.parametrize("route", ["job", "detail", "history"])
@pytest.mark.parametrize("guard", ["UNKNOWN_STOP", "VERIFICATION_WAIT"])
def test_shared_original_guard_warns_without_hiding_verified_local_fields(setup, route, guard):
    client, repo, state, seal, local, _, org, doc, job = setup
    state["guard"] = guard
    suffix = {"job": f"lab-extraction-jobs/{job}", "detail": f"lab-documents/{doc}",
              "history": f"lab-documents/{doc}/versions/1"}[route]
    response = client.get(f"{PREFIX}/organizations/{org}/{suffix}")
    assert response.status_code == 200 and repo.active == 0
    value = response.json()["data"]
    current = value if route == "job" else value["extraction_job"]
    assert current["candidates"] == [local]
    assert any("未重复发送；请先核对原件" in item for item in current["issues"])
    assert seal.source_sha256 not in response.text and "伪造" not in response.text


def test_claimed_guard_issue_is_ignored_without_persisted_guard_state(setup, monkeypatch):
    client, _, state, _, local, _, org, _, job = setup
    original = lab_documents.read_extraction_job

    def claimed(tx, identity):
        result = original(tx, identity)
        result["issues"] = ["原件图片提取结果尚未确认，未重复发送；请先核对原件"]
        return result

    monkeypatch.setattr(lab_documents, "read_extraction_job", claimed)
    state["guard"] = None
    response = client.get(f"{PREFIX}/organizations/{org}/lab-extraction-jobs/{job}")
    assert response.status_code == 200
    assert response.json()["data"]["candidates"] == [local]
    assert not any("未重复发送" in item for item in response.json()["data"]["issues"])


def test_candidate_save_rechecks_bytes_after_parse_but_replay_skips_hash(setup, monkeypatch):
    client, repo, state, seal, _, _, org, _, _ = setup
    asset = seal.asset_id
    body = {"schema_version": 2, "client_command_id": str(uuid4()), "expected_version": 0,
            "asset_id": str(asset), "title": "检测原件", "filename": "检测.pdf", "status": "ACTIVE",
            "samples": [{"sample_id": str(uuid4()), "unit_id": str(uuid4()), "batch_id": None,
                         "sample": LabSample().model_dump(mode="json"), "results": [], "dirty_paths": [],
                         "candidate_id": "local"}], "reason": "验收"}
    replay = {"value": False}
    monkeypatch.setattr(lab_source, "prepare", lambda *args: {"replayed": True} if replay["value"] else {})
    monkeypatch.setattr(lab_source, "materialize", lambda *args: None if replay["value"] else seal)
    monkeypatch.setattr(lab_documents, "save_v2", lambda *args, **kwargs: {"replayed": True})
    state["file_ok"] = False
    response = client.post(f"{PREFIX}/organizations/{org}/lab-documents", json=body)
    assert response.status_code == 409 and repo.active == 0
    replay["value"] = True
    monkeypatch.setattr(
        lab_candidate_access, "source_unchanged", lambda *args: pytest.fail("重放不能依赖原件")
    )
    assert client.post(f"{PREFIX}/organizations/{org}/lab-documents", json=body).status_code == 201


def test_conflicting_stored_candidate_id_is_not_used_by_get_or_save(setup, monkeypatch):
    client, repo, state, seal, local, _, org, doc, job = setup
    forged = deepcopy(local)
    forged["fields"]["sample.sample_number"] = "伪造同编号候选"
    state["job"]["extraction_result"] = {"candidates": [forged], "issues": []}
    response = client.get(f"{PREFIX}/organizations/{org}/lab-extraction-jobs/{job}")
    assert response.status_code == 200 and response.json()["data"]["candidates"] == [local]
    assert "伪造同编号候选" not in response.text

    monkeypatch.setattr(lab_source, "prepare", lambda *args: {})
    monkeypatch.setattr(lab_source, "materialize", lambda *args: seal)

    def save(tx, body, document_id, **kwargs):
        assert repo.active == 1 and document_id == doc
        assert body.samples[0].candidate_id == local["candidate_id"]
        assert kwargs["local_candidate_proof"]["candidates"] == [local]
        assert forged not in kwargs["local_candidate_proof"]["candidates"]
        return {"schema_version": 2, "document_id": str(doc), "version": 2}

    monkeypatch.setattr(lab_documents, "save_v2", save)
    body = {"schema_version": 2, "client_command_id": str(uuid4()), "expected_version": 1,
            "asset_id": str(seal.asset_id), "title": "检测原件", "filename": "检测.pdf", "status": "ACTIVE",
            "samples": [{"sample_id": str(uuid4()), "unit_id": str(uuid4()), "batch_id": None,
                         "sample": LabSample().model_dump(mode="json"), "results": [], "dirty_paths": [],
                         "candidate_id": local["candidate_id"]}], "reason": "核对原文"}
    response = client.post(f"{PREFIX}/organizations/{org}/lab-documents/{doc}/versions", json=body)
    assert response.status_code == 200 and response.json()["data"]["version"] == 2
    assert state["job"]["extraction_result"]["candidates"] == [forged]


@pytest.mark.parametrize('outcome', ['SUCCEEDED', 'IN_FLIGHT', 'UNKNOWN'])
def test_connected_candidate_projects_internal_receipt_without_raw_cache(setup, monkeypatch, outcome):
    from huahai_iot_farm import lab_dispatch_results
    client, _repo, state, _seal, local, _fake, org, _doc, job = setup
    client.app.state.farm_service.lab_dispatch_receipts = True
    receipt = {'outcome': outcome, 'model_result': {'private': '不得公开的原始缓存'}}
    monkeypatch.setattr(lab_dispatch_results, 'read', lambda *_: deepcopy(receipt))
    monkeypatch.setattr(lab_candidate_access, 'verified_candidates', lambda *_: {
        'candidates': [local] if outcome == 'SUCCEEDED' else [], 'issues': [],
        'has_visual': outcome != 'SUCCEEDED',
    })
    state['job'].update(phase='EVIDENCE_READY', error_code='EGRESS_WAIT')
    response = client.get(f'{PREFIX}/organizations/{org}/lab-extraction-jobs/{job}')
    assert response.status_code == 200
    value = response.json()['data']
    expected = {'SUCCEEDED': 'READY', 'IN_FLIGHT': 'PROCESSING', 'UNKNOWN': 'UNKNOWN'}[outcome]
    assert value['model_state'] == expected
    assert value['candidates'] == ([local] if outcome == 'SUCCEEDED' else [])
    assert '不得公开' not in response.text and 'model_result' not in response.text
    if outcome == 'IN_FLIGHT':
        assert value['error_code'] is None and value['error'] == ''


def test_completed_visual_receipt_removes_only_obsolete_local_parser_notices(setup, monkeypatch):
    from huahai_iot_farm import lab_dispatch_results
    from huahai_iot_farm.lab_field_extraction import (
        LEGACY_VISUAL_PENDING_ISSUE, NO_LOCAL_FIELDS_ISSUE, VISUAL_PENDING_ISSUE,
    )
    client, _repo, _state, _seal, local, _fake, org, _doc, job = setup
    client.app.state.farm_service.lab_dispatch_receipts = True
    monkeypatch.setattr(lab_dispatch_results, 'read', lambda *_: {'outcome': 'SUCCEEDED'})
    monkeypatch.setattr(lab_candidate_access, 'verified_candidates', lambda *_: {
        'candidates': [local],
        'issues': [VISUAL_PENDING_ISSUE, LEGACY_VISUAL_PENDING_ISSUE, NO_LOCAL_FIELDS_ISSUE, '检测方法未提供'],
        'has_visual': False,
    })
    value = client.get(f'{PREFIX}/organizations/{org}/lab-extraction-jobs/{job}').json()['data']
    assert value['model_state'] == 'READY'
    assert '检测方法未提供' in value['issues']
    assert VISUAL_PENDING_ISSUE not in value['issues'] and NO_LOCAL_FIELDS_ISSUE not in value['issues']
    assert LEGACY_VISUAL_PENDING_ISSUE not in value['issues']


def test_receipt_completed_during_read_requests_refresh_instead_of_claiming_unknown(setup, monkeypatch):
    from huahai_iot_farm import lab_dispatch_results
    client, _repo, _state, _seal, _local, _fake, org, _doc, job = setup
    client.app.state.farm_service.lab_dispatch_receipts = True
    receipt = {'outcome': 'IN_FLIGHT'}
    monkeypatch.setattr(lab_dispatch_results, 'read', lambda *_: deepcopy(receipt))
    def complete(*_):
        receipt['outcome'] = 'SUCCEEDED'
        return {'candidates': [], 'issues': [], 'has_visual': True}
    monkeypatch.setattr(lab_candidate_access, 'verified_candidates', complete)
    value = client.get(f'{PREFIX}/organizations/{org}/lab-extraction-jobs/{job}').json()['data']
    assert value['model_state'] == 'REFRESH_REQUIRED' and value['candidates'] == []
    assert not any('未重复发送' in str(item) or '拆分原件' in str(item) for item in value['issues'])


def test_unsent_preparation_error_is_explained_without_exposing_or_applying_cache(setup, monkeypatch):
    from huahai_iot_farm import lab_dispatch_results
    client, _repo, _state, _seal, _local, _fake, org, _doc, job = setup
    client.app.state.farm_service.lab_dispatch_receipts = True
    monkeypatch.setattr(lab_dispatch_results, 'read', lambda *_: None)
    monkeypatch.setattr(lab_dispatch_results, 'preparation', lambda *_: {
        'safe_message': '图片超出识别限额，尚未发送，请拆分原件',
    })
    monkeypatch.setattr(lab_candidate_access, 'verified_candidates', lambda *_: {
        'candidates': [], 'issues': [], 'has_visual': True,
    })
    value = client.get(f'{PREFIX}/organizations/{org}/lab-extraction-jobs/{job}').json()['data']
    assert value['error_code'] == 'DISPATCH_PREPARE_WAIT'
    assert '尚未发送' in value['error'] and value['candidates'] == []
