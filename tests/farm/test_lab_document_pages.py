import hashlib
import io
import json
from copy import deepcopy

import pytest
from PIL import Image
from reportlab.pdfgen.canvas import Canvas

from huahai_iot_farm import lab_document_pages as pages
from huahai_iot_farm.lab_document_evidence import EXTRACTOR_VERSION, extract_evidence


def source(tmp_path, raw, mime, count=1, selected=None):
    path = tmp_path / "original"
    path.write_bytes(raw)
    selected = list(range(1, count + 1)) if selected is None else selected
    evidence = {
        "extractor_version": EXTRACTOR_VERSION,
        "source": {"sha256": hashlib.sha256(raw).hexdigest(), "byte_size": len(raw), "content_type": mime},
        "page_count": count, "state": "VISUAL_REQUIRED" if selected else "READY",
        "pages": [{"page_no": n, "needs_visual_extraction": n in selected} for n in range(1, count + 1)],
    }
    return path, evidence


def png(size=(80, 60)):
    buffer = io.BytesIO()
    Image.new("RGB", size, "white").save(buffer, format="PNG")
    return buffer.getvalue()


def pdf(count=1, size=(100, 100)):
    buffer = io.BytesIO()
    canvas = Canvas(buffer, pagesize=size)
    for number in range(count):
        canvas.drawString(10, 30, "synthetic " + str(number))
        canvas.showPage()
    canvas.save()
    return buffer.getvalue()


def test_real_evidence_png_renders_derivative_without_changing_original(tmp_path):
    path, expected = source(tmp_path, png(), "image/png")
    evidence = extract_evidence(path, **{
        "expected_sha256": expected["source"]["sha256"],
        "expected_bytes": expected["source"]["byte_size"], "content_type": "image/png",
    })
    before = deepcopy(evidence)
    result = pages.render_visual_pages(path, evidence)
    assert len(result) == 1 and result[0].page_no == 1
    assert result[0].jpeg.startswith(b"\xff\xd8\xff")
    assert (result[0].width, result[0].height) == (80, 60)
    assert path.read_bytes() == png() and evidence == before
    assert "jpeg=" not in repr(result[0])


def test_pdf_more_than_four_selected_pages_are_not_arbitrarily_truncated(tmp_path):
    path, evidence = source(tmp_path, pdf(6), "application/pdf", 6)
    result = pages.render_visual_pages(path, evidence)
    assert [row.page_no for row in result] == [1, 2, 3, 4, 5, 6]
    assert len({row.view_ref for row in result}) == 6


def test_fifty_small_physical_pages_fit_the_existing_contract_without_page_truncation(tmp_path):
    path, evidence = source(tmp_path, pdf(50, (20, 20)), "application/pdf", 50)
    assert [row.page_no for row in pages.render_visual_pages(path, evidence)] == list(range(1, 51))


def test_jpeg_exif_rotation_is_only_a_derived_view_original_hash_remains(tmp_path):
    buffer = io.BytesIO()
    image = Image.new("RGB", (80, 60), "white")
    exif = Image.Exif()
    exif[274] = 6
    image.save(buffer, format="JPEG", exif=exif)
    path, evidence = source(tmp_path, buffer.getvalue(), "image/jpeg")
    got = pages.render_visual_pages(path, evidence)
    assert (got[0].width, got[0].height) == (60, 80)
    assert path.read_bytes() == buffer.getvalue()


def test_selected_physical_page_is_server_fixed_not_footer_number(tmp_path):
    path, evidence = source(tmp_path, pdf(3), "application/pdf", 3, [2, 3])
    result = pages.render_visual_pages(path, evidence)
    assert [row.page_no for row in result] == [2, 3]
    assert pages.render_visual_pages(path, evidence) == result


def test_ready_document_never_spawns_renderer(tmp_path, monkeypatch):
    path, evidence = source(tmp_path, pdf(), "application/pdf", selected=[])
    monkeypatch.setattr(pages.subprocess, "run", lambda *a, **k: pytest.fail("no child needed"))
    assert pages.render_visual_pages(path, evidence) == ()


