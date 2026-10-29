from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_lab_documents_v2 import MemoryTx, editable, request, sample, seal

from huahai_iot_farm import lab_document_worker as worker
from huahai_iot_farm import lab_documents as documents


def candidate(number=None):
    fields = {"results": [{"name": "原件值", "raw_result": "0.01", "qualifier": "VALUE",
                           "value": "0.01", "unit": "mg/kg"}]}
    if number is not None:
        fields["sample.sample_number"] = number
    return {"candidate_id": "local:1", "fields": fields,
            "evidence": {key: [{"page_no": 1, "quote": "0.01 mg/kg", "basis": "PDF_TEXT_LAYER", "bbox": None}]
                         for key in fields}}


def setup(tmp_path, monkeypatch, provider=None, *, visual=False):
    tx = MemoryTx()
    service = SimpleNamespace(private_storage_root=tmp_path, lab_document_provider=provider)

    def run(actor, org, callback):
        assert actor["_independent_runtime_task"] is True and actor["user_id"] == tx.actor and org == tx.org
        return callback(tx)

    service.run = run
    asset = tx.asset()
    saved = documents.save_v2(
        tx, request(asset, [sample(tx.unit(), sample_number="S01")]), source_evidence=seal(tx, asset),
        extractor_profile=worker.extractor_profile(service),
    )
    monkeypatch.setattr(worker.lab_source, "read_evidence", lambda *args: {
        "pages": [{"page_no": 1, "needs_visual_extraction": visual}]
    })
    monkeypatch.setattr(worker, "extract_fields", lambda _: {"candidates": [candidate("S01")], "issues": []})
    return tx, service, saved


@pytest.mark.parametrize("known_number,incoming_number,allowed", [
    (None, None, False), ("A", None, False), (None, "A", False), ("A", "A", True), ("A", "B", False),
])
def test_single_sample_mapping_never_overrides_contradictory_known_sample_number(
    known_number, incoming_number, allowed
):
    payload = {"samples": [{"sample_id": "sample", "sample": {"sample_number": known_number}}]}
    assert bool(worker.match_candidates(payload, [candidate(incoming_number)])) is allowed


def test_multiple_samples_need_unique_explicit_numbers_not_array_order():
    samples = [{"sample_id": "a", "sample": {"sample_number": "A"}},
               {"sample_id": "b", "sample": {"sample_number": "B"}}]
    rows = [candidate("B"), {**candidate("A"), "candidate_id": "local:2"}]
    assert [row["sample_id"] for row in worker.match_candidates({"samples": samples}, rows)] == ["b", "a"]
    assert worker.match_candidates({"samples": samples}, [candidate()]) == []
    assert worker.match_candidates({"samples": samples}, [candidate("A"), candidate("A")]) == []


def test_local_field_worker_applies_once_and_does_not_need_model(tmp_path, monkeypatch):
    tx, service, saved = setup(tmp_path, monkeypatch)
    result = worker.run_once(service, tx.actor, tx.org)
    assert result["status"] == "SUCCEEDED" and result["version"] == 2
    current = tx.versions[(saved["document_id"], 2)]["payload"]
    assert current["samples"][0]["results"][0]["value"] == "0.01"
    assert worker.run_once(service, tx.actor, tx.org) == {"processed": False}
    assert len(tx.versions) == 2 and not any(row["model_attempted_at"] for row in tx.jobs.values())


def test_visual_failure_preserves_local_values_and_never_reissues_paid_request(tmp_path, monkeypatch):
    calls = []

    def extract(_):
        calls.append(1)
        assert next(iter(tx.jobs.values()))["model_attempted_at"] is not None
        raise TimeoutError("不得把外部文本写入错误")

    provider = SimpleNamespace(
        cache_profile="fixed-model", request_profile="same-wire",
        prepare=lambda *_: SimpleNamespace(input_sha256="c" * 64),
        extract=extract,
    )
    tx, service, saved = setup(tmp_path, monkeypatch, provider, visual=True)
    result = worker.run_once(service, tx.actor, tx.org)
    assert result["status"] == "SUCCEEDED" and len(calls) == 1
    job = next(iter(tx.jobs.values()))
    assert job["model_result"] is None and "未重复发送" in repr(job["extraction_result"]["issues"])
    assert tx.versions[(saved["document_id"], 2)]["payload"]["samples"][0]["results"]
    assert worker.run_once(service, tx.actor, tx.org) == {"processed": False}
    assert len(calls) == 1


def test_provider_preparation_failure_writes_no_model_attempt(tmp_path, monkeypatch):
    provider = SimpleNamespace(
        cache_profile="fixed-model", prepare=lambda *_: (_ for _ in ()).throw(ValueError())
    )
    tx, service, _ = setup(tmp_path, monkeypatch, provider, visual=True)
    result = worker.run_once(service, tx.actor, tx.org)
    assert result["status"] == "FAILED" and next(iter(tx.jobs.values()))["model_attempted_at"] is None


