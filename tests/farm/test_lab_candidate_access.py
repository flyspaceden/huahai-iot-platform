import hashlib
import io
from pathlib import Path
from uuid import uuid4

from PIL import Image
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen.canvas import Canvas

from huahai_iot_farm import lab_candidate_access, lab_source


def test_only_fresh_original_local_candidates_are_returned_and_changed_original_fails_closed(tmp_path):
    if "STSong-Light" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    buffer = io.BytesIO()
    canvas = Canvas(buffer, pagesize=(300, 300))
    canvas.setFont("STSong-Light", 12)
    canvas.drawString(20, 250, "样品编号：S01")
    canvas.drawString(20, 220, "检测机构：模拟机构")
    canvas.save()
    raw = buffer.getvalue()
    asset_id = uuid4()
    asset = {"asset_id": asset_id, "sha256": hashlib.sha256(raw).hexdigest(), "byte_size": len(raw),
             "content_type": "application/pdf"}
    (tmp_path / str(asset_id)).write_bytes(raw)
    seal = lab_source.materialize(tmp_path, {"asset": asset})
    proof = lab_candidate_access.local_candidates(tmp_path, seal)
    assert proof and proof["asset_id"] == str(asset_id) and proof["source_sha256"] == asset["sha256"]
    assert proof["has_visual"] is False
    assert lab_candidate_access.source_unchanged(tmp_path, seal)
    assert proof["candidates"] and all(
        ref["basis"] in {"PDF_TEXT_LAYER", "PDF_CELL"}
        for candidate in proof["candidates"] for refs in candidate["evidence"].values() for ref in refs
    )
    (tmp_path / str(asset_id)).write_bytes(raw + b"changed")
    assert lab_candidate_access.local_candidates(tmp_path, seal) is None
    assert not lab_candidate_access.source_unchanged(tmp_path, seal)
    (tmp_path / str(asset_id)).write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
    assert not lab_candidate_access.source_unchanged(tmp_path, seal)
    assert lab_candidate_access.local_candidates(Path("relative"), seal) is None


def test_fresh_image_evidence_reports_visual_without_model_call(tmp_path):
    buffer = io.BytesIO()
    Image.new("RGB", (30, 30), "white").save(buffer, format="PNG")
    raw = buffer.getvalue()
    asset_id = uuid4()
    asset = {"asset_id": asset_id, "sha256": hashlib.sha256(raw).hexdigest(), "byte_size": len(raw),
             "content_type": "image/png"}
    (tmp_path / str(asset_id)).write_bytes(raw)
    seal = lab_source.materialize(tmp_path, {"asset": asset})
    proof = lab_candidate_access.local_candidates(tmp_path, seal)
    assert proof and proof["has_visual"] is True and proof["candidates"] == []
