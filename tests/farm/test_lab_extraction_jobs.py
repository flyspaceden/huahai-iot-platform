import copy
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from test_lab_documents_v2 import MemoryTx, create, editable, request, sample, seal

from huahai_iot_farm import lab_documents as d


def match(sample_id, **fields):
    return {
        "sample_id": sample_id,
        "fields": fields,
        "evidence": {
            key: [{"page_no": 1, "quote": "本地合成原文", "basis": "PDF_TEXT_LAYER", "bbox": None}]
            for key in fields
        },
    }


def claimed(tx, saved):
    job = d.claim_extraction(tx, UUID(saved["extraction_job_id"]))
    assert job and job["phase"] == "EVIDENCE_READY"
    return job["job_id"], job["lease_token"]


def test_model_attempt_is_persistent_and_success_reused_after_same_bytes_new_asset():
    tx = MemoryTx()
    saved, version, _ = create(tx)
    job, token = claimed(tx, saved)
    assert d.read_claim(tx, job, token)["job"]["source_evidence"]["reference"].startswith("private/")
    assert d.mark_model_attempt(tx, job, token, "c" * 64, "configured-model-profile")["decision"] == "CALL"
    d.store_model_result(tx, job, token, "c" * 64, {"samples": []})
    assert d.mark_model_attempt(tx, job, token, "c" * 64, "configured-model-profile")["decision"] == "CACHED"
    d.apply_extraction_result(tx, job, token, expected_version=1, matches=[])
    second_asset = tx.asset("a" * 64)
    again = d.save_v2(
        tx,
        request(second_asset, editable(version), 1),
        UUID(saved["document_id"]),
        source_evidence=seal(tx, second_asset),
    )
    new_job, new_token = claimed(tx, again)
    result = d.mark_model_attempt(tx, new_job, new_token, "c" * 64, "configured-model-profile")
    assert result == {"decision": "CACHED", "result": {"samples": []}}
    assert sum(j["model_attempted_at"] is not None for j in tx.jobs.values()) == 1
    assert tx.jobs[str(new_job)]["source_asset_id"] == second_asset
    assert tx.jobs[str(new_job)]["model_reference_job_id"] == job


def test_unknown_model_result_cannot_be_retried_by_lease_recovery_or_reupload():
    tx = MemoryTx()
    saved, version, _ = create(tx)
    job, token = claimed(tx, saved)
    assert d.mark_model_attempt(tx, job, token, "c" * 64, "fixed-profile")["decision"] == "CALL"
    tx.now = tx.jobs[str(job)]["lease_until"] + timedelta(seconds=1)
    recovered = d.claim_extraction(tx, job)
    assert recovered["lease_token"] != token
    assert (
        d.mark_model_attempt(tx, job, recovered["lease_token"], "c" * 64, "fixed-profile")["decision"]
        == "UNKNOWN_STOP"
    )
    with pytest.raises(d.FarmError):
        d.store_model_result(tx, job, token, "c" * 64, {})
    second_asset = tx.asset("a" * 64)
    again = d.save_v2(
        tx,
        request(second_asset, editable(version), 1),
        UUID(saved["document_id"]),
        source_evidence=seal(tx, second_asset),
    )
    new_job, new_token = claimed(tx, again)
    assert (
        d.mark_model_attempt(tx, new_job, new_token, "c" * 64, "fixed-profile")["decision"] == "UNKNOWN_STOP"
    )
    assert sum(j["model_attempted_at"] is not None for j in tx.jobs.values()) == 1


def test_legal_model_response_after_121_seconds_can_be_stored_and_applied():
    tx = MemoryTx()
    saved, _, _ = create(tx)
    job, token = claimed(tx, saved)
    assert tx.jobs[str(job)]["lease_until"] - tx.now == timedelta(seconds=d.LEASE_SECONDS)
    tx.now += timedelta(seconds=29)
    renewed = d.renew_extraction(tx, job, token)
    assert renewed["lease_until"] - tx.now == timedelta(seconds=d.LEASE_SECONDS)
    assert d.mark_model_attempt(tx, job, token, "c" * 64, "fixed-wire")["decision"] == "CALL"
    tx.now += timedelta(seconds=121)
    d.store_model_result(tx, job, token, "c" * 64, {"candidates": [], "issues": []})
    d.store_extraction_result(tx, job, token, {"candidates": [], "issues": []})
    d.apply_extraction_result(tx, job, token, expected_version=1, matches=[])
    assert tx.jobs[str(job)]["status"] == "SUCCEEDED"
    assert tx.jobs[str(job)]["model_result"] == {"candidates": [], "issues": []}
    assert sum(row["model_attempted_at"] is not None for row in tx.jobs.values()) == 1


