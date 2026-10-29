from copy import deepcopy

from test_quality_report_lab import document, report, standards

from huahai_iot_farm import quality_report_lab as lab


def multi():
    value = document()
    base = value["payload"]
    rows = []
    for identity, unit, result in [("a", "pond", "4"), ("b", "other", "100")]:
        rows.append({"sample_id": identity, "sample_version": 1, "unit_id": unit, "batch_id": None,
                     "unit_ids": [unit], "sample": deepcopy(base["sample"]),
                     "results": [{**base["results"][0], "value": result, "raw_result": result}],
                     "field_sources": {}})
    value["payload"] = {"schema_version": 2, "title": base["title"], "filename": "原件.pdf",
                        "status": "ACTIVE", "asset_id": "asset", "source": {"generation": "source"},
                        "samples": rows}
    return value


def test_other_pond_sample_is_absent_from_target_facts_and_original_payload_is_unchanged():
    source = multi()
    before = deepcopy(source)
    rows = lab.expand_documents([source], {**report(), "unit_ids": ["pond"]})
    assert len(rows) == 1 and rows[0]["sample_id"] == "a"
    assert "100" not in repr(rows) and "samples" not in rows[0]["payload"]
    assert source == before
    result = lab.summarize(rows, report(), standards())
    assert result["documents_count"] == 1 and len(result["results"]) == 1
    assert result["results"][0]["sample_id"] == "a" and result["results"][0]["value"] == "4"


def test_two_samples_count_one_original_and_do_not_share_uncertain_or_future_flags():
    source = multi()
    for row in source["payload"]["samples"]:
        row["unit_id"], row["unit_ids"] = "pond", ["pond"]
    rows = lab.expand_documents([source], {**report(), "unit_ids": ["pond"]})
    result = lab.summarize(rows, report(), standards(), uncertain_ids={"doc:a"}, future_ids={"doc:b"})
    assert result["documents_count"] == 1 and len(result["documents"]) == 2
    a, b = result["results"]
    assert a["outcome"] == "INSUFFICIENT" and a["sample_time_state"] != "FUTURE_REFERENCE"
    assert b["sample_time_state"] == "FUTURE_REFERENCE" and b["outcome"] == "INSUFFICIENT"
    assert result["available_results"] == 1


def test_declared_batch_sample_remains_attached_when_its_old_unit_is_not_in_current_window():
    source = multi()
    source["payload"]["samples"][1]["unit_id"] = None
    source["payload"]["samples"][1]["batch_id"] = "batch"
    rows = lab.expand_documents([source], {**report("BATCH"), "unit_ids": ["pond"]})
    assert len(rows) == 2
    result = lab.summarize(rows, report("BATCH"), standards())
    assert result["results"][0]["subject_scope"] == "POND_CONTEXT_SAMPLE"
    assert result["results"][1]["subject_scope"] == "DECLARED_BATCH_SAMPLE"


def test_legacy_projection_keeps_same_object_and_plain_summary_has_no_new_sample_fields():
    source = document()
    rows = lab.expand_documents([source], {**report(), "unit_ids": ["pond"]})
    assert rows[0] is source
    result = lab.summarize(rows, report(), standards())
    assert "sample_id" not in result["documents"][0] and "sample_id" not in result["results"][0]


def test_reopened_batch_does_not_extend_unknown_samples_via_same_original_document_id():
    current = {**report("BATCH"), "unit_ids": ["pond"], "period_correction_only": True,
               "period_reference_sources": {"LAB": ["doc"]}, "period_reference_sample_refs": ["doc:a"]}
    source = multi()
    for row in source["payload"]["samples"]:
        row["unit_ids"], row["unit_id"] = ["pond"], "pond"
        row["sample"].update(sampled_at=None, sample_date=None)
    a, b = lab.expand_documents([source], current)
    assert lab.retained_in_original_window(a, current)
    assert not lab.retained_in_original_window(b, current)
    b["payload"]["sample"]["sample_date"] = "2026-10-28"
    assert lab.retained_in_original_window(b, current)


def test_legacy_formal_sample_identity_is_recoverable_without_guessing_new_sample_ids():
    from huahai_iot_farm.lab_documents import legacy_sample_id

    payload = {"summary": {"lab": {"documents": [{"document_id": "doc"}]}}}
    assert lab.previous_sample_references(payload) == ["doc:" + str(legacy_sample_id("doc"))]
