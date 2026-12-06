"""三期 Task 2：检测资料的样本可以关联地块；地块不能生成养殖报告。
前提：本地专用测试库（farm-at-080）。场景用 people_scene 的 scene，地块用 field_scene.make_field。"""

import hashlib
import io
from types import SimpleNamespace
from uuid import uuid4

import pytest
from field_scene import make_field
from people_scene import PREFIX, command, data, new_phone, scene  # noqa: F401


@pytest.fixture
def ctx(scene):  # noqa: F811
    """数据约定 D 的简写：owner 是公司超管的小程序会话，org 是公司编号，pond 是东平 1 号塘。"""
    scene.person("超管", "COMPANY_ADMIN", phone=new_phone(), scope_mode="ALL_COMPANY", owner_of=True)
    return SimpleNamespace(
        s=scene, ids=scene.ids, owner=scene.client("超管"), org=str(scene.ids.org),
        pond=scene.ids.units["east"][0],
    )


def _asset(ctx):
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), "brown").save(buffer, format="PNG")
    raw = buffer.getvalue()
    sha = hashlib.sha256(raw).hexdigest()
    base = f"{PREFIX}/organizations/{ctx.org}"
    ticket = data(ctx.owner.post(base + "/media/upload-tickets", json={
        "client_asset_id": str(uuid4()), "purpose": "LAB_REPORT", "content_type": "image/png",
        "byte_size": len(raw), "sha256": sha,
    }), 201)
    put = ctx.owner.put(ticket["upload_url"], content=raw, headers={"Content-Type": "image/png"})
    assert put.status_code == 200
    data(ctx.owner.post(f"{base}/media/{ticket['asset_id']}/complete", json=command(sha256=sha)))
    return ticket["asset_id"]


def soil_lab_body(ctx, *, unit):
    from huahai_iot_farm.quality_report_models import LabSample

    sample = LabSample(institution="示例检测中心", sample_number="S-1", sample_date="2026-12-01")
    return command(
        schema_version=2, expected_version=0, asset_id=_asset(ctx), title="土壤化验单", filename="soil.png",
        status="ACTIVE", reason="上传土壤化验单",
        samples=[{"sample_id": str(uuid4()), "unit_id": unit, "batch_id": None,
                  "sample": sample.model_dump(mode="json"), "results": [],
                  "dirty_paths": ["sample.institution", "sample.sample_number", "sample.sample_date"]}],
    )


def report_body(ctx, *, unit):
    return command(report_type="POND_PERIOD", unit_id=unit, date_from="2026-11-01", date_to="2026-11-02")


def test_a_lab_report_can_be_attached_to_a_field(ctx):
    field = make_field(ctx)
    options = data(ctx.owner.get(f"{PREFIX}/organizations/{ctx.org}/quality-report-options"))["unit_options"]
    row = next(o for o in options if o["unit_id"] == str(field))
    assert (row["unit_type"], row["can_generate"], row["can_edit_lab"]) == ("FIELD", False, True)
    assert all(o["unit_type"] == "POND" for o in options if o["unit_id"] != str(field))
    assert any(o["unit_id"] == ctx.pond and o["can_generate"] for o in options)
    base = f"{PREFIX}/organizations/{ctx.org}"
    saved = ctx.owner.post(base + "/lab-documents", json=soil_lab_body(ctx, unit=field))
    assert saved.status_code == 201, saved.text
    listed = data(ctx.owner.get(base + "/lab-documents", params={"unit_id": str(field)}))
    assert [d["document_id"] for d in listed["items"]] == [saved.json()["data"]["document_id"]]


def test_farming_report_is_refused_for_a_field(ctx):
    field = make_field(ctx)
    base = f"{PREFIX}/organizations/{ctx.org}"
    made = ctx.owner.post(base + "/quality-reports", json=report_body(ctx, unit=field))
    assert made.status_code == 422, made.text
    assert "养殖报告只适用于塘口" in made.text