def test_response_after_actual_lease_is_rejected_and_recovery_never_repeats_model():
    tx = MemoryTx()
    saved, _, _ = create(tx)
    job, token = claimed(tx, saved)
    assert d.mark_model_attempt(tx, job, token, "c" * 64, "fixed-wire")["decision"] == "CALL"
    tx.now = tx.jobs[str(job)]["lease_until"] + timedelta(seconds=1)
    with pytest.raises(d.FarmError) as error:
        d.store_model_result(tx, job, token, "c" * 64, {"candidates": [], "issues": []})
    assert error.value.code == "LAB_EXTRACTION_LEASE_CONFLICT"
    assert tx.jobs[str(job)]["model_result"] is None and len(tx.versions) == 1
    recovered = d.claim_extraction(tx, job)
    assert recovered["lease_token"] != token
    assert d.mark_model_attempt(tx, job, recovered["lease_token"], "c" * 64,
                                "fixed-wire")["decision"] == "UNKNOWN_STOP"
    assert sum(row["model_attempted_at"] is not None for row in tx.jobs.values()) == 1


def test_saved_candidates_can_reapply_after_more_manual_versions_than_extraction_retry_budget():
    tx = MemoryTx()
    saved, version, asset = create(tx)
    job, token = claimed(tx, saved)
    stored = {"candidates": [{"candidate_id": "saved-source-fields",
                              "fields": {"sample.institution": "原件机构"},
                              "evidence": {"sample.institution": [{"page_no": 1, "quote": "原件机构",
                                                                    "basis": "PDF_CELL", "bbox": None}]}}],
              "issues": []}
    d.store_extraction_result(tx, job, token, stored)
    d.apply_extraction_result(tx, job, token, expected_version=1, matches=[])
    attempts = [tx.jobs[str(job)]["attempts"]]
    for index in range(d.MAX_ATTEMPTS + 2):
        current_version = tx.docs[saved["document_id"]]["current_version"]
        current = tx.versions[(saved["document_id"], current_version)]["payload"]
        rows = editable(current)
        rows[0]["sample"]["institution"] = f"第{index + 1}次人工更正"
        update = d.save_v2(tx, request(asset, rows, current_version), UUID(saved["document_id"]))
        again = d.claim_extraction(tx, job)
        assert again is not None and again["phase"] == "APPLY_READY"
        assert again["extraction_result"] == stored and again["job_id"] == job
        attempts.append(again["attempts"])
        d.apply_extraction_result(
            tx, job, again["lease_token"], expected_version=update["version"], matches=[],
        )
    assert attempts == list(range(1, d.MAX_ATTEMPTS + 4))
    assert tx.jobs[str(job)]["status"] == "SUCCEEDED" and len(tx.jobs) == 1
    assert tx.jobs[str(job)]["model_attempted_at"] is None
    assert tx.jobs[str(job)]["extraction_result"] == stored


def test_without_saved_candidates_real_expiry_still_exhausts_existing_budget_and_never_resends_model():
    tx = MemoryTx()
    saved, _, _ = create(tx)
    job, token = claimed(tx, saved)
    assert d.mark_model_attempt(tx, job, token, "c" * 64, "one-wire-request")["decision"] == "CALL"
    for count in range(1, d.MAX_ATTEMPTS + 1):
        tx.now = tx.jobs[str(job)]["lease_until"] + timedelta(seconds=1)
        with pytest.raises(d.FarmError) as error:
            d.store_model_result(tx, job, token, "c" * 64, {})
        assert error.value.code == "LAB_EXTRACTION_LEASE_CONFLICT"
        again = d.claim_extraction(tx, job)
        if count == d.MAX_ATTEMPTS:
            assert again is None
        else:
            assert again["attempts"] == count + 1
            token = again["lease_token"]
            assert d.mark_model_attempt(tx, job, token, "c" * 64,
                                        "one-wire-request")["decision"] == "UNKNOWN_STOP"
    assert tx.jobs[str(job)]["status"] == "FAILED"
    assert tx.jobs[str(job)]["attempts"] == d.MAX_ATTEMPTS
    assert tx.jobs[str(job)]["error_code"] == "ATTEMPT_LIMIT"
    assert sum(row["model_attempted_at"] is not None for row in tx.jobs.values()) == 1
    assert d.claim_extraction(tx, job) is None


