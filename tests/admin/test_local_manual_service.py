import hashlib
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_sensor_document_api import DOCUMENT_ID, DOCUMENTS_PATH, FakeDocumentRepository, headers, make_client

from huahai_iot_admin import local_manual_isolation
from huahai_iot_admin.sensor_document_repository import SensorDocumentRepository
from huahai_iot_admin.sensor_documents import SensorDocumentError


def test_parse_route_works_without_ai_and_uses_same_auth_csrf_and_idempotency():
    repo = FakeDocumentRepository()

    def parse(identifier, **kwargs):
        repo.calls.append(("parse", identifier, kwargs))
        return {"draft_id": "draft-1", "revision": 1, "processing_mode": "LOCAL_TEXT"}

    repo.parse_document = parse
    client, _ = make_client(provider=None, repository=repo)
    url = f"{DOCUMENTS_PATH}/{DOCUMENT_ID}/parse"
    payload = {"expected_document_revision": 1}
    assert client.post(url, json=payload).status_code == 401
    assert client.post(url, json=payload, headers=headers()).status_code == 403
    assert client.post(url, json=payload, headers=headers(write=True)).status_code == 428
    assert repo.calls == []
    response = client.post(url, json=payload, headers=headers(write=True, key="local-1"))
    assert response.status_code == 200
    assert response.json()["data"]["processing_mode"] == "LOCAL_TEXT"
    assert repo.calls[0][2]["idempotency_key"] == "local-1"


def test_pdf_cannot_be_enqueued_for_model_even_if_provider_configured():
    repo = FakeDocumentRepository()
    repo.get_document = lambda _: {"media_type": "application/pdf"}
    client, _ = make_client(provider=object(), repository=repo)
    response = client.post(
        f"{DOCUMENTS_PATH}/{DOCUMENT_ID}/extract",
        json={"expected_document_revision": 1},
        headers=headers(write=True, key="never-send-pdf"),
    )
    assert response.status_code == 422
    assert not any(call[0] == "enqueue" for call in repo.calls)


def test_parser_only_quarantine_can_enqueue_but_malware_cannot():
    repo = FakeDocumentRepository()
    repo.get_document = lambda _: {
        "media_type": "application/pdf",
        "state": "QUARANTINED",
        "quarantine_reason": "PARSER_UNSUPPORTED",
    }
    client, _ = make_client(provider=object(), repository=repo)
    response = client.post(
        f"{DOCUMENTS_PATH}/{DOCUMENT_ID}/extract",
        json={"expected_document_revision": 1},
        headers=headers(write=True, key="pdf-fallback"),
    )
    assert response.status_code == 202
    repo.get_document = lambda _: {
        "media_type": "application/pdf",
        "state": "QUARANTINED",
        "quarantine_reason": "MALWARE",
    }
    assert (
        client.post(
            f"{DOCUMENTS_PATH}/{DOCUMENT_ID}/extract",
            json={"expected_document_revision": 1},
            headers=headers(write=True, key="pdf-deny"),
        ).status_code
        == 422
    )


class LocalRepo(SensorDocumentRepository):
    def __init__(self):
        self.content = b"test local content"
        self.metadata = {
            "document_id": str(uuid4()),
            "organization_id": str(uuid4()),
            "template_id": "manual-v1",
            "revision": 1,
            "state": "QUARANTINED",
            "quarantine_reason": "PARSER_UNSUPPORTED",
            "media_type": "application/pdf",
            "sha256": hashlib.sha256(self.content).hexdigest(),
        }
        self.saved = []
        super().__init__(SimpleNamespace(_protected_rpc=self.rpc))

    def get_document(self, _identifier):
        return dict(self.metadata)

    def get_document_content(self, _identifier):
        return {"content": self.content, "media_type": self.metadata["media_type"]}

    def rpc(self, action, statement, params, **kwargs):
        assert action == "sensor.update" and "sensor_template_draft_create" in statement
        self.saved.append((params[0].obj, params[1], kwargs))
        return {"value": {"draft_id": str(DOCUMENT_ID), "revision": 1}, "replayed": False}


