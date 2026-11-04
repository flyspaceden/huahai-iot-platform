from copy import deepcopy
from types import SimpleNamespace

import pytest
import test_lab_document_provider as provider_fixtures
from test_lab_document_provider import adapter, payload, wire
from test_lab_documents_v2 import MemoryTx, editable, request, sample, seal

from huahai_iot_farm import lab_document_worker as worker
from huahai_iot_farm import lab_documents as documents

provider_prepared_fixture = provider_fixtures.prepared


def candidate(number=None):
    fields = {"results": [{"name": "原件值", "raw_result": "0.01", "qualifier": "VALUE",
                           "value": "0.01", "unit": "mg/kg"}]}
    if number is not None:
        fields["sample.sample_number"] = number
    return {"candidate_id": "local:1", "fields": fields,
            "evidence": {key: [{"page_no": 1, "quote": "0.01 mg/kg", "basis": "PDF_TEXT_LAYER", "bbox": None}]
                         for key in fields}}


def setup(tmp_path, monkeypatch, provider=None, *, visual=False, asset_sha=None):
    tx = MemoryTx()
    service = SimpleNamespace(private_storage_root=tmp_path, lab_document_provider=provider)

    def run(actor, org, callback):
        assert actor["_independent_runtime_task"] is True and actor["user_id"] == tx.actor and org == tx.org
        return callback(tx)

    service.run = run
    asset = tx.asset(asset_sha or "a" * 64)
    saved = documents.save_v2(
        tx, request(asset, [sample(tx.unit(), sample_number="S01")]), source_evidence=seal(tx, asset),
        extractor_profile=worker.extractor_profile(service),
    )
    monkeypatch.setattr(worker.lab_source, "read_evidence", lambda *args: {
        "source": {"sha256": tx.assets[str(asset)]["sha256"], "byte_size": 100,
                   "content_type": "application/pdf"},
        "state": "VISUAL_REQUIRED" if visual else "READY", "page_count": 1,
        "pages": [{"page_no": 1, "needs_visual_extraction": visual}],
    })
    monkeypatch.setattr(worker, "extract_evidence", lambda *_: worker.lab_source.read_evidence())
    monkeypatch.setattr(worker, "source_unchanged", lambda *_: True)
    monkeypatch.setattr(worker, "extract_fields", lambda _: {"candidates": [candidate("S01")], "issues": []})
    return tx, service, saved


@pytest.mark.parametrize("revocation", ["membership", "scope", "account"])
@pytest.mark.parametrize("visual", [False, True])
def test_accepted_company_task_survives_uploader_revocation(
    tmp_path, monkeypatch, revocation, visual
):
    from uuid import uuid4

    from huahai_iot_farm.repository import FarmError

    tx, service, saved = setup(tmp_path, monkeypatch, visual=visual)
    uploader, processor = tx.actor, uuid4()
    document_id, job_id = saved["document_id"], saved["extraction_job_id"]
    asset = tx.assets[str(tx.jobs[job_id]["source_asset_id"])]
    original_membership, original_permissions, original_one = tx.membership, tx.permissions, tx.one

    def membership():
        if tx.actor == uploader and revocation == "membership":
            documents.fail("SCOPE_FORBIDDEN", "公司成员身份已失效", 403)
        return original_membership()

    def permissions():
        if tx.actor == uploader and revocation in {"scope", "account"}:
            documents.fail("SCOPE_FORBIDDEN", "当前账号已无资料访问权限", 403)
        return original_permissions()

    def one(sql, params=()):
        if "/*lab_v2:worker_member*/" in sql:
            assert params == (tx.actor,)
            return {"status": "DISABLED" if tx.actor == uploader and revocation == "account" else "ACTIVE",
                    "linked_admin_user_id": None}
        return original_one(sql, params)

    monkeypatch.setattr(tx, "membership", membership)
    monkeypatch.setattr(tx, "permissions", permissions)
    monkeypatch.setattr(tx, "one", one)
    with pytest.raises(FarmError):
        documents.read_version(tx, document_id)
    with pytest.raises(FarmError):
        worker.run_once(service, uploader, tx.org)

    tx.actor = processor
    result = worker.run_once(service, processor, tx.org)
    job = tx.jobs[job_id]
    assert job["created_by"] == uploader and asset["uploaded_by"] == uploader
    assert job["model_attempted_at"] is None
    if visual:
        assert result == {"processed": False, "state": "PREFLIGHT_WAIT"}
        assert job["status"] == "PENDING" and job["error_code"] == "EGRESS_WAIT"
        assert tx.docs[document_id]["current_version"] == 1
    else:
        assert result["status"] == "SUCCEEDED" and job["status"] == "SUCCEEDED"
        current = tx.versions[(document_id, 2)]
        assert current["created_by"] == processor
        assert current["payload"]["samples"][0]["results"][0]["value"] == "0.01"
    tx.actor = uploader
    with pytest.raises(FarmError):
        documents.read_version(tx, document_id)


@pytest.fixture
def legacy_transport_simulation(monkeypatch):
    """只供旧解析分支的无网络回归；真实 worker 默认硬阻断。"""
    monkeypatch.setattr(worker, "_trusted_egress_ready", lambda: True)


@pytest.mark.parametrize("known_number,incoming_number,allowed", [
    (None, None, False), ("A", None, False), (None, "A", False), ("A", "A", True), ("A", "B", False),
])
def test_single_sample_mapping_never_overrides_contradictory_known_sample_number(
    known_number, incoming_number, allowed
):
    payload = {"samples": [{"sample_id": "sample", "sample": {"sample_number": known_number}}]}
    assert bool(worker.match_candidates(payload, [candidate(incoming_number)])) is allowed


