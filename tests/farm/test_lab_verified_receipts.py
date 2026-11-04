import hashlib
import io
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace

import pytest
from PIL import Image
from test_lab_document_provider import adapter, payload, wire
from test_lab_documents_v2 import MemoryTx, request, sample

from huahai_iot_farm import lab_candidate_access as candidates
from huahai_iot_farm import lab_document_worker as worker
from huahai_iot_farm import lab_documents as documents
from huahai_iot_farm import lab_source
from huahai_iot_farm.lab_dispatch_results import PROFILE


@pytest.fixture
def accepted(tmp_path, monkeypatch):
    tx = MemoryTx()
    tx.lab_dispatch_receipts = True
    buffer = io.BytesIO()
    Image.new("RGB", (24, 24), "white").save(buffer, format="PNG")
    raw = buffer.getvalue()
    asset = tx.asset(hashlib.sha256(raw).hexdigest())
    tx.assets[str(asset)].update(byte_size=len(raw), content_type="image/png")
    (tmp_path / str(asset)).write_bytes(raw)
    seal = lab_source.materialize(tmp_path, {"asset": tx.assets[str(asset)]})
    evidence = lab_source.read_evidence(tmp_path, seal)
    preparer = adapter()
    prepared = preparer.prepare_bytes(raw, evidence)
    output = wire(payload(prepared))
    model = adapter(token_loader=lambda _: "synthetic-only", transport=lambda *_: output)
    value = model.extract(prepared)
    receipt = {"outcome": "SUCCEEDED", "evidence_sha256": seal.evidence_sha256,
               "request_profile": prepared.request_profile, "input_sha256": prepared.input_sha256,
               "response_sha256": hashlib.sha256(output).hexdigest(), "model_result": value}
    body = request(asset, [sample(tx.unit(), sample_number="S01")])
    saved = documents.save_v2(tx, body, source_evidence=seal, extractor_profile="OLD_ACCEPTED_PROFILE")
    state = {"receipt": receipt}
    original = tx.one

    def one(sql, params=()):
        if "farm.lab_dispatch_receipt(" in sql:
            assert params == (tx.org, tx.jobs[saved["extraction_job_id"]]["job_id"])
            return deepcopy(state["receipt"])
        return original(sql, params)

    monkeypatch.setattr(tx, "one", one)
    service = SimpleNamespace(private_storage_root=tmp_path, lab_dispatch_receipts=True,
                              lab_document_provider=None, run=lambda _actor, _org, callback: callback(tx))
    return tx, service, saved, body, seal, state


def test_verified_receipt_rebuilds_fields_instead_of_trusting_normalized_cache(accepted):
    _tx, service, _saved, _body, seal, state = accepted
    receipt = deepcopy(state["receipt"])
    receipt["model_result"]["candidates"][0]["fields"]["sample.sample_number"] = "伪造的缓存"
    proof = candidates.verified_candidates(service.private_storage_root, seal, receipt)
    assert proof and not proof["has_visual"] and proof["field_profile"] == PROFILE
    assert proof["candidates"][0]["fields"]["sample.sample_number"] == "S01"


@pytest.mark.parametrize("change", ["unknown", "in-flight", "evidence", "response", "transcription"])
def test_unverified_or_incomplete_receipt_never_exposes_visual_values(accepted, change):
    _tx, service, _saved, _body, seal, state = accepted
    receipt = deepcopy(state["receipt"])
    if change in {"unknown", "in-flight"}:
        receipt["outcome"] = "UNKNOWN" if change == "unknown" else "IN_FLIGHT"
    elif change == "evidence":
        receipt["evidence_sha256"] = "0" * 64
    elif change == "response":
        receipt["response_sha256"] = None
    else:
        receipt["model_result"]["transcription"]["input_sha256"] = "0" * 64
    proof = candidates.verified_candidates(service.private_storage_root, seal, receipt)
    assert proof and proof["has_visual"] and proof["candidates"] == []


def test_worker_applies_receipt_to_old_profile_without_model_credentials_or_old_cache(accepted):
    tx, service, saved, _body, _seal, _state = accepted
    got = worker.run_once(service, tx.actor, tx.org, saved["extraction_job_id"])
    assert got["status"] == "SUCCEEDED"
    current = documents.read_version(tx, saved["document_id"])["version"]
    row = current["samples"][0]
    assert row["results"][0]["raw_result"] == "<0.01"
    assert row["field_sources"]["results"]["profile"] == PROFILE
    assert tx.jobs[saved["extraction_job_id"]]["model_attempted_at"] is None


def test_worker_waits_for_in_flight_then_applies_completed_response(accepted):
    tx, service, saved, _body, _seal, state = accepted
    finished = state["receipt"]
    state["receipt"] = {"outcome": "IN_FLIGHT"}
    assert worker.run_once(service, tx.actor, tx.org, saved["extraction_job_id"])["state"] == "PREFLIGHT_WAIT"
    assert tx.jobs[saved["extraction_job_id"]]["status"] == "PENDING"
    state["receipt"] = finished
    tx.now += timedelta(minutes=10)
    assert worker.run_once(service, tx.actor, tx.org, saved["extraction_job_id"])["status"] == "SUCCEEDED"


def test_worker_preserves_manual_zero_and_history_when_receipt_is_applied(accepted):
    tx, service, saved, body, seal, _state = accepted
    changed = body.model_dump(mode="json")
    from uuid import uuid4

    changed.update(client_command_id=str(uuid4()), expected_version=1)
    changed["samples"][0].update(
        results=[{"name": "人工结果", "raw_result": "0", "qualifier": "VALUE", "value": "0"}],
        dirty_paths=["results"],
    )
    result = documents.save_v2(tx, type(body).model_validate(changed), saved["document_id"],
                               source_evidence=seal, extractor_profile="OLD_ACCEPTED_PROFILE")
    assert result["version"] == 2
    assert worker.run_once(service, tx.actor, tx.org, saved["extraction_job_id"])["status"] == "SUCCEEDED"
    current = documents.read_version(tx, saved["document_id"])["version"]["samples"][0]
    assert current["results"][0]["raw_result"] == "0"
    assert current["field_sources"]["results"]["origin"] == "MANUAL"
    assert documents.read_version(tx, saved["document_id"], 1)["version"]["samples"][0]["results"] == []
