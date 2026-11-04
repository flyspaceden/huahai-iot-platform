"""仅显式独占本地审计库：合成原件的上传、访问、出件及历史。"""

import hashlib
import io
import os
from copy import deepcopy
from uuid import UUID, uuid4

import psycopg
import pytest
import test_photo_capture_dates as photo_fixture
from PIL import Image
from pypdf import PdfReader
from test_lab_document_evidence import pdf_bytes
from test_report_scenario_audit_postgres import isolated_scene, report_pg_scene  # noqa: F401
from test_report_scenario_audit_standard_source import SAMPLE, result, standard

from huahai_iot_farm import quality_report_worker
from huahai_iot_farm.api import PREFIX


@pytest.fixture
def standard_scene(request, monkeypatch):
    if os.environ.get("HUAI_STANDARD_ORIGINALS_PG") != "1":
        pytest.skip("仅在获准的独占本地审计库窗口执行")
    assert not os.environ.get("PGSERVICEFILE")
    create_app = photo_fixture.create_farm_app
    monkeypatch.setattr(
        photo_fixture,
        "create_farm_app",
        lambda *args, **kwargs: create_app(
            *args, **{**kwargs, "load_alert_provider_from_environment": False}
        ),
    )
    return request.getfixturevalue("report_pg_scene")