def test_real_provider_preflight_wait_recovers_without_consuming_retry_or_duplicate_send(
    tmp_path, monkeypatch, provider_prepared_fixture, legacy_transport_simulation
):
    from datetime import timedelta
    from uuid import UUID

    state = {"key_ready": False, "key_reads": 0, "network": []}

    def key_loader(_):
        state["key_reads"] += 1
        if not state["key_ready"]:
            raise OSError("synthetic-secret-path")
        return "synthetic-secret"

    def transport(endpoint, token, body, timeout):
        current = documents.read_extraction_job(tx, UUID(saved["extraction_job_id"]))
        assert current["status"] == "RUNNING" and not current["error"] and current["error_code"] is None
        state["network"].append((endpoint, token, body, timeout))
        return wire(payload(provider_prepared_fixture))

    p = adapter(token_loader=key_loader, transport=transport)
    monkeypatch.setattr(p, "prepare", lambda *_: provider_prepared_fixture)
    tx, service, saved = setup(
        tmp_path, monkeypatch, p, visual=True, asset_sha=provider_prepared_fixture.source_sha256
    )
    monkeypatch.setattr(worker, "extract_fields", lambda *_: {"candidates": [], "issues": []})
    for _ in range(documents.MAX_ATTEMPTS + 2):
        assert worker.run_once(service, tx.actor, tx.org) == {"processed": False, "state": "PREFLIGHT_WAIT"}
        job = tx.jobs[saved["extraction_job_id"]]
        assert job["status"] == "PENDING" and job.get("model_attempted_at") is None
        assert job["attempts"] - job["preflight_failures"] == 0 and state["network"] == []
        assert "synthetic-secret-path" not in job["error"]
        assert worker.run_once(service, tx.actor, tx.org) == {"processed": False, "state": "PREFLIGHT_WAIT"}
        tx.now += timedelta(seconds=documents.PREFLIGHT_RETRY_SECONDS + 1)
    state["key_ready"] = True
    assert worker.run_once(service, tx.actor, tx.org)["status"] == "SUCCEEDED"
    job = tx.jobs[saved["extraction_job_id"]]
    assert job["model_attempted_at"] is not None and job["attempts"] - job["preflight_failures"] == 1
    assert state["key_reads"] == documents.MAX_ATTEMPTS + 3
    assert len(state["network"]) == 1 and state["network"][0][2] == provider_prepared_fixture.body
    assert len([tag for tag, _ in tx.updates if tag == "mark_model"]) == 1


def test_real_provider_cache_does_not_require_key_again(
    tmp_path, monkeypatch, provider_prepared_fixture, legacy_transport_simulation
):
    from uuid import UUID

    calls = {"keys": 0, "network": 0, "available": True}

    def key_loader(_):
        calls["keys"] += 1
        if not calls["available"]:
            raise OSError("暂不可用")
        return "synthetic-secret"

    def transport(*_):
        calls["network"] += 1
        return wire(payload(provider_prepared_fixture))

    p = adapter(token_loader=key_loader, transport=transport)
    monkeypatch.setattr(p, "prepare", lambda *_: provider_prepared_fixture)
    tx, service, saved = setup(
        tmp_path, monkeypatch, p, visual=True, asset_sha=provider_prepared_fixture.source_sha256
    )
    monkeypatch.setattr(worker, "extract_fields", lambda *_: {"candidates": [], "issues": []})
    assert worker.run_once(service, tx.actor, tx.org)["status"] == "SUCCEEDED"
    current = tx.versions[(saved["document_id"], 2)]["payload"]
    same_asset = tx.asset(provider_prepared_fixture.source_sha256)
    documents.save_v2(
        tx, request(same_asset, editable(current), 2), UUID(saved["document_id"]),
        source_evidence=seal(tx, same_asset), extractor_profile=worker.extractor_profile(service),
    )
    calls["available"] = False
    assert worker.run_once(service, tx.actor, tx.org)["status"] == "SUCCEEDED"
    assert calls["keys"] == calls["network"] == 1


def historical_model_job(tmp_path, monkeypatch, prepared, *, mutation=None):
    from datetime import timedelta
    from uuid import UUID

    import huahai_iot_farm.lab_document_provider as module

    calls = []
    old = adapter(token_loader=lambda *_: "synthetic-old-key", transport=lambda *_: (
        calls.append("old") or wire(payload(prepared))
    ))
    tx, service, saved = setup(tmp_path, monkeypatch, old, visual=True, asset_sha=prepared.source_sha256)
    monkeypatch.setattr(worker, "extract_fields", lambda *_: {"candidates": [], "issues": []})
    job_id = UUID(saved["extraction_job_id"])
    old_profile = worker.extractor_profile(service)
    claimed = documents.claim_extraction(tx, job_id, extractor_profile=old_profile)
    assert documents.mark_model_attempt(
        tx, job_id, claimed["lease_token"], prepared.input_sha256, old.request_profile
    )["decision"] == "CALL"
    cached = old.extract(prepared)
    cached["candidates"][0]["fields"]["results"][0]["value"] = "999"
    if mutation == "missing":
        cached.pop("transcription")
    elif mutation == "input":
        cached["transcription"]["input_sha256"] = "0" * 64
    elif mutation == "provider":
        cached["transcription"]["request_profile"] = "wrong"
    elif mutation == "view":
        cached["transcription"]["content"]["views"][0]["view_ref"] = "wrong"
    documents.store_model_result(tx, job_id, claimed["lease_token"], prepared.input_sha256, cached)
    monkeypatch.setattr(module, "render_visual_pages", lambda *_: prepared.pages)
    tx.now = claimed["lease_until"] + timedelta(seconds=1)
    return tx, service, saved, cached, old_profile, calls


