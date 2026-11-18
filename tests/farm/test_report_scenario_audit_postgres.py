"""仅本轮隔离库、新UUID合成公司：正式报告与来源更新。"""

import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from test_photo_capture_dates import scene as isolated_scene  # noqa: F401

from huahai_iot_farm import quality_report_worker
from huahai_iot_farm.repository import FarmError


@pytest.fixture
def report_pg_scene(request):
    names = ("HUAI_FARM_REHEARSAL_OWNER_DSN_FILE", "HUAI_FARM_REHEARSAL_RUNTIME_DSN_FILE")
    if not any(os.environ.get(name) for name in names):
        pytest.skip("仅在显式指定的本轮独立审计库运行")
    assert all(os.environ.get(name) for name in names), "必须提供两个私密连接文件"
    current_audit = os.environ.get("HUAI_REPORT_SCENARIO_CURRENT_AUDIT") == "1"
    port, database_name = (
        ("55492", "huahai_farm_audit_full_20261108") if current_audit
        else ("53425", "huahai_farm_audit_20261031_f8f0bead")
    )
    assert os.environ.get("HUAI_FARM_REHEARSAL_PORT") == port
    assert not os.environ.get("PGSERVICE") and not os.environ.get("PGOPTIONS")
    assert os.environ.get("PGHOSTADDR") in {None, "", "127.0.0.1"}
    settings = [conninfo_to_dict(Path(os.environ[name]).read_text().strip()) for name in names]
    for setting in settings:
        assert setting.get("host") == "127.0.0.1" and setting.get("port") == port
        assert setting.get("hostaddr") in {None, "", "127.0.0.1"}
        assert setting.get("dbname") == database_name
        assert not setting.get("service") and not setting.get("options")
    assert settings[1].get("user") == "huahai_farm_runtime"
    assert settings[0].get("user") != settings[1].get("user")
    for name in names:
        with psycopg.connect(Path(os.environ[name]).read_text().strip(), hostaddr="127.0.0.1") as c:
            database = c.execute("SELECT current_database()").fetchone()[0]
            assert database == database_name
            assert c.info.hostaddr == "127.0.0.1" and c.info.port == int(port)
    return request.getfixturevalue("isolated_scene")


def test_auto_batch_report_then_late_photo_creates_new_version(report_pg_scene):
    ids, owner_file, _, clients, base, post, photo = report_pg_scene
    service = clients[0].app.state.farm_service
    assert not getattr(service, "quality_report_provider", None)
    with psycopg.connect(owner_file.read_text().strip(), hostaddr="127.0.0.1") as c:
        cycle = c.execute(
            "SELECT cycle_id FROM farm.unit_cycles WHERE organization_id=%s AND unit_id=%s AND state='OPEN'",
            (ids["org"], ids["ua"]),
        ).fetchone()[0]
    post(
        "/production/events",
        {
            "event_type": "CLOSE_CYCLE",
            "unit_id": ids["ua"],
            "cycle_id": str(cycle),
            "occurred_at": datetime.now(UTC).isoformat(),
        },
    )
    with psycopg.connect(owner_file.read_text().strip(), hostaddr="127.0.0.1") as c:
        report_id, pending = c.execute(
            "SELECT report_id,pending_update FROM farm.quality_reports "
            "WHERE organization_id=%s AND report_type='BATCH'",
            (ids["org"],),
        ).fetchone()
        assert pending
        job = c.execute(
            "SELECT job_id FROM farm.quality_report_jobs WHERE organization_id=%s "
            "AND report_id=%s AND status='PENDING'",
            (ids["org"], report_id),
        ).fetchone()[0]
    first = quality_report_worker.run_once(
        service, UUID(ids["user"]), UUID(ids["org"]), job_id=job, raise_errors=True
    )
    assert first["status"] == "SUCCEEDED" and first["version"] == 1
    with psycopg.connect(owner_file.read_text().strip(), hostaddr="127.0.0.1") as c:
        old = c.execute(
            "SELECT pdf_sha256,asset_id FROM farm.quality_report_versions "
            "WHERE organization_id=%s AND report_id=%s AND version=1",
            (ids["org"], report_id),
        ).fetchone()
    photo("2026-01-02T08:00:00Z", "a")
    response = clients[0].get(base + "/quality-reports/" + str(report_id))
    assert response.status_code == 200, response.text
    with psycopg.connect(owner_file.read_text().strip(), hostaddr="127.0.0.1") as c:
        assert c.execute(
            "SELECT pending_update FROM farm.quality_reports WHERE organization_id=%s AND report_id=%s",
            (ids["org"], report_id),
        ).fetchone()[0]
        job = c.execute(
            "SELECT job_id FROM farm.quality_report_jobs WHERE organization_id=%s "
            "AND report_id=%s AND status='PENDING'",
            (ids["org"], report_id),
        ).fetchone()[0]
    actor, company = UUID(ids["user"]), UUID(ids["org"])
    claimed = service.repository.run(actor, company, lambda tx: quality_report_worker.claim(tx, job))
    service.repository.run(actor, company, lambda tx: quality_report_worker._freeze(tx, claimed))
    stale = service.repository.run(
        actor,
        company,
        lambda tx: quality_report_worker._prepare(tx, claimed, service.private_storage_root),
        read_only=True,
    )
    photo("2026-01-03T08:00:00Z", "a")
    with pytest.raises(FarmError) as failure:
        service.repository.run(actor, company, lambda tx: quality_report_worker._finish(tx, stale, {}))
    assert failure.value.code == "REPORT_INPUT_SUPERSEDED"
    with psycopg.connect(owner_file.read_text().strip(), hostaddr="127.0.0.1") as c:
        assert c.execute(
            "SELECT latest_version,pending_update FROM farm.quality_reports "
            "WHERE organization_id=%s AND report_id=%s",
            (ids["org"], report_id),
        ).fetchone() == (1, True)
        job = c.execute(
            "SELECT job_id FROM farm.quality_report_jobs WHERE organization_id=%s "
            "AND report_id=%s AND status='PENDING'",
            (ids["org"], report_id),
        ).fetchone()[0]
    second = quality_report_worker.run_once(
        service, UUID(ids["user"]), UUID(ids["org"]), job_id=job, raise_errors=True
    )
    assert second["status"] == "SUCCEEDED" and second["version"] == 2
    with psycopg.connect(owner_file.read_text().strip(), hostaddr="127.0.0.1") as c:
        assert (
            c.execute(
                "SELECT pdf_sha256,asset_id FROM farm.quality_report_versions "
                "WHERE organization_id=%s AND report_id=%s AND version=1",
                (ids["org"], report_id),
            ).fetchone()
            == old
        )
        assert c.execute(
            "SELECT latest_version,pending_update FROM farm.quality_reports "
            "WHERE organization_id=%s AND report_id=%s",
            (ids["org"], report_id),
        ).fetchone() == (2, False)


