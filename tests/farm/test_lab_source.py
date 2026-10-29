import gzip
import hashlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from reportlab.pdfgen import canvas
from test_lab_documents_v2 import MemoryTx, editable, request, sample
from test_lab_documents_v2 import seal as memory_seal

from huahai_iot_farm import lab_documents, lab_source
from huahai_iot_farm.repository import FarmError


def original(tmp_path):
    stream = io.BytesIO()
    page = canvas.Canvas(stream, invariant=1)
    page.drawString(30, 700, "Synthetic laboratory original 0.01 mg/kg")
    page.save()
    raw = stream.getvalue()
    asset = {"asset_id": uuid4(), "sha256": hashlib.sha256(raw).hexdigest(),
             "byte_size": len(raw), "content_type": "application/pdf"}
    (tmp_path / str(asset["asset_id"])).write_bytes(raw)
    return asset


def test_real_original_sealed_in_private_cache_and_bound_to_exact_bytes(tmp_path):
    asset = original(tmp_path)
    seal = lab_source.materialize(tmp_path, {"asset": asset})
    value = lab_source.read_evidence(tmp_path, seal)
    assert value["source"]["sha256"] == asset["sha256"] and value["page_count"] == 1
    assert "0.01" in value["pages"][0]["text"]
    assert (tmp_path / seal.reference).stat().st_mode & 0o777 == 0o600
    assert lab_source.materialize(tmp_path, {"seal": seal.model_dump(mode="json")}) == seal


def test_replay_does_not_parse_or_require_private_file(tmp_path, monkeypatch):
    monkeypatch.setattr(lab_source, "extract_evidence", lambda *_: pytest.fail("已保存操作不得再次解析"))
    assert lab_source.materialize(tmp_path, {"replayed": True}) is None


@pytest.mark.parametrize("kind", ["changed", "symlink", "wrong_source", "truncated", "traversal", "deflate"])
def test_evidence_cache_tampering_or_unavailable_is_chinese_conflict(tmp_path, kind):
    asset = original(tmp_path)
    seal = lab_source.materialize(tmp_path, {"asset": asset})
    path = tmp_path / seal.reference
    if kind == "changed":
        path.write_bytes(gzip.compress(b"{}"))
    elif kind == "symlink":
        raw = path.read_bytes()
        path.unlink()
        other = tmp_path / "other"
        other.write_bytes(raw)
        path.symlink_to(other)
    elif kind == "wrong_source":
        seal = seal.model_copy(update={"source_sha256": "a" * 64})
    elif kind == "truncated":
        path.write_bytes(path.read_bytes()[:16])
    elif kind == "deflate":
        raw = bytearray(path.read_bytes())
        raw[12] ^= 0xff
        path.write_bytes(raw)
    else:
        seal = seal.model_copy(update={"reference": "../outside.json.gz"})
    with pytest.raises(FarmError) as error:
        lab_source.read_evidence(tmp_path, seal)
    assert error.value.status == 409 and "证据" in error.value.message


def test_source_mismatch_never_produces_publishable_seal(tmp_path):
    asset = original(tmp_path)
    asset["sha256"] = "b" * 64
    with pytest.raises(FarmError) as error:
        lab_source.materialize(tmp_path, {"asset": asset})
    assert error.value.status == 409
    assert not list(tmp_path.glob("lab-evidence-*"))


def test_fifo_cache_rejected_before_open_can_wait_for_writer(tmp_path):
    asset = original(tmp_path)
    seal = lab_source.materialize(tmp_path, {"asset": asset})
    path = tmp_path / seal.reference
    path.unlink()
    os.mkfifo(path)
    code = """
import json,sys
from pathlib import Path
from huahai_iot_farm.lab_models import SourceEvidence
from huahai_iot_farm.lab_source import read_evidence
from huahai_iot_farm.repository import FarmError
try:read_evidence(Path(sys.argv[1]),SourceEvidence.model_validate_json(sys.argv[2]))
except FarmError as error:
 assert error.status==409 and '证据' in error.message
 print('FIFO_REJECTED')
else:raise AssertionError('FIFO accepted')
"""
    child = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path), json.dumps(seal.model_dump(mode="json"))],
        env={"PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")},
        capture_output=True, timeout=10, check=True,
    )
    assert child.stdout.strip() == b"FIFO_REJECTED"


def test_partial_sample_preflight_keeps_existing_processor_without_blocking_own_correction():
    tx = MemoryTx()
    a, b = tx.unit(), tx.unit()
    asset = tx.asset()
    saved = lab_documents.save_v2(
        tx, request(asset, [sample(a), sample(b)]), source_evidence=memory_seal(tx, asset),
        extractor_profile="original-processor",
    )
    version = tx.versions[(saved["document_id"], 1)]["payload"]
    rows = editable(version)
    rows[0]["sample"]["institution"] = "本人塘资料更正"
    rows[0]["dirty_paths"] = ["sample.institution"]
    tx.write_units = {str(a)}
    body = request(asset, rows, 1)
    prepared = lab_source.prepare(tx, body, saved["document_id"])
    assert prepared["extractor_profile"] == "original-processor"
    result = lab_documents.save_v2(
        tx, body, saved["document_id"], source_evidence=prepared["seal"],
        extractor_profile=prepared["extractor_profile"],
    )
    assert result["version"] == 2
    after = tx.versions[(saved["document_id"], 2)]["payload"]
    assert after["source"]["extractor_profile"] == "original-processor"
    assert after["samples"][1] == version["samples"][1]
    replay = lab_source.prepare(tx, body, saved["document_id"])
    assert replay == {"replayed": True}