@pytest.mark.parametrize("new_provider", ["changed", "none"])
def test_old_model_result_waits_without_trusted_receipt_or_new_model(
    tmp_path, monkeypatch, provider_prepared_fixture, new_provider
):
    from huahai_iot_farm import lab_document_provider as module

    tx, service, saved, cached, old_profile, calls = historical_model_job(
        tmp_path, monkeypatch, provider_prepared_fixture
    )
    service.lab_document_provider = None if new_provider == "none" else module.LabDocumentVisionProvider(
        endpoint=provider_fixtures.ENDPOINT, allowed_origin="https://dashscope.aliyuncs.com",
        model="qwen3.8-flash",
        key_file="/not-read", approved=True, token_loader=lambda *_: pytest.fail("不得读取新模型密钥"),
        transport=lambda *_: pytest.fail("不得调用新模型"),
    )
    monkeypatch.setattr(
        worker.lab_source, "read_evidence", lambda *_: pytest.fail("无可信回执不能读取并采用旧结果")
    )
    result = worker.run_once(service, tx.actor, tx.org)
    assert result == {"processed": False, "state": "PREFLIGHT_WAIT"} and calls == ["old"]
    current = tx.versions[(saved["document_id"], 1)]["payload"]
    assert current["source"]["extractor_profile"] == old_profile
    assert current["samples"][0]["results"] == []
    job = next(iter(tx.jobs.values()))
    assert job["model_result"] == cached and job["extraction_result"] is None
    assert job["error_code"] == "VERIFICATION_WAIT" and "暂不采用或重复发送" in job["error"]


@pytest.mark.parametrize("mutation", ["missing", "input", "provider", "view"])
def test_old_model_result_never_applies_without_trusted_receipt(
    tmp_path, monkeypatch, provider_prepared_fixture, mutation
):
    tx, service, saved, cached, _, calls = historical_model_job(
        tmp_path, monkeypatch, provider_prepared_fixture, mutation=mutation
    )
    service.lab_document_provider = None
    result = worker.run_once(service, tx.actor, tx.org)
    job = tx.jobs[saved["extraction_job_id"]]
    assert result == {"processed": False, "state": "PREFLIGHT_WAIT"}
    assert job["model_result"] == cached and job["extraction_result"] is None
    assert job["error_code"] == "VERIFICATION_WAIT" and calls == ["old"]


def test_cache_conflict_does_not_report_unsaved_failure(tmp_path, monkeypatch, provider_prepared_fixture):
    from huahai_iot_farm.repository import FarmError

    tx, service, saved, cached, _, calls = historical_model_job(
        tmp_path, monkeypatch, provider_prepared_fixture, mutation="missing"
    )
    service.lab_document_provider = None
    monkeypatch.setattr(documents, "defer_cached_extraction", lambda *_a, **_k: (
        _ for _ in ()).throw(FarmError("LAB_EXTRACTION_STALE", "已变更", 409)))
    assert worker.run_once(service, tx.actor, tx.org) == {"processed": False}
    assert tx.jobs[saved["extraction_job_id"]]["model_result"] == cached and calls == ["old"]


def test_old_model_cache_waits_without_rendering_or_sending(tmp_path, monkeypatch, provider_prepared_fixture):
    from datetime import timedelta

    import huahai_iot_farm.lab_document_provider as module
    tx, service, saved, cached, _, calls = historical_model_job(
        tmp_path, monkeypatch, provider_prepared_fixture
    )
    service.lab_document_provider = None
    monkeypatch.setattr(module, "render_visual_pages", lambda *_: pytest.fail("无可信回执不能应用旧结果"))
    assert worker.run_once(service, tx.actor, tx.org) == {"processed": False, "state": "PREFLIGHT_WAIT"}
    assert tx.jobs[saved["extraction_job_id"]]["model_result"] == cached
    tx.now += timedelta(seconds=documents.PREFLIGHT_RETRY_SECONDS + 1)
    assert worker.run_once(service, tx.actor, tx.org) == {"processed": False, "state": "PREFLIGHT_WAIT"}
    assert calls == ["old"]


@pytest.mark.parametrize("retryable", [True, False])
def test_real_provider_render_failure_waits_only_when_explicitly_retryable(
    tmp_path, monkeypatch, retryable, legacy_transport_simulation
):
    from huahai_iot_farm.lab_document_pages import PageRenderError

    p = adapter(token_loader=lambda *_: pytest.fail("页面准备失败不能读取密钥"),
                transport=lambda *_: pytest.fail("页面准备失败不能发送"))
    def failed(*_):
        raise PageRenderError("准备暂不可用" if retryable else "图片尺寸超限，请拆分", retryable=retryable)

    monkeypatch.setattr(p, "prepare", failed)
    tx, service, saved = setup(tmp_path, monkeypatch, p, visual=True)
    result = worker.run_once(service, tx.actor, tx.org)
    job = tx.jobs[saved["extraction_job_id"]]
    assert job["model_attempted_at"] is None
    if retryable:
        assert result == {"processed": False, "state": "PREFLIGHT_WAIT"}
        assert job["status"] == "PENDING" and job["attempts"] == job["preflight_failures"] == 1
    else:
        assert result["status"] == "SUCCEEDED" and "尺寸超限" in repr(job["extraction_result"]["issues"])