def test_manual_clear_and_zero_survive_late_auto_result_and_application_is_idempotent():
    tx = MemoryTx()
    saved, version, asset = create(tx)
    job, token = claimed(tx, saved)
    rows = editable(version)
    rows[0]["dirty_paths"] = ["sample.institution", "results"]
    rows[0]["results"] = [{"name": "人工项目", "qualifier": "VALUE", "value": "0.000", "unit": "mg/kg"}]
    d.save_v2(tx, request(asset, rows, 1), UUID(saved["document_id"]))
    recognized = match(
        version["samples"][0]["sample_id"],
        **{
            "sample.institution": "机器机构",
            "sample.sample_number": "0",
            "results": [{"name": "自动项目", "qualifier": "VALUE", "value": "9"}],
        },
    )
    with pytest.raises(d.FarmError) as error:
        d.apply_extraction_result(tx, job, token, expected_version=1, matches=[recognized])
    assert error.value.code == "VERSION_CONFLICT"
    applied = d.apply_extraction_result(tx, job, token, expected_version=2, matches=[recognized])
    result = tx.versions[(saved["document_id"], 3)]["payload"]["samples"][0]
    assert applied["version"] == 3 and result["sample"]["institution"] is None
    assert result["sample"]["sample_number"] == "0" and result["results"][0]["value"] == "0.000"
    assert result["field_sources"]["sample.institution"]["origin"] == "MANUAL"
    assert result["field_sources"]["sample.sample_number"]["origin"] == "AUTO"
    assert d.apply_extraction_result(tx, job, token, expected_version=2, matches=[recognized])["replayed"]
    assert len(tx.versions) == 3 and not any(j["model_attempted_at"] for j in tx.jobs.values())


def test_replaced_original_or_stopped_document_blocks_old_worker():
    tx = MemoryTx()
    saved, version, _ = create(tx)
    job, token = claimed(tx, saved)
    replacement = tx.asset("b" * 64)
    d.save_v2(
        tx,
        request(replacement, editable(version), 1),
        UUID(saved["document_id"]),
        source_evidence=seal(tx, replacement),
    )
    for action in [
        lambda: d.read_claim(tx, job, token),
        lambda: d.apply_extraction_result(tx, job, token, expected_version=2, matches=[]),
    ]:
        with pytest.raises(d.FarmError) as error:
            action()
        assert error.value.code == "LAB_EXTRACTION_STALE"
    assert len(tx.versions) == 2


def test_profile_switch_blocks_old_lease_and_late_apply_without_rolling_back_current_profile():
    tx = MemoryTx()
    saved, version, asset = create(tx)
    job, token = claimed(tx, saved)
    rows = editable(version)
    rows[0]["sample"]["sample_number"] = "当前人工编号"
    newer = d.save_v2(
        tx, request(asset, rows, 1), UUID(saved["document_id"]), extractor_profile="FIELD_PROFILE_V2"
    )
    recognized = match(version["samples"][0]["sample_id"], **{"sample.institution": "旧配置迟到字段"})
    for action in [
        lambda: d.read_claim(tx, job, token),
        lambda: d.renew_extraction(tx, job, token),
        lambda: d.apply_extraction_result(tx, job, token, expected_version=2, matches=[recognized]),
    ]:
        with pytest.raises(d.FarmError) as error:
            action()
        assert error.value.code == "LAB_EXTRACTION_STALE"
    current = tx.versions[(saved["document_id"], 2)]["payload"]
    assert current["source"]["extractor_profile"] == "FIELD_PROFILE_V2"
    assert current["samples"][0]["sample"]["institution"] is None
    assert len(tx.versions) == 2 and not d.read_extraction_job(tx, job)["is_current_source"]
    assert d.read_extraction_job(tx, UUID(newer["extraction_job_id"]))["is_current_source"]


