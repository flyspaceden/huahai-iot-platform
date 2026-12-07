"""土壤化验单测试帮手（三期 Task 3 建，Task 4、8、9 复用）。

soil_lab：用属主连接直接写一份检测报告（media_assets / lab_documents / lab_document_versions /
lab_document_samples 各一行），资料归属到 unit 和 also_units，样本只挂 unit。
deactivate：把资料改成停用。R：一条检测结果（与 Task 1 测试同一写法）。"""

import hashlib
from types import SimpleNamespace
from uuid import uuid4

from people_scene import owner
from psycopg.types.json import Jsonb
from test_soil_nutrients import R  # noqa: F401


def _scene(scene_or_ins):
    return getattr(scene_or_ins, "s", scene_or_ins)


def soil_lab(
    scene_or_ins, unit, *, sample_date=None, institution="示例检测中心", results=(), also_units=()
):
    """写一份在用的土壤检测报告，返回 SimpleNamespace(document_id, asset_id)（字符串）。"""
    s = _scene(scene_or_ins)
    org, actor = s.ids.org, s.ids.people["超管"]
    units = [str(unit), *map(str, also_units)]
    document, asset, sample = uuid4(), uuid4(), uuid4()
    sample_payload = {
        "sample_id": str(sample),
        "sample_version": 1,
        "unit_id": str(unit),
        "batch_id": None,
        "unit_ids": [str(unit)],
        "sample": {
            "institution": institution, "report_number": None, "sample_number": "S-" + sample.hex[:6],
            "sample_matrix": "土壤", "species_name": None, "sampled_at": None,
            "sample_date": sample_date, "report_date": None, "sampling_location": None,
        },
        "results": [{"raw_result": str(r.get("value", "")), **r} for r in results],
    }
    version_payload = {
        "schema_version": 2, "title": "土壤化验单", "status": "ACTIVE",
        "unit_ids": units, "samples": [sample_payload],
    }
    with owner() as c:
        c.execute(
            "INSERT INTO farm.media_assets(asset_id,organization_id,uploaded_by,client_asset_id,object_key,"
            "sha256,content_type,byte_size,upload_state,upload_purpose) "
            "VALUES(%s,%s,%s,%s,%s,%s,'image/png',4,'VERIFIED','LAB_REPORT')",
            (asset, org, actor, uuid4(), "test/soil/" + asset.hex,
             hashlib.sha256(asset.bytes).hexdigest()),
        )
        c.execute(
            "INSERT INTO farm.lab_documents(organization_id,document_id,unit_ids,title,current_version,"
            "status,created_by,model_version,category,scope_level) "
            "VALUES(%s,%s,%s::uuid[],'土壤化验单',1,'ACTIVE',%s,2,'LAB_REPORT','UNIT')",
            (org, document, units, actor),
        )
        c.execute(
            "INSERT INTO farm.lab_document_versions"
            "(organization_id,document_id,version,asset_id,payload,created_by) VALUES(%s,%s,1,%s,%s,%s)",
            (org, document, asset, Jsonb(version_payload), actor),
        )
        c.execute(
            "INSERT INTO farm.lab_document_samples(organization_id,document_id,sample_id,sample_version,"
            "unit_id,unit_ids,active,payload,last_change_version) VALUES(%s,%s,%s,1,%s,%s::uuid[],true,%s,1)",
            (org, document, sample, unit, [str(unit)], Jsonb(sample_payload)),
        )
    return SimpleNamespace(document_id=str(document), asset_id=str(asset))


def deactivate(scene_or_ins, doc):
    """把这份资料改成停用。"""
    s = _scene(scene_or_ins)
    with owner() as c:
        c.execute(
            "UPDATE farm.lab_documents SET status='INACTIVE',updated_at=now() "
            "WHERE organization_id=%s AND document_id=%s",
            (s.ids.org, doc.document_id),
        )