def test_real_provider_source_mismatch_not_retried(
    tmp_path, monkeypatch, provider_prepared_fixture, legacy_transport_simulation
):
    p = adapter(token_loader=lambda *_: pytest.fail("指纹错误不能读取密钥"),
                transport=lambda *_: pytest.fail("指纹错误不能发送"))
    monkeypatch.setattr(p, "prepare", lambda *_: provider_prepared_fixture)
    tx, service, saved = setup(tmp_path, monkeypatch, p, visual=True, asset_sha="0" * 64)
    result = worker.run_once(service, tx.actor, tx.org)
    job = tx.jobs[saved["extraction_job_id"]]
    assert result["status"] == "SUCCEEDED" and job["model_attempted_at"] is None
    assert job.get("preflight_failures", 0) == 0 and "指纹" in repr(job["extraction_result"]["issues"])


def test_unknown_previous_send_fails_clearly_without_render_or_repeated_claim(tmp_path, monkeypatch):
    from datetime import timedelta
    from uuid import UUID

    p = adapter(token_loader=lambda *_: pytest.fail("未知结果不能读取密钥"),
                transport=lambda *_: pytest.fail("未知结果不能再次发送"))
    tx, service, saved = setup(tmp_path, monkeypatch, p, visual=True)
    job_id = UUID(saved["extraction_job_id"])
    claimed = documents.claim_extraction(tx, job_id, extractor_profile=worker.extractor_profile(service))
    mark = documents.mark_model_attempt(tx, job_id, claimed["lease_token"], "c" * 64, p.request_profile)
    assert mark["decision"] == "CALL"
    tx.now = claimed["lease_until"] + timedelta(seconds=1)
    monkeypatch.setattr(p, "prepare", lambda *_: pytest.fail("未知结果无需重新渲染"))
    result = worker.run_once(service, tx.actor, tx.org)
    assert result["status"] == "FAILED" and result["reason_code"] == "LAB_MODEL_RESULT_UNKNOWN"
    current = documents.read_extraction_job(tx, job_id)
    assert current["status"] == "FAILED" and "未重复发送" in current["error"]
    assert tx.jobs[str(job_id)].get("preflight_failures", 0) == 0
    assert worker.run_once(service, tx.actor, tx.org) == {"processed": False}


def test_saved_model_result_waits_for_temporary_render_failure_without_losing_cache(
    tmp_path, monkeypatch, provider_prepared_fixture, legacy_transport_simulation
):
    from datetime import timedelta
    from uuid import UUID

    from huahai_iot_farm.lab_document_pages import PageRenderError

    calls = []
    p = adapter(token_loader=lambda *_: "synthetic-secret",
                transport=lambda *_: calls.append(1) or wire(payload(provider_prepared_fixture)))
    tx, service, saved = setup(
        tmp_path, monkeypatch, p, visual=True, asset_sha=provider_prepared_fixture.source_sha256
    )
    monkeypatch.setattr(worker, "extract_fields", lambda *_: {"candidates": [], "issues": []})
    job_id = UUID(saved["extraction_job_id"])
    claimed = documents.claim_extraction(tx, job_id, extractor_profile=worker.extractor_profile(service))
    mark = documents.mark_model_attempt(
        tx, job_id, claimed["lease_token"], provider_prepared_fixture.input_sha256, p.request_profile
    )
    assert mark["decision"] == "CALL"
    visual = p.extract(provider_prepared_fixture)
    documents.store_model_result(
        tx, job_id, claimed["lease_token"], provider_prepared_fixture.input_sha256, visual
    )
    tx.now = claimed["lease_until"] + timedelta(seconds=1)
    monkeypatch.setattr(
        p, "prepare", lambda *_: (_ for _ in ()).throw(PageRenderError("正忙", retryable=True))
    )
    for _ in range(documents.MAX_ATTEMPTS + 2):
        assert worker.run_once(service, tx.actor, tx.org) == {"processed": False, "state": "PREFLIGHT_WAIT"}
        pending = tx.jobs[str(job_id)]
        assert pending["model_result"] == visual and pending.get("preflight_failures", 0) == 0
        assert pending["error_code"] == "CACHED_WAIT" and "不会重复发送" in pending["error"]
        tx.now += timedelta(seconds=documents.PREFLIGHT_RETRY_SECONDS + 1)
    monkeypatch.setattr(p, "prepare", lambda *_: provider_prepared_fixture)
    assert worker.run_once(service, tx.actor, tx.org)["status"] == "SUCCEEDED"
    assert calls == [1] and tx.jobs[str(job_id)]["error"] == ""


@pytest.mark.parametrize(
    "stage", ["mark_not_committed", "mark_committed", "result_not_committed", "result_committed"]
)
def test_database_response_loss_uses_persisted_state_without_guessing_or_repeating(
    tmp_path, monkeypatch, provider_prepared_fixture, stage, legacy_transport_simulation
):
    from datetime import timedelta

    from huahai_iot_farm.repository import FarmError

    network = []
    p = adapter(token_loader=lambda *_: "synthetic-secret", transport=lambda *_: (
        network.append(1) or wire(payload(provider_prepared_fixture))
    ))
    monkeypatch.setattr(p, "prepare", lambda *_: provider_prepared_fixture)
    tx, service, saved = setup(
        tmp_path, monkeypatch, p, visual=True, asset_sha=provider_prepared_fixture.source_sha256
    )
    monkeypatch.setattr(worker, "extract_fields", lambda *_: {"candidates": [], "issues": []})
    original_mark, original_store = documents.mark_model_attempt, documents.store_model_result
    interrupted = {"done": False}

    def mark(*args, **kwargs):
        if not kwargs.get("allow_start", True) or not stage.startswith("mark_") or interrupted["done"]:
            return original_mark(*args, **kwargs)
        interrupted["done"] = True
        if stage == "mark_committed":
            original_mark(*args, **kwargs)
        raise FarmError("RETRYABLE_UNAVAILABLE", "模拟响应丢失", 503)

    def store(*args, **kwargs):
        if not stage.startswith("result_") or interrupted["done"]:
            return original_store(*args, **kwargs)
        interrupted["done"] = True
        if stage == "result_committed":
            original_store(*args, **kwargs)
        raise FarmError("RETRYABLE_UNAVAILABLE", "模拟响应丢失", 503)

    monkeypatch.setattr(documents, "mark_model_attempt", mark)
    monkeypatch.setattr(documents, "store_model_result", store)
    result = worker.run_once(service, tx.actor, tx.org)
    job = tx.jobs[saved["extraction_job_id"]]
    if stage in {"mark_committed", "result_not_committed"}:
        assert result["status"] == "FAILED" and result["reason_code"] == "LAB_MODEL_RESULT_UNKNOWN"
        assert job["model_attempted_at"] is not None and job.get("preflight_failures", 0) == 0
        assert worker.run_once(service, tx.actor, tx.org) == {"processed": False}
    else:
        assert result == {"processed": False, "state": "PREFLIGHT_WAIT"} and job["status"] == "PENDING"
        tx.now += timedelta(seconds=documents.PREFLIGHT_RETRY_SECONDS + 1)
        assert worker.run_once(service, tx.actor, tx.org)["status"] == "SUCCEEDED"
    assert len(network) == (0 if stage == "mark_committed" else 1)