def test_stale_profile_claim_is_retired_and_does_not_starve_current_profile():
    tx = MemoryTx()
    saved, version, asset = create(tx)
    old_job, _ = claimed(tx, saved)
    tx.now += timedelta(seconds=1)
    rows = editable(version)
    rows[0]["sample"]["sample_number"] = "新配置编号"
    newer = d.save_v2(
        tx, request(asset, rows, 1), UUID(saved["document_id"]), extractor_profile="FIELD_PROFILE_V2"
    )
    tx.now = tx.jobs[str(old_job)]["lease_until"] + timedelta(seconds=1)
    assert d.claim_extraction(tx) is None
    assert tx.jobs[str(old_job)]["status"] == "STALE"
    assert d.claim_extraction(tx)["job_id"] == UUID(newer["extraction_job_id"])


def test_profile_candidate_selection_never_relabels_old_profile_and_can_use_new_profile():
    tx = MemoryTx()
    saved, version, asset = create(tx)
    old_job, old_token = claimed(tx, saved)
    candidate = {
        "candidate_id": "same-candidate-key",
        "fields": {"sample.institution": "旧配置候选"},
        "evidence": {
            "sample.institution": [{"page_no": 1, "quote": "旧配置候选", "basis": "PDF_CELL", "bbox": None}]
        },
    }
    d.store_extraction_result(tx, old_job, old_token, {"candidates": [candidate]})
    d.apply_extraction_result(tx, old_job, old_token, expected_version=1, matches=[])
    rows = editable(version)
    rows[0]["sample"]["sample_number"] = "新配置编号"
    newer = d.save_v2(
        tx, request(asset, rows, 1), UUID(saved["document_id"]), extractor_profile="FIELD_PROFILE_V2"
    )
    current = tx.versions[(saved["document_id"], 2)]["payload"]
    linked = editable(current)
    linked[0]["candidate_id"] = "same-candidate-key"
    with pytest.raises(d.FarmError) as error:
        d.save_v2(
            tx, request(asset, linked, 2), UUID(saved["document_id"]), extractor_profile="FIELD_PROFILE_V2"
        )
    assert error.value.code == "VERSION_CONFLICT" and len(tx.versions) == 2
    new_job, new_token = claimed(tx, newer)
    candidate["fields"]["sample.institution"] = "新配置候选"
    candidate["evidence"]["sample.institution"][0]["quote"] = "新配置候选"
    d.store_extraction_result(tx, new_job, new_token, {"candidates": [candidate]})
    d.save_v2(tx, request(asset, linked, 2), UUID(saved["document_id"]), extractor_profile="FIELD_PROFILE_V2")
    applied = tx.versions[(saved["document_id"], 3)]["payload"]["samples"][0]
    assert applied["sample"]["institution"] == "新配置候选"
    assert applied["field_sources"]["sample.institution"]["profile"] == "FIELD_PROFILE_V2"


def test_new_extractor_profile_still_reuses_unknown_model_attempt_semantics():
    tx = MemoryTx()
    saved, version, asset = create(tx)
    old_job, old_token = claimed(tx, saved)
    assert d.mark_model_attempt(tx, old_job, old_token, "c" * 64, "fixed-model")["decision"] == "CALL"
    rows = editable(version)
    rows[0]["sample"]["sample_number"] = "配置升级"
    newer = d.save_v2(
        tx, request(asset, rows, 1), UUID(saved["document_id"]), extractor_profile="FIELD_PROFILE_V2"
    )
    job, token = claimed(tx, newer)
    assert d.mark_model_attempt(tx, job, token, "c" * 64, "fixed-model")["decision"] == "UNKNOWN_STOP"
    assert sum(j["model_attempted_at"] is not None for j in tx.jobs.values()) == 1