def test_cross_base_original_shared_but_sample_edit_is_scoped(report_pg_scene):
    import hashlib
    import io
    from copy import deepcopy
    from uuid import uuid4

    from PIL import Image

    from huahai_iot_farm.quality_report_models import LabSample

    ids, owner_file, _, clients, base, post, _ = report_pg_scene
    with psycopg.connect(owner_file.read_text().strip(), hostaddr="127.0.0.1") as c:
        for user in (ids["user"], ids["peer"]):
            c.execute(
                "INSERT INTO farm.member_permission_overrides "
                "(organization_id,membership_id,permission_code,allowed,updated_by) "
                "SELECT organization_id,membership_id,'lab.edit',true,%s "
                "FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s",
                (ids["user"], ids["org"], user),
            )
        c.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
            "SELECT organization_id,membership_id,%s,%s FROM farm.company_memberships "
            "WHERE organization_id=%s AND user_id=%s",
            (ids["ua"], ids["user"], ids["org"], ids["peer"]),
        )
    data = io.BytesIO()
    Image.new("RGB", (8, 8), "green").save(data, format="PNG")
    raw = data.getvalue()
    sha = hashlib.sha256(raw).hexdigest()
    ticket = post(
        "/media/upload-tickets",
        {
            "client_asset_id": str(uuid4()),
            "content_type": "image/png",
            "byte_size": len(raw),
            "sha256": sha,
            "purpose": "LAB_REPORT",
        },
    )
    uploaded = clients[0].put(ticket["upload_url"], content=raw, headers={"Content-Type": "image/png"})
    assert uploaded.status_code == 200, uploaded.text
    post("/media/" + ticket["asset_id"] + "/complete", {"sha256": sha}, 200)
    samples = []
    for unit, name in ((ids["ua"], "样本甲"), (ids["ub"], "样本乙")):
        value = LabSample(sample_number=name).model_dump(mode="json")
        samples.append(
            {
                "sample_id": str(uuid4()),
                "unit_id": unit,
                "batch_id": None,
                "sample": value,
                "results": [],
                "dirty_paths": ["sample.sample_number"],
            }
        )
    body = {
        "schema_version": 2,
        "expected_version": 0,
        "asset_id": ticket["asset_id"],
        "title": "合成跨基地检测原件",
        "filename": "synthetic.png",
        "status": "ACTIVE",
        "samples": samples,
        "reason": "本地合成审计",
    }
    created = post("/lab-documents", body)
    document = created["document_id"]
    response = clients[1].get(base + "/lab-documents/" + document)
    assert response.status_code == 200, response.text
    detail = response.json()["data"]
    assert {row["sample"]["sample_number"] for row in detail["version"]["samples"]} == {"样本甲", "样本乙"}
    permissions = {row["sample"]["sample_number"]: row["can_edit"] for row in detail["version"]["samples"]}
    assert permissions == {"样本甲": True, "样本乙": False}
    grant = clients[1].post(base + "/media/" + ticket["asset_id"] + "/access-url", json={"purpose": "VIEW"})
    assert grant.status_code == 200, grant.text
    access = grant.json()["data"]
    downloaded = clients[1].get(access["url"], headers=access["headers"])
    assert downloaded.status_code == 200 and hashlib.sha256(downloaded.content).hexdigest() == sha
    edit = deepcopy(body)
    edit.update(client_command_id=str(uuid4()), expected_version=1, reason="更正本塘样本")
    for sample in edit["samples"]:
        sample["dirty_paths"] = []
    edit["samples"][0]["sample"]["sample_number"] = "样本甲更正"
    edit["samples"][0]["dirty_paths"] = ["sample.sample_number"]
    changed = clients[1].post(base + "/lab-documents/" + document + "/versions", json=edit)
    assert changed.status_code == 200, changed.text
    forbidden = deepcopy(edit)
    forbidden.update(client_command_id=str(uuid4()), expected_version=2, title="未授权整体更名")
    for sample in forbidden["samples"]:
        sample["dirty_paths"] = []
    denied = clients[1].post(base + "/lab-documents/" + document + "/versions", json=forbidden)
    assert denied.status_code in {403, 404}, denied.text
    latest = clients[0].get(base + "/lab-documents/" + document)
    assert latest.status_code == 200
    result = latest.json()["data"]["version"]
    assert result["version"] == 2 and result["title"] == "合成跨基地检测原件"
    assert {row["sample"]["sample_number"] for row in result["samples"]} == {"样本甲更正", "样本乙"}