def test_local_only_result_saved_before_database_response_loss_is_reused(tmp_path, monkeypatch):
    from datetime import timedelta

    from huahai_iot_farm.repository import FarmError

    tx, service, saved = setup(tmp_path, monkeypatch, visual=False)
    store, interrupted = documents.store_extraction_result, {"done": False}

    def response_lost(*args, **kwargs):
        result = store(*args, **kwargs)
        if not interrupted["done"]:
            interrupted["done"] = True
            raise FarmError("RETRYABLE_UNAVAILABLE", "模拟响应丢失", 503)
        return result

    monkeypatch.setattr(documents, "store_extraction_result", response_lost)
    assert worker.run_once(service, tx.actor, tx.org) == {"processed": False, "state": "PREFLIGHT_WAIT"}
    job = tx.jobs[saved["extraction_job_id"]]
    assert job["extraction_result"] is not None and job["model_attempted_at"] is None
    assert job["error_code"] == "CACHED_WAIT" and job.get("preflight_failures", 0) == 0
    tx.now += timedelta(seconds=documents.PREFLIGHT_RETRY_SECONDS + 1)
    assert worker.run_once(service, tx.actor, tx.org)["status"] == "SUCCEEDED"


def test_multiple_samples_need_unique_explicit_numbers_not_array_order():
    samples = [{"sample_id": "a", "sample": {"sample_number": "A"}},
               {"sample_id": "b", "sample": {"sample_number": "B"}}]
    rows = [candidate("B"), {**candidate("A"), "candidate_id": "local:2"}]
    assert [row["sample_id"] for row in worker.match_candidates({"samples": samples}, rows)] == ["b", "a"]
    assert worker.match_candidates({"samples": samples}, [candidate()]) == []
    assert worker.match_candidates({"samples": samples}, [candidate("A"), candidate("A")]) == []


def test_untrusted_egress_cannot_read_key_mark_attempt_or_send(tmp_path, monkeypatch):
    p = adapter(token_loader=lambda *_: pytest.fail("出口未接通不能读取密钥"),
                transport=lambda *_: pytest.fail("出口未接通不能发送"))
    monkeypatch.setattr(p, "prepare", lambda *_: pytest.fail("出口未接通不能准备模型请求"))
    tx, service, saved = setup(tmp_path, monkeypatch, p, visual=True)
    result = worker.run_once(service, tx.actor, tx.org)
    job = tx.jobs[saved["extraction_job_id"]]
    assert result == {"processed": False, "state": "PREFLIGHT_WAIT"}
    assert job["status"] == "PENDING" and job["error_code"] == "EGRESS_WAIT"
    assert job["model_attempted_at"] is None and job.get("extraction_result") is None
    assert job["attempts"] == job["preflight_failures"] == 1


def test_same_profile_model_candidate_never_auto_applies_without_receipt(tmp_path, monkeypatch):
    from datetime import timedelta
    from uuid import UUID

    tx, service, saved = setup(tmp_path, monkeypatch, visual=True)
    job_id = UUID(saved["extraction_job_id"])
    claimed = documents.claim_extraction(tx, job_id, extractor_profile=worker.extractor_profile(service))
    mark = documents.mark_model_attempt(tx, job_id, claimed["lease_token"], "c" * 64, "old-wire")
    assert mark["decision"] == "CALL"
    documents.store_model_result(tx, job_id, claimed["lease_token"], "c" * 64, {"synthetic": True})
    documents.store_extraction_result(tx, job_id, claimed["lease_token"],
                                      {"candidates": [candidate("S01")], "issues": []})
    tx.now = claimed["lease_until"] + timedelta(seconds=1)
    assert worker.run_once(service, tx.actor, tx.org) == {"processed": False, "state": "PREFLIGHT_WAIT"}
    assert tx.jobs[str(job_id)]["error_code"] == "VERIFICATION_WAIT"
    assert tx.docs[saved["document_id"]]["current_version"] == 1