def test_unmatched_samples_remain_candidates_and_only_explicit_target_gets_its_values():
    tx = MemoryTx()
    saved, version, asset = create(tx)
    job, token = claimed(tx, saved)
    candidates = [
        {
            "candidate_id": key,
            "fields": {"sample.institution": label},
            "evidence": {
                "sample.institution": [{"page_no": 1, "quote": label, "basis": "PDF_CELL", "bbox": None}],
            },
        }
        for key, label in [("candidate-A", "甲机构"), ("candidate-B", "乙机构")]
    ]
    d.store_extraction_result(tx, job, token, {"candidates": candidates})
    d.apply_extraction_result(tx, job, token, expected_version=1, matches=[])
    assert len(tx.versions) == 1 and len(d.read_extraction_job(tx, job)["candidates"]) == 2
    rows = editable(version)
    b = tx.unit()
    new = sample(b)
    new["candidate_id"] = "candidate-B"
    rows.append(new)
    d.save_v2(tx, request(asset, rows, 1), UUID(saved["document_id"]))
    current = tx.versions[(saved["document_id"], 2)]["payload"]
    assert current["samples"][0]["sample"]["institution"] is None
    assert current["samples"][1]["sample"]["institution"] == "乙机构"
    assert current["samples"][1]["field_sources"]["sample.institution"]["origin"] == "AUTO"
    assert len(tx.docs) == 1 and len(tx.jobs) == 1


def candidate_for_current(tx, saved, fields):
    job, token = claimed(tx, saved)
    candidate = {
        "candidate_id": "explicit-current-candidate", "fields": fields,
        "evidence": {key: [{"page_no": 1, "quote": "合成原件明确原文",
                           "basis": "PDF_CELL", "bbox": None}] for key in fields},
    }
    d.store_extraction_result(tx, job, token, {"candidates": [candidate], "issues": []})
    return candidate


def test_candidate_values_for_existing_blank_sample_keep_auto_original_evidence():
    tx = MemoryTx()
    saved, version, asset = create(tx)
    candidate_for_current(tx, saved, {"sample.institution": "原件机构"})
    rows = editable(version)
    rows[0].update(candidate_id="explicit-current-candidate")
    rows[0]["sample"]["institution"] = "原件机构"
    d.save_v2(tx, request(asset, rows, 1), UUID(saved["document_id"]))
    row = tx.versions[(saved["document_id"], 2)]["payload"]["samples"][0]
    assert row["sample"]["institution"] == "原件机构"
    assert "sample.institution" not in row["protected_paths"]
    assert row["field_sources"]["sample.institution"]["origin"] == "AUTO"
    assert row["field_sources"]["sample.institution"]["evidence"][0]["quote"] == "合成原件明确原文"


def test_candidate_cannot_override_protected_zero_and_explicit_manual_clear():
    tx = MemoryTx()
    saved, version, asset = create(tx)
    rows = editable(version)
    rows[0]["dirty_paths"] = ["sample.institution", "results"]
    rows[0]["results"] = [{"name": "人工项目", "qualifier": "VALUE", "value": "0"}]
    changed = d.save_v2(tx, request(asset, rows, 1), UUID(saved["document_id"]))
    current = tx.versions[(saved["document_id"], 2)]["payload"]
    old = current["samples"][0]
    values = {"sample.institution": "原件机构", "results": [{"name": "原件项目", "qualifier": "VALUE",
                                                         "value": "9"}]}
    candidate_for_current(tx, changed, values)
    rows = editable(current)
    rows[0]["candidate_id"] = "explicit-current-candidate"
    rows[0]["sample"]["institution"] = "原件机构"
    rows[0]["results"] = values["results"]
    d.save_v2(tx, request(asset, rows, 2), UUID(saved["document_id"]))
    row = tx.versions[(saved["document_id"], 3)]["payload"]["samples"][0]
    assert row["sample"]["institution"] is None and row["results"][0]["value"] == "0"
    assert row["field_sources"]["sample.institution"] == old["field_sources"]["sample.institution"]
    assert row["field_sources"]["results"] == old["field_sources"]["results"]


