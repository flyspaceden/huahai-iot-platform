from datetime import date
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from huahai_iot_farm.lab_models import (
    EvidenceLocator,
    ExtractionMatch,
    LabSampleV2,
    LabSaveV2,
    SourceEvidence,
)
from huahai_iot_farm.quality_report_models import LabResult, LabSample, LabSave
from huahai_iot_farm.repository import digest


def row(**updates):
    return {
        "sample_id": uuid4(),
        "unit_id": uuid4(),
        "batch_id": None,
        "sample": LabSample().model_dump(mode="json"),
        "results": [],
        "dirty_paths": [],
        **updates,
    }


def body(**updates):
    return {
        "schema_version": 2,
        "client_command_id": uuid4(),
        "expected_version": 0,
        "asset_id": uuid4(),
        "title": "合成机构资料",
        "filename": None,
        "status": "ACTIVE",
        "samples": [row()],
        "reason": "本地合成上传",
        **updates,
    }


def test_old_lab_save_dump_and_command_digest_remain_exactly_legacy():
    command, unit, asset = (UUID(int=n) for n in [1, 2, 3])
    old = LabSave(
        client_command_id=command,
        unit_id=unit,
        asset_id=asset,
        title="旧资料",
        results=[{"name": "旧项目", "qualifier": "NOT_DETECTED", "raw_result": "未检出"}],
    )
    legacy_sample_fields = {
        "institution",
        "report_number",
        "sample_number",
        "sample_matrix",
        "species_name",
        "sampled_at",
        "sample_date",
        "report_date",
        "sampling_location",
    }
    assert set(LabSample.model_fields) == legacy_sample_fields
    assert set(LabResult.model_fields) == {
        "name",
        "raw_result",
        "qualifier",
        "value",
        "unit",
        "method",
        "lod",
        "loq",
        "page",
        "analyte_form",
    }
    expected = {
        "client_command_id": str(command),
        "expected_version": 0,
        "unit_id": str(unit),
        "batch_id": None,
        "asset_id": str(asset),
        "title": "旧资料",
        "filename": None,
        "sample": {key: None for key in legacy_sample_fields},
        "results": [
            {
                "name": "旧项目",
                "raw_result": "未检出",
                "qualifier": "NOT_DETECTED",
                "value": None,
                "unit": None,
                "method": None,
                "lod": None,
                "loq": None,
                "page": None,
                "analyte_form": None,
            }
        ],
        "status": "ACTIVE",
        "reason": "上传机构检测资料",
    }
    assert old.model_dump(mode="json") == expected
    assert digest({"route": "lab-documents", "payload": old.model_dump(mode="json")}) == digest(
        {"route": "lab-documents", "payload": expected}
    )
    assert "samples" not in LabSave.model_fields and "schema_version" not in LabSave.model_fields


def test_new_model_is_unambiguous_and_does_not_accept_client_source_or_permissions():
    value = body()
    assert LabSaveV2.model_validate(value).schema_version == 2
    with pytest.raises(ValidationError):
        LabSave.model_validate(value)
    for field, val in [("schema_version", 1), ("source_evidence", {}), ("permissions", {})]:
        with pytest.raises(ValidationError):
            LabSaveV2.model_validate({**value, field: val})


def test_stable_ids_unique_targets_and_complete_snapshot_are_required():
    value = body()
    with pytest.raises(ValidationError, match="重复"):
        LabSaveV2.model_validate({**value, "samples": [value["samples"][0], value["samples"][0]]})
    for invalid in [
        row(unit_id=None),
        row(batch_id=uuid4()),
        row(sample={}),
        row(dirty_paths=["unit_ids"]),
        row(dirty_paths=["results", "results"]),
    ]:
        with pytest.raises(ValidationError):
            LabSaveV2.model_validate({**value, "samples": [invalid]})
    assert LabSampleV2.model_validate(row(dirty_paths=["sample.sample_number", "results"])).dirty_paths


def test_clear_and_zero_intent_are_preserved_without_locking_initial_unknown():
    sample = row()
    sample["sample"]["sample_number"] = "0"
    sample["sample"]["report_date"] = date(2026, 10, 29).isoformat()
    sample["results"] = [{"name": "合成项目", "qualifier": "VALUE", "value": "0.000", "unit": "mg/kg"}]
    parsed = LabSampleV2.model_validate(sample)
    assert parsed.results[0].value == "0.000" and parsed.dirty_paths == []
    sample["sample"]["sample_number"] = None
    sample["dirty_paths"] = ["sample.sample_number"]
    assert LabSampleV2.model_validate(sample).sample.sample_number is None