@pytest.mark.parametrize("disguise", ["visual", "fake_local"])
def test_same_profile_unmarked_forged_candidates_must_match_original(tmp_path, monkeypatch, disguise):
    from datetime import timedelta
    from uuid import UUID

    tx, service, saved = setup(tmp_path, monkeypatch, visual=False)
    job_id = UUID(saved["extraction_job_id"])
    claimed = documents.claim_extraction(tx, job_id, extractor_profile=worker.extractor_profile(service))
    forged = candidate("S01")
    if disguise == "visual":
        for refs in forged["evidence"].values():
            for ref in refs:
                ref["basis"] = "VISUAL"
    else:
        forged["fields"]["sample.sample_number"] = "S02"
    documents.store_extraction_result(
        tx, job_id, claimed["lease_token"], {"candidates": [forged], "issues": []}
    )
    tx.now = claimed["lease_until"] + timedelta(seconds=1)
    result = worker.run_once(service, tx.actor, tx.org)
    job = tx.jobs[str(job_id)]
    assert result == {"processed": False, "state": "PREFLIGHT_WAIT"}
    assert job["error_code"] == "LOCAL_EVIDENCE_WAIT"
    assert tx.docs[saved["document_id"]]["current_version"] == 1
    assert job["model_attempted_at"] is None


def test_changed_original_prevents_pure_local_auto_application(tmp_path, monkeypatch):
    tx, service, saved = setup(tmp_path, monkeypatch, visual=False)
    monkeypatch.setattr(worker, "source_unchanged", lambda *_: False)
    result = worker.run_once(service, tx.actor, tx.org)
    assert result["status"] == "FAILED" and result["reason_code"] == "VERSION_CONFLICT"
    assert tx.docs[saved["document_id"]]["current_version"] == 1


def test_local_field_worker_applies_once_and_does_not_need_model(tmp_path, monkeypatch):
    tx, service, saved = setup(tmp_path, monkeypatch)
    result = worker.run_once(service, tx.actor, tx.org)
    assert result["status"] == "SUCCEEDED" and result["version"] == 2
    current = tx.versions[(saved["document_id"], 2)]["payload"]
    assert current["samples"][0]["results"][0]["value"] == "0.01"
    assert worker.run_once(service, tx.actor, tx.org) == {"processed": False}
    assert len(tx.versions) == 2 and not any(row["model_attempted_at"] for row in tx.jobs.values())


def test_visual_failure_preserves_local_values_and_never_reissues_paid_request(
    tmp_path, monkeypatch, legacy_transport_simulation
):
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


def test_new_model_never_resends_same_document_after_earlier_unknown_result(
    tmp_path, monkeypatch, legacy_transport_simulation
):
    from uuid import UUID

    old = SimpleNamespace(
        cache_profile="old-model", request_profile="old-wire",
        prepare=lambda *_: SimpleNamespace(input_sha256="c" * 64),
        extract=lambda *_: (_ for _ in ()).throw(TimeoutError()),
    )
    tx, service, saved = setup(tmp_path, monkeypatch, old, visual=True)
    assert worker.run_once(service, tx.actor, tx.org)["status"] == "SUCCEEDED"
    current = tx.versions[(saved["document_id"], 2)]["payload"]
    service.lab_document_provider = SimpleNamespace(
        cache_profile="new-model", request_profile="new-wire",
        prepare=lambda *_: SimpleNamespace(input_sha256="d" * 64),
        extract=lambda *_: pytest.fail("原件已存在未知发送结果，不能用新模型再发送"),
    )
    asset = next(iter(tx.assets.values()))["asset_id"]
    documents.save_v2(tx, request(asset, editable(current), 2), UUID(saved["document_id"]),
                      extractor_profile=worker.extractor_profile(service))
    assert worker.run_once(service, tx.actor, tx.org)["status"] == "SUCCEEDED"
    new_job = next(j for j in tx.jobs.values() if j["extractor_profile"] == worker.extractor_profile(service))
    assert new_job["model_attempted_at"] is None
    assert "未重复发送" in repr(new_job["extraction_result"]["issues"])


def test_reuploaded_same_bytes_warns_without_revealing_other_document(
    tmp_path, monkeypatch, legacy_transport_simulation
):
    old = SimpleNamespace(
        cache_profile="old-model", request_profile="old-wire",
        prepare=lambda *_: SimpleNamespace(input_sha256="c" * 64),
        extract=lambda *_: (_ for _ in ()).throw(TimeoutError()),
    )
    tx, service, first = setup(tmp_path, monkeypatch, old, visual=True)
    assert worker.run_once(service, tx.actor, tx.org)["status"] == "SUCCEEDED"
    service.lab_document_provider = SimpleNamespace(
        cache_profile="new-model", request_profile="new-wire",
        prepare=lambda *_: SimpleNamespace(input_sha256="d" * 64),
        extract=lambda *_: pytest.fail("重复原件存在未知发送结果时不能再次发送"),
    )
    second_asset = tx.asset()
    second = documents.save_v2(
        tx, request(second_asset, [sample(tx.unit(), sample_number="S01")]),
        source_evidence=seal(tx, second_asset), extractor_profile=worker.extractor_profile(service),
    )
    assert second["document_id"] != first["document_id"]
    assert worker.run_once(service, tx.actor, tx.org)["status"] == "SUCCEEDED"
    new_job = next(j for j in tx.jobs.values() if str(j["job_id"]) == second["extraction_job_id"])
    issues = new_job["extraction_result"]["issues"]
    assert any("未重复发送" in issue and "请先核对" in issue for issue in issues)
    assert first["document_id"] not in repr(issues) and first["extraction_job_id"] not in repr(issues)
    assert new_job["model_attempted_at"] is None