def test_processing_config_change_does_not_call_old_source_under_new_model(tmp_path, monkeypatch):
    tx, service, _ = setup(tmp_path, monkeypatch)
    before = deepcopy(next(iter(tx.versions.values()))["payload"])
    service.lab_document_provider = SimpleNamespace(cache_profile="changed")
    result = worker.run_once(service, tx.actor, tx.org)
    assert result["reason_code"] == "LAB_EXTRACTION_PROFILE_CHANGED"
    assert next(iter(tx.versions.values()))["payload"] == before


def test_manual_change_reapplies_only_stored_candidates_without_new_parser_or_model_profile(
    tmp_path, monkeypatch
):
    from uuid import UUID

    tx, service, saved = setup(tmp_path, monkeypatch)
    assert worker.run_once(service, tx.actor, tx.org)["version"] == 2
    current = tx.versions[(saved["document_id"], 2)]["payload"]
    rows = editable(current)
    rows[0]["sample"]["institution"] = "人工更正机构"
    rows[0]["dirty_paths"] = ["sample.institution"]
    asset = next(iter(tx.assets.values()))["asset_id"]
    documents.save_v2(
        tx, request(asset, rows, 2), UUID(saved["document_id"]),
        extractor_profile=current["source"]["extractor_profile"],
    )
    service.lab_document_provider = SimpleNamespace(cache_profile="next-processor")
    monkeypatch.setattr(worker, "extract_fields", lambda *_: pytest.fail("已有候选不可用新程序重新解析"))
    result = worker.run_once(service, tx.actor, tx.org)
    assert result["status"] == "SUCCEEDED" and result["version"] == 3
    latest = tx.versions[(saved["document_id"], 3)]["payload"]
    assert latest["samples"][0]["sample"]["institution"] == "人工更正机构"
    assert latest["source"]["extractor_profile"] == current["source"]["extractor_profile"]
    assert not any(row["model_attempted_at"] for row in tx.jobs.values())


@pytest.mark.parametrize("prepared", [None, "over-budget"])
def test_visual_preparation_without_request_keeps_reliable_local_fields_and_never_marks_model(
    tmp_path, monkeypatch, prepared
):
    from huahai_iot_farm.lab_document_pages import PageRenderError

    def prepare(*_):
        if prepared == "over-budget":
            raise PageRenderError("图片尺寸或总体积超出识别限额，本次未发送；请拆分原件或按原件填写")
        return None

    provider = SimpleNamespace(cache_profile="fixed-model", prepare=prepare)
    tx, service, saved = setup(tmp_path, monkeypatch, provider, visual=True)
    result = worker.run_once(service, tx.actor, tx.org)
    assert result["status"] == "SUCCEEDED"
    assert tx.versions[(saved["document_id"], 2)]["payload"]["samples"][0]["results"][0]["value"] == "0.01"
    job = next(iter(tx.jobs.values()))
    assert job["model_attempted_at"] is None
    if prepared == "over-budget":
        assert "超出识别限额" in repr(job["extraction_result"]["issues"])


@pytest.mark.parametrize("missing_transcription", [False, True])
def test_model_cache_is_revalidated_locally_and_never_reissued_or_exposed_in_final_candidates(
    tmp_path, monkeypatch, missing_transcription
):
    from datetime import timedelta
    from uuid import UUID

    from huahai_iot_farm.lab_document_provider import LabVisionError

    calls = []

    def read_cached(prepared, cached):
        calls.append("read_cached")
        assert cached["transcription"] == {"raw": "原文值"}
        if missing_transcription:
            raise LabVisionError("旧缓存缺少原始转录，未重新发送；可按原件填写", attempt_started=False)
        recognized = candidate("S01")
        recognized["candidate_id"] = "visual:1"
        for refs in recognized["evidence"].values():
            for ref in refs:
                ref["basis"] = "VISUAL"
        return {"candidates": [recognized], "issues": []}

    provider = SimpleNamespace(
        cache_profile="current-normalizer", request_profile="same-wire",
        prepare=lambda *_: SimpleNamespace(input_sha256="c" * 64), read_cached=read_cached,
        extract=lambda *_: pytest.fail("成功缓存不能再请求模型"),
    )
    tx, service, saved = setup(tmp_path, monkeypatch, provider, visual=True)
    if not missing_transcription:
        monkeypatch.setattr(worker, "extract_fields", lambda *_: {"candidates": [], "issues": []})
    job = documents.claim_extraction(tx, UUID(saved["extraction_job_id"]))
    decision = documents.mark_model_attempt(tx, job["job_id"], job["lease_token"], "c" * 64, "same-wire")
    assert decision["decision"] == "CALL"
    documents.store_model_result(
        tx, job["job_id"], job["lease_token"], "c" * 64,
        {"transcription": {"raw": "原文值"}, "candidates": [{"untrusted_old_normalization": True}]},
    )
    tx.now = job["lease_until"] + timedelta(seconds=1)
    result = worker.run_once(service, tx.actor, tx.org)
    assert result["status"] == "SUCCEEDED" and calls == ["read_cached"]
    final = next(iter(tx.jobs.values()))["extraction_result"]
    assert set(final) == {"candidates", "issues"} and "untrusted_old_normalization" not in repr(final)
    assert sum(row["model_attempted_at"] is not None for row in tx.jobs.values()) == 1
    if missing_transcription:
        assert "缺少原始转录" in repr(final["issues"])