def test_standard_pdf_upload_scope_frozen_versions_and_report_publication(standard_scene):
    ids, owner_file, _, clients, base, post, _ = standard_scene
    actor, reader = clients
    service = actor.app.state.farm_service
    assert service.quality_report_provider is None and service.alert_notification_provider is None
    assert service.lab_document_provider is None
    company = ids["org"]
    with psycopg.connect(owner_file.read_text().strip(), hostaddr="127.0.0.1") as connection:
        connection.execute(
            """INSERT INTO farm.member_permission_overrides
(organization_id,membership_id,permission_code,allowed,updated_by)
SELECT m.organization_id,m.membership_id,p,true,%s FROM farm.company_memberships m
CROSS JOIN unnest(ARRAY['report_standards.configure','reports.generate','lab.edit']) p
WHERE m.organization_id=%s AND m.user_id=%s""",
            (ids["user"], company, ids["user"]),
        )

    def upload(raw, purpose="REPORT_STANDARD_SOURCE", content_type="application/pdf"):
        sha = hashlib.sha256(raw).hexdigest()
        fields = {
            "client_asset_id": str(uuid4()),
            "content_type": content_type,
            "purpose": purpose,
            "byte_size": len(raw),
            "sha256": sha,
        }
        if purpose == "REPORT_STANDARD_SOURCE":
            assert reader.post(base + "/media/upload-tickets", json=fields).status_code == 403
        ticket = post("/media/upload-tickets", fields)
        response = actor.put(ticket["upload_url"], content=raw, headers={"Content-Type": content_type})
        assert response.status_code == 200, response.text
        completed = post("/media/" + ticket["asset_id"] + "/complete", {"sha256": sha}, 200)
        assert completed["asset_id"] == ticket["asset_id"] and completed["sha256"] == sha
        return ticket["asset_id"], sha

    def grant(client, asset_id):
        return client.post(base + "/media/" + asset_id + "/access-url", json={"purpose": "VIEW"})

    raw = pdf_bytes(scanned=True)
    asset_id, sha = upload(raw)
    assert grant(actor, asset_id).status_code == 404  # 仅验证摘要的未绑定文件不可打开。
    body = standard(asset_id=asset_id)
    del body["standard_id"], body["version"]
    body["effective_from"] = "2020-01-01"
    standards = base + "/report-standards"
    invalid = deepcopy(body)
    invalid["clauses"][0]["page"] = 3
    response = actor.post(standards, json=invalid)
    assert response.status_code == 422 and "实际页数" in response.text
    invalid = {**body, "asset_id": str(uuid4())}
    assert actor.post(standards, json=invalid).status_code == 404
    malformed_id, _ = upload(b"%PDF-1.7\ninvalid source")
    assert actor.post(standards, json={**body, "asset_id": malformed_id}).status_code == 409
    photo = io.BytesIO()
    Image.new("RGB", (2, 2), "green").save(photo, format="PNG")
    lab_id, _ = upload(photo.getvalue(), purpose="LAB_REPORT", content_type="image/png")
    assert actor.post(standards, json={**body, "asset_id": lab_id}).status_code == 404
    assert reader.post(standards, json=body).status_code == 403
    created = actor.post(standards, json=body)
    assert created.status_code == 201, created.text
    saved = created.json()["data"]
    replay = actor.post(standards, json=body)
    assert replay.status_code == 201 and replay.json()["data"]["replayed"]
    identity = saved["standard_id"]
    path = standards + "/" + identity
    detail = actor.get(path).json()["data"]
    source = detail["standard"]["source_attachment"]
    assert source["asset_id"] == asset_id and source["sha256"] == sha and source["page_count"] == 2
    assert detail["standard"]["official_verified_automatically"] is False
    assert detail["versions"][0]["source_attachment"] == source
    assert grant(reader, asset_id).status_code == 403
    with psycopg.connect(owner_file.read_text().strip(), hostaddr="127.0.0.1") as connection:
        connection.execute(
            """INSERT INTO farm.member_permission_overrides
(organization_id,membership_id,permission_code,allowed,updated_by)
SELECT organization_id,membership_id,'report_standards.read',true,%s FROM farm.company_memberships
WHERE organization_id=%s AND user_id=%s""",
            (ids["user"], company, ids["peer"]),
        )
        assert connection.execute(
            "SELECT source_asset_id FROM farm.report_standard_versions "
            "WHERE organization_id=%s AND standard_id=%s",
            (company, identity),
        ).fetchone() == (UUID(asset_id),)
    access = grant(reader, asset_id)
    assert access.status_code == 200, access.text
    token = access.json()["data"]
    opened = reader.get(token["url"], headers=token["headers"])
    assert opened.status_code == 200 and opened.content == raw
    assert reader.get(token["url"]).status_code == 403

    post(
        "/lab-documents",
        {
            "unit_id": ids["ua"],
            "asset_id": lab_id,
            "title": "本地合成检测样本",
            "sample": {**SAMPLE, "sample_date": "2026-01-02"},
            "results": [result("1")],
        },
    )
    requested = post(
        "/quality-reports",
        {
            "report_type": "POND_PERIOD",
            "unit_id": ids["ua"],
            "date_from": "2026-01-01",
            "date_to": "2026-01-04",
            "expected_timezone_version": 1,
        },
        202,
    )
    generated = quality_report_worker.run_once(
        service, UUID(ids["user"]), UUID(company), job_id=UUID(requested["job_id"]), raise_errors=True
    )
    assert generated["status"] == "SUCCEEDED" and generated["version"] == 1
    report = actor.get(base + "/quality-reports/" + requested["report_id"])
    assert report.status_code == 200, report.text
    frozen = report.json()["data"]["version"]
    comparison = frozen["summary"]["lab"]["results"][0]["comparisons"][0]
    assert comparison["outcome"] == "PASS" and comparison["source_evidence_state"] == "MANUALLY_VERIFIED"
    assert comparison["source_attachment"] == source
    assert comparison["clause_page"] == 2 and comparison["standard_version"] == 1
    report_path = service.private_storage_root / frozen["asset_id"]
    text = "".join(page.extract_text() or "" for page in PdfReader(report_path).pages).replace("\n", "")
    assert sha in text

    replacement, next_sha = upload(pdf_bytes())
    carried = actor.put(path, json={
        **body, "asset_id": replacement, "expected_version": 1, "client_command_id": str(uuid4()),
    })
    assert carried.status_code == 422 and "STANDARD_SOURCE_REVERIFY" in carried.text
    updated = actor.put(
        path,
        json={
            **body,
            "asset_id": replacement,
            "expected_version": 1,
            "status": "DRAFT",
            "clauses": [{**clause, "verified": False} for clause in body["clauses"]],
            "client_command_id": str(uuid4()),
        },
    )
    assert updated.status_code == 200, updated.text
    versions = actor.get(path).json()["data"]["versions"]
    assert versions[0]["source_attachment"]["sha256"] == next_sha
    assert versions[1]["source_attachment"] == source
    history = actor.get(base + "/quality-reports/" + requested["report_id"] + "/versions/1")
    assert history.status_code == 200
    assert history.json()["data"]["version"]["summary"] == frozen["summary"]
    source_path = service.private_storage_root / asset_id
    try:
        source_path.write_bytes(raw[:-1] + b"X")
        second = post("/quality-reports", {
            "report_type": "POND_PERIOD", "unit_id": ids["ua"], "date_from": "2026-01-01",
            "date_to": "2026-01-03", "expected_timezone_version": 1,
        }, 202)
        failed_proof = quality_report_worker.run_once(
            service, UUID(ids["user"]), UUID(company), job_id=UUID(second["job_id"]), raise_errors=True
        )
        assert failed_proof["status"] == "SUCCEEDED"
        next_report = actor.get(base + "/quality-reports/" + second["report_id"]).json()["data"]["version"]
        comparison = next_report["summary"]["lab"]["results"][0]["comparisons"][0]
        assert comparison["outcome"] == "INSUFFICIENT" and comparison["source_evidence_state"] == "INCOMPLETE"
        assert comparison["source_attachment"] == source
        assert actor.get(base + "/quality-reports/" + requested["report_id"] + "/versions/1").json()[
            "data"]["version"]["summary"] == frozen["summary"]
    finally:
        source_path.write_bytes(raw)

    with psycopg.connect(owner_file.read_text().strip(), hostaddr="127.0.0.1") as connection:
        with pytest.raises(psycopg.Error, match="immutable history"), connection.transaction():
            connection.execute(
                """UPDATE farm.report_standard_versions SET source_asset_id=%s
WHERE organization_id=%s AND standard_id=%s AND version=1""",
                (replacement, company, identity),
            )
        foreign = str(uuid4())
        connection.execute(
            "INSERT INTO iot.organizations(organization_id,name) VALUES(%s,%s)",
            (foreign, "原件隔离合成公司"),
        )
        connection.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (foreign,))
        membership = connection.execute(
            """INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode)
VALUES(%s,%s,'COMPANY_ADMIN','ALL_COMPANY') RETURNING membership_id""",
            (foreign, ids["user"]),
        ).fetchone()[0]
        connection.execute(
            """INSERT INTO farm.member_permission_overrides
(organization_id,membership_id,permission_code,allowed,updated_by)
VALUES(%s,%s,'report_standards.configure',true,%s)""",
            (foreign, membership, ids["user"]),
        )
    selected = actor.post(PREFIX + "/auth/company-context", json={"organization_id": foreign})
    assert selected.status_code == 200, selected.text
    actor.headers["Authorization"] = "Bearer " + selected.json()["data"]["access_token"]
    foreign_base = PREFIX + "/organizations/" + foreign
    assert (
        actor.post(
            foreign_base + "/report-standards",
            json={
                **body,
                "client_command_id": str(uuid4()),
            },
        ).status_code
        == 404
    )
    assert (
        actor.post(foreign_base + "/media/" + asset_id + "/access-url", json={"purpose": "VIEW"}).status_code
        == 404
    )
    assert reader.get(token["url"], headers=token["headers"]).content == raw

    source_path = service.private_storage_root / asset_id
    try:
        source_path.write_bytes(raw[:-1] + b"X")
        corrupt = reader.get(token["url"], headers=token["headers"])
        assert corrupt.status_code == 409 and "指纹不一致" in corrupt.text
    finally:
        source_path.write_bytes(raw)