def parsed(text="Register 0 Temperature", unreadable=()):
    return {
        "pages": [{"number": 1, "text": text, "tables": []}],
        "unreadable_pages": list(unreadable),
        "truncated": False,
    }


def invoke(repo):
    return repo.parse_document(
        repo.metadata["document_id"], expected_document_revision=1, idempotency_key="same"
    )


def test_local_draft_has_local_provenance_and_stable_retry_payload(monkeypatch):
    repo = LocalRepo()
    monkeypatch.setattr(local_manual_isolation, "parse_isolated", lambda *_: parsed(unreadable=(2,)))
    result = invoke(repo)
    invoke(repo)
    assert result["parse_summary"]["unreadable_pages"] == [2]
    first, key, scope = repo.saved[0]
    assert repo.saved[1][0] == first and repo.saved[1][1] == key
    assert first["candidate"] is None
    assert first["evidence"][0]["excerpt"].startswith("[LOCAL_TEXT_UNVERIFIED]")
    assert scope["organization_id"] == repo.metadata["organization_id"]
    assert len(first["unresolved_issues"]) == 2


def test_scanned_document_never_creates_draft_or_calls_model(monkeypatch):
    repo = LocalRepo()
    monkeypatch.setattr(local_manual_isolation, "parse_isolated", lambda *_: parsed(text="", unreadable=(1,)))
    with pytest.raises(SensorDocumentError, match="LOCAL_DOCUMENT_NO_TEXT"):
        invoke(repo)
    assert repo.saved == []


def test_repeated_table_issues_are_deduplicated_before_draft_validation(monkeypatch):
    from huahai_iot_admin import local_template_mapper

    repo = LocalRepo()
    monkeypatch.setattr(local_manual_isolation, "parse_isolated", lambda *_: parsed())
    monkeypatch.setattr(local_template_mapper, "map_local_template", lambda *a, **k: {
        "candidate": None,
        "issues": ["字节序待确认", "倍率待确认", "字节序待确认"],
        "policy_notes": ["倍率待确认"],
    })
    invoke(repo)
    issues = repo.saved[0][0]["unresolved_issues"]
    assert issues[1:] == ["字节序待确认", "倍率待确认"]


def test_local_fields_are_saved_as_non_executable_review_candidate(monkeypatch):
    from huahai_iot_admin import local_manual_fields
    from huahai_iot_admin.sensor_catalog import (
        TemplateCatalogError,
        TemplateDraftInput,
        validate_draft_for_publish,
    )

    repo = LocalRepo()
    monkeypatch.setattr(local_manual_isolation, "parse_isolated", lambda *_: parsed())
    fields = [{"label": "寄存器", "value": "0x0000", "page": 1, "source": "寄存器 0x0000"}]
    monkeypatch.setattr(
        local_manual_fields,
        "extract_local_fields",
        lambda _: {"review_fields": fields, "issues": ["字节序待确认"]},
    )
    result = invoke(repo)
    payload = repo.saved[0][0]
    assert payload["candidate"] == {"review_fields": fields}
    assert result["parse_summary"]["recognized_field_count"] == 1
    with pytest.raises(TemplateCatalogError):
        validate_draft_for_publish(TemplateDraftInput.model_validate(payload))


@pytest.mark.parametrize(
    "change", [{"revision": 2}, {"media_type": "image/png"}, {"quarantine_reason": "MALWARE"}]
)
def test_revision_type_and_quarantine_are_checked_before_parsing(monkeypatch, change):
    repo = LocalRepo()
    repo.metadata.update(change)
    monkeypatch.setattr(local_manual_isolation, "parse_isolated", lambda *_: pytest.fail("must not parse"))
    with pytest.raises(SensorDocumentError):
        invoke(repo)
    assert repo.saved == []


def test_parser_subprocess_has_no_api_or_database_environment(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "synthetic-secret")
    monkeypatch.setenv("DATABASE_URL", "synthetic-db-secret")
    captured = []

    def run(_argv, **kwargs):
        captured.append(kwargs)
        return SimpleNamespace(returncode=0, stdout=b'{"result":{"pages":[]}}')

    monkeypatch.setattr(local_manual_isolation.subprocess, "run", run)
    local_manual_isolation.parse_isolated(b"document", "application/pdf")
    assert set(captured[0]["env"]) == {"PATH", "LANG"}
    assert captured[0]["timeout"] == 8
    assert b"synthetic-secret" not in captured[0]["input"]