def test_explicit_dirty_candidate_value_remains_a_manual_change():
    tx = MemoryTx()
    saved, version, asset = create(tx)
    candidate_for_current(tx, saved, {"sample.institution": "原件机构"})
    rows = editable(version)
    rows[0]["candidate_id"] = "explicit-current-candidate"
    rows[0]["sample"]["institution"] = "原件机构"
    rows[0]["dirty_paths"] = ["sample.institution"]
    d.save_v2(tx, request(asset, rows, 1), UUID(saved["document_id"]))
    row = tx.versions[(saved["document_id"], 2)]["payload"]["samples"][0]
    assert row["field_sources"]["sample.institution"]["origin"] == "MANUAL"
    assert "sample.institution" in row["protected_paths"]


def test_candidate_omitted_field_never_turns_independent_input_into_auto():
    tx = MemoryTx()
    saved, version, asset = create(tx)
    candidate_for_current(tx, saved, {"sample.institution": "原件机构"})
    rows = editable(version)
    rows[0]["candidate_id"] = "explicit-current-candidate"
    rows[0]["sample"].update(institution="原件机构", sampling_location="独立手填地点")
    d.save_v2(tx, request(asset, rows, 1), UUID(saved["document_id"]))
    row = tx.versions[(saved["document_id"], 2)]["payload"]["samples"][0]
    assert row["field_sources"]["sample.institution"]["origin"] == "AUTO"
    assert row["field_sources"]["sample.sampling_location"]["origin"] == "MANUAL"
    assert row["sample"]["sampling_location"] == "独立手填地点"


def current_with_matrix_auto_and_two_candidates(tx):
    saved, version, asset = create(tx)
    job, token = claimed(tx, saved)
    candidates = [
        {"candidate_id": name, "fields": {path: value}, "evidence": {path: [
            {"page_no": 1, "quote": quote, "basis": "PDF_CELL", "bbox": None},
        ]}}
        for name, path, value, quote in [
            ("matrix-only", "sample.sample_matrix", "鱼体", "原件基质：鱼体"),
            ("institution-only", "sample.institution", "另一候选机构", "原件机构：另一候选机构"),
        ]
    ]
    d.store_extraction_result(tx, job, token, {"candidates": candidates, "issues": []})
    rows = editable(version)
    rows[0]["candidate_id"] = "matrix-only"
    rows[0]["sample"]["sample_matrix"] = "鱼体"
    d.save_v2(tx, request(asset, rows, 1), UUID(saved["document_id"]))
    d.apply_extraction_result(tx, job, token, expected_version=2, matches=[])
    return saved, tx.versions[(saved["document_id"], 2)]["payload"], asset


def test_partial_candidate_preserves_other_previous_auto_value_and_original_quote():
    tx = MemoryTx()
    saved, current, asset = current_with_matrix_auto_and_two_candidates(tx)
    old = current["samples"][0]
    assert old["field_sources"]["sample.sample_matrix"]["origin"] == "AUTO"
    rows = editable(current)
    rows[0]["candidate_id"] = "institution-only"
    rows[0]["sample"]["institution"] = "另一候选机构"
    d.save_v2(tx, request(asset, rows, 2), UUID(saved["document_id"]))
    row = tx.versions[(saved["document_id"], 3)]["payload"]["samples"][0]
    assert row["sample"]["sample_matrix"] == "鱼体"
    assert row["field_sources"]["sample.sample_matrix"] == old["field_sources"]["sample.sample_matrix"]
    assert "sample.sample_matrix" not in row["protected_paths"]
    assert row["field_sources"]["sample.institution"]["origin"] == "AUTO"


def test_partial_candidate_still_allows_explicit_manual_clear_of_old_auto_field():
    tx = MemoryTx()
    saved, current, asset = current_with_matrix_auto_and_two_candidates(tx)
    rows = editable(current)
    rows[0]["candidate_id"] = "institution-only"
    rows[0]["sample"].update(institution="另一候选机构", sample_matrix=None)
    rows[0]["dirty_paths"] = ["sample.sample_matrix"]
    d.save_v2(tx, request(asset, rows, 2), UUID(saved["document_id"]))
    row = tx.versions[(saved["document_id"], 3)]["payload"]["samples"][0]
    assert row["sample"]["sample_matrix"] is None
    assert row["field_sources"]["sample.sample_matrix"]["origin"] == "MANUAL"
    assert "sample.sample_matrix" in row["protected_paths"]
    assert row["field_sources"]["sample.institution"]["origin"] == "AUTO"


