import re
from copy import deepcopy
from io import BytesIO
from uuid import uuid4

import pytest
from pypdf import PdfWriter
from test_lab_document_evidence import escaped_object_pdf, original, pdf_bytes
from test_report_scenario_audit_standard_source import SAMPLE, result, standard

from huahai_iot_farm import quality_standard_source as source
from huahai_iot_farm.lab_document_evidence import EvidenceError, extract_evidence
from huahai_iot_farm.quality_report_analysis import compare_lab, compare_water
from huahai_iot_farm.quality_report_models import StandardSave
from huahai_iot_farm.repository import FarmError


def test_page_index_uses_pdf_physical_pages_even_for_scans_and_printed_page_labels(tmp_path):
    path, sha, size, content_type = original(tmp_path, pdf_bytes(scanned=True))
    asset = dict(asset_id=path.name, sha256=sha, byte_size=size, content_type=content_type)
    sealed = source.materialize(tmp_path, asset)
    assert sealed == {**asset, "page_count": 2, "index_version": "STANDARD_PDF_PAGE_INDEX_V1"}
    assert source.original_bytes(path, asset) == pdf_bytes(scanned=True)
    raw = path.read_bytes()
    path.write_bytes(raw[:-1] + b"X")
    with pytest.raises(FarmError, match="指纹不一致"):
        source.original_bytes(path, asset)
    with pytest.raises(FarmError, match="无法核对"):
        source.materialize(tmp_path, asset)


def test_large_standard_index_only_does_not_apply_lab_extraction_page_limit(tmp_path):
    writer = PdfWriter()
    for _ in range(60):
        writer.add_blank_page(width=612, height=792)
    stream = BytesIO()
    writer.write(stream)
    args = original(tmp_path, stream.getvalue())
    with pytest.raises(EvidenceError, match="PDF_PAGE_LIMIT"):
        extract_evidence(*args)
    index = extract_evidence(*args, index_only=True)
    assert index["page_count"] == 60 and "pages" not in index


@pytest.mark.parametrize(
    "raw,error",
    [
        (escaped_object_pdf(b"/O#70enAction", b"<< /S /Java#53cript /J#53 (test) >>"), "PDF_UNSAFE"),
        (b"%PDF-1.7\nnot a real document", "DOCUMENT_PARSE_FAILED"),
    ],
)
def test_pdf_index_rejects_active_or_malformed_documents(tmp_path, raw, error):
    with pytest.raises(EvidenceError, match=error):
        extract_evidence(*original(tmp_path, raw), index_only=True)


def _attachment(asset_id):
    return {
        "asset_id": asset_id,
        "sha256": "a" * 64,
        "byte_size": 1234,
        "content_type": "application/pdf",
        "page_count": 2,
        "index_version": "STANDARD_PDF_PAGE_INDEX_V1",
    }


@pytest.mark.parametrize("value,expected", [("1", "PASS"), ("6", "FAIL")])
def test_sealed_attachment_and_manual_confirmation_permit_formal_comparison(value, expected):
    asset_id = str(uuid4())
    data = standard(asset_id=asset_id, source_attachment=_attachment(asset_id))
    analyzed = compare_lab(result(value), SAMPLE, [data], "2026-10-01")
    assert analyzed["outcome"] == expected
    entry = analyzed["comparisons"][0]
    assert entry["source_attachment"] == data["source_attachment"]
    assert entry["clause_page"] == 2 and entry["standard_version"] == 1
    assert entry["source_evidence_state"] == "MANUALLY_VERIFIED"


@pytest.mark.parametrize("change", ["asset", "digest", "page", "no_page", "unverified", "index", "bool_size"])
def test_bad_binding_or_unverified_clause_is_not_rescued_by_source_url(change):
    asset_id = str(uuid4())
    data = standard(
        asset_id=asset_id,
        source_attachment=_attachment(asset_id),
        official_url="https://publisher.example.org/synthetic",
    )
    if change == "asset":
        data["asset_id"] = str(uuid4())
    if change == "digest":
        data["source_attachment"]["sha256"] = "bad"
    if change == "page":
        data["clauses"][0]["page"] = 99
    if change == "no_page":
        data["clauses"][0]["page"] = None
    if change == "unverified":
        data["clauses"][0]["verified"] = False
    if change == "index":
        data["source_attachment"]["index_version"] = "UNPROVEN"
    if change == "bool_size":
        data["source_attachment"]["byte_size"] = True
    analyzed = compare_lab(result(), SAMPLE, [data], "2026-10-01")
    assert analyzed["outcome"] == "INSUFFICIENT"
    assert analyzed["comparisons"][0]["reference_outcome"] == "WITHIN_REFERENCE"


def test_water_binding_is_traceable_without_claiming_field_conformance():
    asset_id = str(uuid4())
    data = standard(asset_id=asset_id, source_attachment=_attachment(asset_id))
    data["category"] = "WATER"
    data["clauses"][0]["metric_code"] = 10020
    rows = compare_water(
        [
            {
                "key": "channel",
                "metric_code": 10020,
                "label": "合成指标",
                "unit": "mg/kg",
                "daily": [{"date": "2026-10-01", "minimum": "1", "maximum": "1"}],
            }
        ],
        [data],
    )
    assert len(rows) == 1 and rows[0]["source_attachment"] == data["source_attachment"]
    assert rows[0]["outcome"] == "INSUFFICIENT" and "基质" in rows[0]["reason"]


def test_client_cannot_supply_a_frozen_source_attachment():
    data = standard()
    del data["standard_id"], data["version"]
    asset_id = str(uuid4())
    data["asset_id"] = asset_id
    with pytest.raises(ValueError, match="source_attachment"):
        StandardSave.model_validate({**data, "source_attachment": _attachment(asset_id)})


def test_formal_pdf_includes_exact_source_hash_and_physical_page(tmp_path):
    from pypdf import PdfReader
    from test_quality_report_pdf import sample_payload

    from huahai_iot_farm.quality_report_pdf import render_report

    asset_id = str(uuid4())
    data = standard(asset_id=asset_id, source_attachment=_attachment(asset_id))
    measured = compare_lab(result(), SAMPLE, [data], "2026-10-01")
    payload = deepcopy(sample_payload())
    payload["summary"]["lab"]["results"] = [measured]
    path = tmp_path / "report.pdf"
    render_report(payload, path)
    text = "\n".join((page.extract_text() or "") for page in PdfReader(path).pages)
    assert re.search(r"原文第\s*2\s*页", text)
    assert "原件 SHA-256：" + "a" * 64 in text