def test_real_pdf_and_docx_subprocess_extraction():
    from test_local_manual_parser import _docx, _pdf

    pdf = local_manual_isolation.parse_isolated(_pdf(table=True), "application/pdf")
    assert "Sensor manual" in pdf["pages"][0]["text"]
    assert pdf["pages"][0]["tables"][0][0] == ["Register", "Value"]
    docx = local_manual_isolation.parse_isolated(
        _docx("<w:p><w:r><w:t>Local Word text</w:t></w:r></w:p>"),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    assert docx["pages"][0]["text"] == "Local Word text"


def test_actual_local_parse_creates_only_review_draft(monkeypatch):
    from test_local_manual_parser import _pdf

    repo = LocalRepo()
    repo.content = _pdf(table=True)
    repo.metadata["sha256"] = hashlib.sha256(repo.content).hexdigest()
    result = invoke(repo)
    assert result["processing_mode"] == "LOCAL_TEXT"
    assert result["parse_summary"]["table_count"] == 1
    assert repo.saved[0][0]["candidate"]["review_fields"]
    assert "blocks" not in repo.saved[0][0]["candidate"]
    assert "Register" in repo.saved[0][0]["evidence"][0]["excerpt"]


def test_uploaded_filename_prefills_review_name_without_claiming_model_verification(monkeypatch):
    repo = LocalRepo()
    repo.metadata["original_filename"] = "LD758C PH一体式数字电极说明书.pdf"
    monkeypatch.setattr(local_manual_isolation, "parse_isolated", lambda *_: parsed())
    invoke(repo)
    draft = repo.saved[0][0]
    assert draft["model_name"] == "LD758C PH一体式数字电极说明书"
    assert any("实物铭牌" in issue for issue in draft["unresolved_issues"])


def test_isolated_pdf_render_is_bounded_and_retains_page_number():
    import base64

    from test_local_manual_parser import _pdf

    result = local_manual_isolation.parse_isolated(_pdf(table=True), "application/pdf", render_pages=[1])
    assert result["images"][0]["number"] == 1
    assert base64.b64decode(result["images"][0]["data"]).startswith(b"\xff\xd8")
    with pytest.raises(SensorDocumentError, match="LOCAL_DOCUMENT_SCOPE_REVIEW_REQUIRED"):
        local_manual_isolation.parse_isolated(b"pdf", "application/pdf", render_pages=[1, 2, 3, 4, 5])


def test_image_only_pdf_is_identified_and_rendered_locally():
    import io

    from PIL import Image, ImageDraw
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas
    picture = Image.new('RGB', (400, 100), 'white')
    ImageDraw.Draw(picture).text((10, 30), 'Register 0 - Temperature', fill='black')
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer)
    pdf.drawImage(ImageReader(picture), 72, 600, width=400, height=100)
    pdf.save()
    result = local_manual_isolation.parse_isolated(buffer.getvalue(), 'application/pdf', render_pages=[1])
    assert result['unreadable_pages'] == [1]
    assert result['pages'][0]['text'].strip() == ''
    assert result['images'][0]['number'] == 1


def test_chinese_pdf_and_docx_text_survive_local_parser():
    import io

    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas
    from test_local_manual_parser import _docx

    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    output = io.BytesIO()
    document = canvas.Canvas(output)
    document.setFont("STSong-Light", 12)
    document.drawString(72, 700, "土壤温度 湿度 RS485")
    document.save()
    parsed_pdf = local_manual_isolation.parse_isolated(output.getvalue(), "application/pdf")
    assert "土壤温度" in parsed_pdf["pages"][0]["text"]
    parsed_docx = local_manual_isolation.parse_isolated(
        _docx("<w:p><w:r><w:t>土壤温度：倍率0.1</w:t></w:r></w:p>"),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    assert parsed_docx["pages"][0]["text"] == "土壤温度：倍率0.1"