def test_renderer_busy_is_retryable_but_changed_source_is_not(tmp_path, monkeypatch):
    path, evidence = source(tmp_path, png(), "image/png")
    monkeypatch.setattr(pages, "_SLOTS", type("Busy", (), {"acquire": lambda *_a, **_k: False})())
    with pytest.raises(pages.PageRenderError) as busy:
        pages.render_visual_pages(path, evidence)
    assert busy.value.retryable is True
    changed = deepcopy(evidence)
    changed["source"]["sha256"] = "0" * 64
    with pytest.raises(pages.PageRenderError) as mismatch:
        pages.render_visual_pages(path, changed)
    assert mismatch.value.retryable is False


@pytest.mark.parametrize("mutation", ["sha", "size", "symlink", "directory", "relative"])
def test_changed_or_nonregular_original_rejected_before_child(tmp_path, monkeypatch, mutation):
    path, evidence = source(tmp_path, png(), "image/png")
    if mutation == "sha":
        evidence["source"]["sha256"] = "0" * 64
    elif mutation == "size":
        evidence["source"]["byte_size"] += 1
    elif mutation == "symlink":
        link = tmp_path / "link"
        link.symlink_to(path)
        path = link
    elif mutation == "directory":
        path = tmp_path
    else:
        path = path.relative_to(tmp_path)
    monkeypatch.setattr(pages.subprocess, "run", lambda *a, **k: pytest.fail("source must fail first"))
    with pytest.raises(pages.PageRenderError):
        pages.render_visual_pages(path, evidence)


def test_renderer_rejects_mime_mismatch_and_unsafe_pdf(tmp_path):
    path, evidence = source(tmp_path, png(), "application/pdf")
    with pytest.raises(pages.PageRenderError, match="结果不完整"):
        pages.render_visual_pages(path, evidence)
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf())))
    writer.add_js("app.alert('synthetic')")
    buffer = io.BytesIO()
    writer.write(buffer)
    path, evidence = source(tmp_path, buffer.getvalue(), "application/pdf")
    with pytest.raises(pages.PageRenderError):
        pages.render_visual_pages(path, evidence)


@pytest.mark.parametrize("raw,mime,count", [
    (png((3000, 2100)), "image/png", 1),
    (pdf(1, (2000, 2000)), "application/pdf", 1),
    (pdf(12, (600, 800)), "application/pdf", 12),
], ids=["large-image", "large-pdf-page", "total-pixels"])
def test_pixel_budgets_reject_whole_request_never_return_a_partial_subset(tmp_path, raw, mime, count):
    path, evidence = source(tmp_path, raw, mime, count)
    with pytest.raises(pages.PageRenderError, match="限额"):
        pages.render_visual_pages(path, evidence)


def test_output_and_subprocess_boundaries_are_enforced(tmp_path, monkeypatch):
    path, evidence = source(tmp_path, png(), "image/png")
    called = []

    def run(args, **kwargs):
        called.append((args, kwargs))
        kwargs["stdout"].write(json.dumps({"pages": [{"page_no": 50}]}).encode())
        return type("Result", (), {"returncode": 0})()

    monkeypatch.setenv("SYNTHETIC_PRIVATE_SECRET", "must-not-cross")
    monkeypatch.setattr(pages.subprocess, "run", run)
    with pytest.raises(pages.PageRenderError):
        pages.render_visual_pages(path, evidence)
    args, kwargs = called[0]
    assert args[1:3] == ["-I", "-B"] and str(path) not in args
    assert kwargs["cwd"] == "/" and kwargs["timeout"] == 30
    assert set(kwargs["env"]) == {"PATH", "LANG"}
    assert "RLIMIT_CPU" in pages._CHILD and "deny_network" in pages._CHILD


def test_evidence_page_sequence_and_fifty_page_limit_fail_closed(tmp_path):
    path, evidence = source(tmp_path, pdf(), "application/pdf", 51)
    with pytest.raises(pages.PageRenderError):
        pages.render_visual_pages(path, evidence)
    evidence["pages"] = evidence["pages"][:1]
    evidence["page_count"] = 1
    evidence["pages"][0]["page_no"] = 42
    with pytest.raises(pages.PageRenderError, match="物理页"):
        pages.render_visual_pages(path, evidence)