def test_bad_page_unknown_sample_and_unverified_model_marker_never_write():
    tx = MemoryTx()
    saved, version, _ = create(tx)
    job, token = claimed(tx, saved)
    old = copy.deepcopy(tx.versions)
    bad = match(version["samples"][0]["sample_id"], **{"sample.institution": "机构"})
    bad["evidence"]["sample.institution"][0]["page_no"] = 3
    wrong_result_page = match(
        version["samples"][0]["sample_id"],
        **{
            "results": [{"name": "合成项目", "qualifier": "VALUE", "value": "0", "page": 99}],
        },
    )
    for invalid in [bad, wrong_result_page, match(uuid4(), **{"sample.institution": "机构"})]:
        with pytest.raises(d.FarmError):
            d.apply_extraction_result(tx, job, token, expected_version=1, matches=[invalid])
    assert tx.versions == old
    with pytest.raises(d.FarmError):
        d.store_model_result(tx, job, token, "c" * 64, {})


def test_candidate_result_rejects_scope_fields_raw_pages_duplicates_and_bad_proof():
    tx = MemoryTx()
    saved, _, _ = create(tx)
    job, token = claimed(tx, saved)
    candidate = {
        "candidate_id": "known-candidate",
        "fields": {"sample.institution": "原文机构"},
        "evidence": {
            "sample.institution": [{"page_no": 1, "quote": "原文机构", "basis": "PDF_CELL", "bbox": None}]
        },
    }
    bad_field = copy.deepcopy(candidate)
    bad_field["fields"] = {"unit_id": str(uuid4())}
    bad_page = copy.deepcopy(candidate)
    bad_page["evidence"]["sample.institution"][0]["page_no"] = 3
    bad_result = {
        "candidate_id": "result-page",
        "fields": {
            "results": [
                {
                    "name": "合成项目",
                    "qualifier": "VALUE",
                    "value": "0",
                    "page": 99,
                }
            ]
        },
        "evidence": {"results": [{"page_no": 1, "quote": "0", "basis": "PDF_CELL", "bbox": None}]},
    }
    for value in [
        {"candidates": [candidate], "pages": []},
        {"candidates": [candidate, candidate]},
        {"candidates": [bad_field]},
        {"candidates": [bad_page]},
        {"candidates": [bad_result]},
        {"candidates": [candidate], "issues": "not-array"},
    ]:
        with pytest.raises(d.FarmError):
            d.store_extraction_result(tx, job, token, value)
    assert tx.jobs[str(job)]["extraction_result"] is None


def test_public_job_any_base_read_does_not_expose_private_worker_or_expand_claim():
    tx = MemoryTx()
    a, b = tx.unit(), tx.unit()
    saved, _, _ = create(tx, [sample(a), sample(b)])
    job = UUID(saved["extraction_job_id"])
    tx.write_units, tx.read_bases, tx.grants = {str(a)}, {tx.units[str(a)]}, set()
    status = d.read_extraction_job(tx, job)
    assert status["status"] == "PENDING"
    assert not {"lease_token", "lease_owner", "source_evidence", "model_result"} & set(status)
    tx.grants = {"lab.edit"}
    with pytest.raises(d.FarmError):
        d.claim_extraction(tx, job)
    assert tx.jobs[str(job)]["status"] == "PENDING"
    tx.org = uuid4()
    with pytest.raises(d.FarmError):
        d.read_extraction_job(tx, job)


@pytest.mark.parametrize("status,linked", [("DISABLED", None), ("ACTIVE", "linked-admin")])
def test_worker_uses_current_active_independent_identity_not_old_creator(status, linked):
    tx = MemoryTx()
    saved, _, _ = create(tx)
    tx.jobs[saved["extraction_job_id"]]["created_by"] = uuid4()
    tx.user_status, tx.linked_admin = status, linked
    with pytest.raises(d.FarmError) as error:
        d.claim_extraction(tx, UUID(saved["extraction_job_id"]))
    assert error.value.status == 403
    tx.user_status, tx.linked_admin = "ACTIVE", None
    assert d.claim_extraction(tx, UUID(saved["extraction_job_id"]))