def test_evidence_seal_is_separate_from_body_and_match_requires_provenance():
    value = {
        "asset_id": uuid4(),
        "source_sha256": "a" * 64,
        "byte_size": 100,
        "content_type": "application/pdf",
        "extractor_version": "LAB_DOCUMENT_EVIDENCE_V2",
        "state": "VISUAL_REQUIRED",
        "page_count": 2,
        "reference": "private/synthetic.gz",
        "evidence_sha256": "b" * 64,
    }
    assert SourceEvidence.model_validate(value).state == "VISUAL_REQUIRED"
    for update in [
        {"source_sha256": "bad"},
        {"reference": "https://outside.invalid"},
        {"extractor_version": "LAB_DOCUMENT_EVIDENCE_V1"},
        {"byte_size": True},
        {"content_type": "image/png"},
        {"content_type": "image/jpeg", "page_count": 1, "state": "READY"},
    ]:
        with pytest.raises(ValidationError):
            SourceEvidence.model_validate({**value, **update})
    locator = {"page_no": 1, "quote": "机构原文", "basis": "PDF_TEXT_LAYER", "bbox": None}
    assert EvidenceLocator.model_validate(locator).bbox is None
    with pytest.raises(ValidationError):
        EvidenceLocator.model_validate({**locator, "bbox": [0, 0, float("inf"), 1]})
    with pytest.raises(ValidationError):
        ExtractionMatch(sample_id=uuid4(), fields={"sample.institution": "合成机构"}, evidence={})


# ---- 分类与归属（Task 2） ----

NEW_FIELDS = {"category", "scope_level", "station_ids", "unit_ids", "valid_until"}


def doc(**updates):
    return body(**{"category": "QUALIFICATION", "scope_level": "COMPANY", "samples": [], **updates})


def test_default_category_is_lab_report_and_requires_samples():
    legacy = body()
    parsed = LabSaveV2.model_validate(legacy)
    assert (parsed.category, parsed.scope_level, parsed.station_ids, parsed.unit_ids, parsed.valid_until) == (
        "LAB_REPORT", "UNIT", [], [], None
    )
    # 旧请求的序列化结果（即命令摘要输入）不含任何新字段，与改动前逐字一致
    dumped = parsed.model_dump(mode="json")
    assert not NEW_FIELDS & set(dumped)
    explicit = LabSaveV2.model_validate({**legacy, "category": "LAB_REPORT", "scope_level": "UNIT"})
    assert digest({"route": "lab-documents", "payload": explicit.model_dump(mode="json")}) == digest(
        {"route": "lab-documents", "payload": dumped}
    )
    with pytest.raises(ValidationError, match="至少需要一个样本"):
        LabSaveV2.model_validate({**legacy, "samples": []})


def test_non_default_fields_enter_command_digest():
    station = uuid4()
    dumped = LabSaveV2.model_validate(
        doc(scope_level="STATION", station_ids=[str(station), str(station)], valid_until="2027-01-01")
    ).model_dump(mode="json")
    assert dumped["category"] == "QUALIFICATION" and dumped["scope_level"] == "STATION"
    assert dumped["station_ids"] == [str(station)] and dumped["valid_until"] == "2027-01-01"
    assert "unit_ids" not in dumped


def test_qualification_rejects_samples():
    assert LabSaveV2.model_validate(doc()).samples == []
    with pytest.raises(ValidationError, match="不填写样本"):
        LabSaveV2.model_validate(doc(samples=[row()]))


@pytest.mark.parametrize(
    "scope, stations, units",
    [
        ("UNIT", 0, 0),
        ("UNIT", 1, 1),
        ("STATION", 0, 0),
        ("STATION", 1, 1),
        ("COMPANY", 1, 0),
        ("COMPANY", 0, 1),
    ],
)
def test_scope_level_requires_matching_ids(scope, stations, units):
    value = doc(scope_level=scope, station_ids=[uuid4() for _ in range(stations)],
                unit_ids=[uuid4() for _ in range(units)])
    with pytest.raises(ValidationError, match="归属"):
        LabSaveV2.model_validate(value)


def test_valid_until_only_for_qualification():
    assert LabSaveV2.model_validate(doc(valid_until="2027-06-30")).valid_until == date(2027, 6, 30)
    with pytest.raises(ValidationError, match="有效期"):
        LabSaveV2.model_validate(doc(category="OTHER", valid_until="2027-06-30"))
    with pytest.raises(ValidationError, match="有效期"):
        LabSaveV2.model_validate(body(valid_until="2027-06-30"))


def test_lab_report_cannot_set_station_scope():
    for extra in [{"scope_level": "STATION", "station_ids": [uuid4()]}, {"unit_ids": [uuid4()]}]:
        with pytest.raises(ValidationError, match="样本关联的塘"):
            LabSaveV2.model_validate(body(**extra))