def test_other_document_waits_despite_local_proof_without_exposing_its_identity(tmp_path, monkeypatch):
    from datetime import timedelta
    from uuid import UUID

    sent = []
    old_provider = SimpleNamespace(cache_profile="old", request_profile="old-wire")
    tx, service, first = setup(tmp_path, monkeypatch, old_provider, visual=True)
    old_id = UUID(first["extraction_job_id"])
    old = documents.claim_extraction(tx, old_id, extractor_profile=worker.extractor_profile(service))
    first_mark = documents.mark_model_attempt(tx, old_id, old["lease_token"], "c" * 64, "old-wire")
    assert first_mark["decision"] == "CALL"
    documents.store_model_result(tx, old_id, old["lease_token"], "c" * 64, {"transcription": {
        "schema": "LAB_VISUAL_TRANSCRIPTION_V1", "request_profile": "old-wire",
        "input_sha256": "c" * 64, "content": {"views": []},
    }})
    service.lab_document_provider = SimpleNamespace(
        cache_profile="new", request_profile="new-wire",
        prepare=lambda *_: SimpleNamespace(input_sha256="d" * 64),
        extract=lambda *_: sent.append(1) or {"candidates": [], "issues": []},
    )
    second_asset = tx.asset()
    second = documents.save_v2(
        tx, request(second_asset, [sample(tx.unit(), sample_number="S01")]),
        source_evidence=seal(tx, second_asset), extractor_profile=worker.extractor_profile(service),
    )
    assert worker.run_once(service, tx.actor, tx.org) == {"processed": False, "state": "PREFLIGHT_WAIT"}
    waiting = tx.jobs[second["extraction_job_id"]]
    assert waiting["error_code"] == "VERIFICATION_WAIT" and "请联系管理员核对" in waiting["error"]
    assert str(old_id) not in waiting["error"] and first["document_id"] not in waiting["error"]
    assert waiting["model_attempted_at"] is None and sent == []
    tx.fake_local_verification(old_id)
    tx.now += timedelta(seconds=documents.PREFLIGHT_RETRY_SECONDS + 1)
    assert worker.run_once(service, tx.actor, tx.org) == {"processed": False, "state": "PREFLIGHT_WAIT"}
    assert tx.jobs[second["extraction_job_id"]]["model_attempted_at"] is None and sent == []


def test_same_document_new_profile_cannot_implicitly_apply_old_cache(tmp_path, monkeypatch):
    from uuid import UUID

    old_provider = SimpleNamespace(cache_profile="old", request_profile="same-wire")
    tx, service, first = setup(tmp_path, monkeypatch, old_provider, visual=True)
    old_id = UUID(first["extraction_job_id"])
    old = documents.claim_extraction(tx, old_id, extractor_profile=worker.extractor_profile(service))
    mark = documents.mark_model_attempt(tx, old_id, old["lease_token"], "c" * 64, "same-wire")
    assert mark["decision"] == "CALL"
    documents.store_model_result(tx, old_id, old["lease_token"], "c" * 64, {"synthetic": True})
    sent = []
    service.lab_document_provider = SimpleNamespace(
        cache_profile="new", request_profile="same-wire",
        prepare=lambda *_: SimpleNamespace(input_sha256="c" * 64),
        extract=lambda *_: sent.append(1), read_cached=lambda *_: pytest.fail("无可信回执不能采用旧缓存"),
    )
    current = tx.versions[(first["document_id"], 1)]["payload"]
    asset = next(iter(tx.assets.values()))["asset_id"]
    next_version = documents.save_v2(
        tx, request(asset, editable(current), 1), UUID(first["document_id"]),
        extractor_profile=worker.extractor_profile(service),
    )
    result = worker.run_once(service, tx.actor, tx.org)
    new_job = tx.jobs[next_version["extraction_job_id"]]
    assert result == {"processed": False, "state": "PREFLIGHT_WAIT"}
    assert new_job["error_code"] == "VERIFICATION_WAIT" and new_job["model_reference_job_id"] is None
    assert new_job["model_result"] is None and new_job["model_attempted_at"] is None and sent == []


def test_provider_failure_writes_no_model_attempt(tmp_path, monkeypatch, legacy_transport_simulation):
    provider = SimpleNamespace(
        cache_profile="fixed-model", prepare=lambda *_: (_ for _ in ()).throw(ValueError())
    )
    tx, service, _ = setup(tmp_path, monkeypatch, provider, visual=True)
    result = worker.run_once(service, tx.actor, tx.org)
    assert result["status"] == "FAILED" and next(iter(tx.jobs.values()))["model_attempted_at"] is None


def test_processing_config_change_does_not_call_old_source_under_new_model(tmp_path, monkeypatch):
    tx, service, _ = setup(tmp_path, monkeypatch)
    before = deepcopy(next(iter(tx.versions.values()))["payload"])
    old_job = deepcopy(next(iter(tx.jobs.values())))
    service.lab_document_provider = SimpleNamespace(cache_profile="changed")
    result = worker.run_once(service, tx.actor, tx.org)
    assert result == {"processed": False}
    assert next(iter(tx.jobs.values())) == old_job
    assert next(iter(tx.versions.values()))["payload"] == before


def test_incompatible_older_job_does_not_block_matching_new_job(tmp_path, monkeypatch):
    tx, service, old = setup(tmp_path, monkeypatch)
    old_job = deepcopy(tx.jobs[old["extraction_job_id"]])
    service.lab_document_provider = SimpleNamespace(cache_profile="new-model")
    asset = tx.asset()
    new = documents.save_v2(
        tx, request(asset, [sample(tx.unit(), sample_number="S01")]),
        source_evidence=seal(tx, asset), extractor_profile=worker.extractor_profile(service),
    )
    result = worker.run_once(service, tx.actor, tx.org)
    assert str(result["job_id"]) == new["extraction_job_id"]
    assert result["status"] == "SUCCEEDED"
    assert tx.jobs[old["extraction_job_id"]] == old_job