def test_legacy_projection_is_lazy_preserves_clear_and_can_apply_without_rewriting_old_version():
    tx = MemoryTx()
    unit, asset, identity = tx.unit(), tx.asset(), uuid4()
    old = {
        "unit_id": str(unit),
        "batch_id": None,
        "unit_ids": [str(unit)],
        "asset_id": str(asset),
        "title": "旧资料",
        "filename": None,
        "status": "ACTIVE",
        "reason": "旧记录",
        "sample": {"institution": "旧机构"},
        "results": [],
    }
    tx.insert(
        "lab_documents",
        {
            "organization_id": tx.org,
            "document_id": identity,
            "unit_id": unit,
            "batch_id": None,
            "unit_ids": [unit],
            "model_version": 1,
            "current_version": 2,
            "title": "旧资料",
            "status": "ACTIVE",
            "created_by": tx.actor,
        },
    )
    for ver in [1, 2]:
        data = copy.deepcopy(old)
        if ver == 2:
            data["sample"]["institution"] = None
        tx.insert(
            "lab_document_versions",
            {
                "organization_id": tx.org,
                "document_id": identity,
                "version": ver,
                "asset_id": asset,
                "payload": data,
                "created_by": tx.actor,
            },
        )
    originals = copy.deepcopy(tx.versions)
    projected = d.project_legacy(identity, tx.versions[(str(identity), 2)]["payload"])
    assert projected["samples"][0]["sample_id"] == str(d.legacy_sample_id(identity))
    assert not {"sample", "results", "unit_id", "batch_id"} & set(projected)
    assert tx.versions == originals
    queued = d.queue_source_extraction(tx, identity, 2)
    assert queued["phase"] == "LOCAL_PARSE" and queued["source_evidence"] is None
    claim = d.claim_extraction(tx, queued["job_id"])
    source = d.read_claim(tx, claim["job_id"], claim["lease_token"])["document"]
    assert "sample.institution" in source["samples"][0]["protected_paths"]
    d.store_source_evidence(tx, claim["job_id"], claim["lease_token"], seal(tx, asset))
    d.apply_extraction_result(
        tx,
        claim["job_id"],
        claim["lease_token"],
        expected_version=2,
        matches=[
            match(
                source["samples"][0]["sample_id"],
                **{"sample.institution": "机器覆盖", "sample.sample_number": "样本1"},
            )
        ],
    )
    assert tx.versions[(str(identity), 1)] == originals[(str(identity), 1)]
    assert tx.versions[(str(identity), 2)] == originals[(str(identity), 2)]
    applied = tx.versions[(str(identity), 3)]["payload"]
    assert not {"sample", "results", "unit_id", "batch_id"} & set(applied)
    assert applied["samples"][0]["sample"]["institution"] is None
    assert applied["samples"][0]["sample"]["sample_number"] == "样本1"


def test_sql_candidate_keeps_company_rls_legacy_shape_and_one_semantic_model_attempt():
    sql = (Path(__file__).parents[2] / "sql/postgresql/farm/111_lab_documents_v2.sql").read_text()
    assert sql.count("\nBEGIN;") == sql.count("\nCOMMIT;") == 1
    assert "model_version=1 AND (unit_id IS NULL)<>(batch_id IS NULL)" in sql
    assert "model_version=2 AND unit_id IS NULL AND batch_id IS NULL" in sql
    assert "FORCE ROW LEVEL SECURITY" in sql and "WITH CHECK(organization_id=farm.company())" in sql
    assert "GRANT SELECT,INSERT,UPDATE" in sql and "GRANT ALL" not in sql
    assert "WHERE model_attempted_at IS NOT NULL" in sql
    assert "source_sha256,provider_profile,model_input_sha256" in sql
    assert "LAB_EXTRACTION_SOURCE_IMMUTABLE" in sql and "LAB_EXTRACTION_RESULT_IMMUTABLE" in sql
    assert "UPDATE farm.lab_document_versions" not in sql