def test_explicit_job_id_cannot_bypass_processing_profile_gate(tmp_path, monkeypatch):
    from uuid import UUID

    tx, service, saved = setup(tmp_path, monkeypatch)
    old_job = deepcopy(tx.jobs[saved["extraction_job_id"]])
    service.lab_document_provider = SimpleNamespace(cache_profile="changed")
    job_id = UUID(saved["extraction_job_id"])
    assert worker.run_once(service, tx.actor, tx.org, job_id) == {"processed": False}
    assert tx.jobs[saved["extraction_job_id"]] == old_job


def test_wait_warning_clears_after_worker_recovers(tmp_path, monkeypatch):
    from datetime import timedelta
    from uuid import UUID

    tx, service, saved = setup(tmp_path, monkeypatch)
    job_id = UUID(saved["extraction_job_id"])
    assert documents.read_extraction_job(tx, job_id)["issues"] == []
    service.lab_document_provider = SimpleNamespace(cache_profile="changed")
    assert worker.run_once(service, tx.actor, tx.org, job_id) == {"processed": False}
    tx.now += timedelta(minutes=5)
    warning = documents.read_extraction_job(tx, job_id)["issues"]
    assert len(warning) == 1 and "检查资料处理服务和识别配置" in warning[0]
    assert "LAB_FIELDS_V2" not in warning[0]
    service.lab_document_provider = None
    assert worker.run_once(service, tx.actor, tx.org, job_id)["status"] == "SUCCEEDED"
    assert documents.read_extraction_job(tx, job_id)["issues"] == []


def test_manual_change_revalidates_local_candidates_without_using_new_model(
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
    monkeypatch.setattr(worker, "extract_fields", lambda *_: {"candidates": [candidate("S01")], "issues": []})
    monkeypatch.setattr(worker, "extract_evidence", lambda *_: worker.lab_source.read_evidence())
    result = worker.run_once(service, tx.actor, tx.org)
    assert result["status"] == "SUCCEEDED" and result["version"] == 3
    latest = tx.versions[(saved["document_id"], 3)]["payload"]
    assert latest["samples"][0]["sample"]["institution"] == "人工更正机构"
    assert latest["source"]["extractor_profile"] == current["source"]["extractor_profile"]
    assert not any(row["model_attempted_at"] for row in tx.jobs.values())


@pytest.mark.parametrize("disguise", [False, True])
def test_cross_profile_stored_model_or_disguised_candidate_waits_without_being_applied(
    tmp_path, monkeypatch, disguise
):
    from datetime import timedelta
    from uuid import UUID

    tx, service, saved = setup(tmp_path, monkeypatch, visual=True)
    job_id = UUID(saved["extraction_job_id"])
    profile = worker.extractor_profile(service)
    claimed = documents.claim_extraction(tx, job_id, extractor_profile=profile)
    mark = documents.mark_model_attempt(tx, job_id, claimed["lease_token"], "c" * 64, "old-wire")
    assert mark["decision"] == "CALL"
    documents.store_model_result(tx, job_id, claimed["lease_token"], "c" * 64, {"synthetic": True})
    forged = candidate("S01")
    if disguise:
        forged["fields"]["sample.sample_number"] = "S02"
    else:
        for refs in forged["evidence"].values():
            for ref in refs:
                ref["basis"] = "VISUAL"
    stored = {"candidates": [forged], "issues": []}
    documents.store_extraction_result(tx, job_id, claimed["lease_token"], stored)
    tx.now = claimed["lease_until"] + timedelta(seconds=1)
    service.lab_document_provider = SimpleNamespace(cache_profile="new-profile")
    result = worker.run_once(service, tx.actor, tx.org)
    job = tx.jobs[str(job_id)]
    assert result == {"processed": False, "state": "PREFLIGHT_WAIT"}
    assert job["error_code"] == "VERIFICATION_WAIT" and job["extraction_result"] == stored
    assert tx.docs[saved["document_id"]]["current_version"] == 1
    assert "暂不采用或重复发送" in job["error"]


@pytest.mark.parametrize("mutation", ["candidate", "issues"])
def test_cross_profile_local_candidate_must_match_original_with_issues(tmp_path, monkeypatch, mutation):
    from datetime import timedelta
    from uuid import UUID

    tx, service, saved = setup(tmp_path, monkeypatch, visual=False)
    job_id = UUID(saved["extraction_job_id"])
    claimed = documents.claim_extraction(tx, job_id, extractor_profile=worker.extractor_profile(service))
    stored = {"candidates": [candidate("S01")], "issues": []}
    if mutation == "candidate":
        stored["candidates"][0]["fields"]["sample.sample_number"] = "S02"
    else:
        stored["issues"] = ["伪造说明"]
    documents.store_extraction_result(tx, job_id, claimed["lease_token"], stored)
    tx.now = claimed["lease_until"] + timedelta(seconds=1)
    service.lab_document_provider = SimpleNamespace(cache_profile="new-profile")
    monkeypatch.setattr(worker, "extract_evidence", lambda *_: worker.lab_source.read_evidence())
    assert worker.run_once(service, tx.actor, tx.org) == {"processed": False, "state": "PREFLIGHT_WAIT"}
    job = tx.jobs[str(job_id)]
    assert job["error_code"] == "LOCAL_EVIDENCE_WAIT" and job["model_attempted_at"] is None
    assert tx.docs[saved["document_id"]]["current_version"] == 1 and job["extraction_result"] == stored


@pytest.mark.parametrize("prepared", [None, "over-budget"])
def test_visual_preparation_without_request_keeps_reliable_local_fields_and_never_marks_model(
    tmp_path, monkeypatch, prepared, legacy_transport_simulation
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
    tmp_path, monkeypatch, missing_transcription, legacy_transport_simulation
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
    job = documents.claim_extraction(tx, UUID(saved["extraction_job_id"]),
                                     extractor_profile=worker.extractor_profile(service))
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
