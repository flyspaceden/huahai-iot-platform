"""氮磷钾化验值第 3 期贯通测试（Task 9）：从上传土壤化验单到公司成员、保险人员看到化验值和原件。

走真实 HTTP（公司接口、保险接口）+ 本机专用测试库（farm-at-080 + 081、082、083 已提交）：
公司接口建地块 → 公司接口上传一份土壤化验单、样本关联到地块（碱解氮、有效磷、速效钾 + 一项 g/kg 的有机质）
→ 公司成员读到三项数值、分级、采样日期、机构，能换到原件凭据并下载 → 保险人员没开“报告和检测资料”时 404，
开了以后读到同样的数值、能下载原件 → 另一块没有化验的地块“不可用” →
同基地塘口的检测资料列表和原件下载和之前一样。
化验单文件用 test_insurer_media_postgres 的上传写法（公司接口拿上传凭据、传文件、确认）。
机构名用“示例检测中心”；公司名、人名、手机号都是每次随机的假值。"""

from datetime import datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from insurer_scene import grant, ins, revoke, scene  # noqa: F401
from people_scene import PREFIX, command, data, owner
from test_insurer_media_postgres import _access, _download, _lab, _upload

DATE_MESSAGE = "地块的土壤化验要填采样日期或报告日期"
RESULTS = [
    {"name": "碱解氮", "raw_result": "85", "qualifier": "VALUE", "value": "85", "unit": "mg/kg"},
    {"name": "有效磷", "raw_result": "22.5", "qualifier": "VALUE", "value": "22.5", "unit": "mg/kg"},
    {"name": "速效钾", "raw_result": "160", "qualifier": "VALUE", "value": "160", "unit": "mg/kg"},
    {"name": "有机质", "raw_result": "21.3", "qualifier": "VALUE", "value": "21.3", "unit": "g/kg"},
]
# 全国第二次土壤普查养分分级：碱解氮 85 → 4 级，有效磷 22.5 → 2 级，速效钾 160 → 2 级
EXPECTED = [("N", "85", 4), ("P", "22.5", 2), ("K", "160", 2)]


def sampled_on():
    return (datetime.now(ZoneInfo("Asia/Shanghai")).date() - timedelta(days=6)).isoformat()


def new_field(ins, name):  # noqa: F811
    """公司接口在东平基地（和东平两口塘同一个塘组）建一块地块，返回 unit_id。"""
    with owner() as c:
        group = c.execute(
            "SELECT group_id FROM farm.management_groups WHERE station_id=%s ORDER BY created_at LIMIT 1",
            (ins.station,),
        ).fetchone()["group_id"]
    body = command(group_id=str(group), unit_type="FIELD", name=name)
    return data(ins.farm.post(f"{PREFIX}/organizations/{ins.org}/units", json=body), 201)["unit_id"]


def soil_lab_body(asset, field, **dates):
    from huahai_iot_farm.quality_report_models import LabSample

    sample = LabSample(institution="示例检测中心", sample_number="S-" + uuid4().hex[:6], **dates)
    return command(
        schema_version=2,
        expected_version=0,
        asset_id=asset,
        title="土壤化验单",
        filename="soil.png",
        status="ACTIVE",
        reason="上传土壤化验单",
        samples=[
            {
                "sample_id": str(uuid4()),
                "unit_id": field,
                "batch_id": None,
                "sample": sample.model_dump(mode="json"),
                "results": RESULTS,
                "dirty_paths": [
                    "sample.institution",
                    "sample.sample_number",
                    "results",
                    *("sample." + key for key in dates),
                ],
            }
        ],
    )


def company_download(ins, asset):  # noqa: F811
    lease = data(
        ins.farm.post(f"{PREFIX}/organizations/{ins.org}/media/{asset}/access-url", json={"purpose": "VIEW"})
    )
    response = ins.farm.get(lease["url"], headers=lease["headers"])
    assert response.status_code == 200, response.text
    return response.content


def pond_documents(ins):  # noqa: F811
    """东平 1 号塘：公司侧检测资料列表、保险侧资料列表、两边的原件下载。"""
    listed = data(
        ins.farm.get(f"{PREFIX}/organizations/{ins.org}/lab-documents", params={"unit_id": ins.pond_a})
    )
    insurer = data(ins.client.get(f"{PREFIX}/insurer/units/{ins.pond_a}/documents"))
    assets = sorted(d["asset_id"] for d in insurer["lab_documents"])
    insurer_files = [_download(ins.client, data(_access(ins.client, ins.pond_a, a))).content for a in assets]
    return {
        "company": sorted((d["document_id"], d["title"], d.get("asset_id")) for d in listed["items"]),
        "insurer": insurer,
        "company_files": [company_download(ins, a) for a in assets],
        "insurer_files": insurer_files,
    }


def test_soil_lab_from_upload_to_company_and_insurer(ins):  # noqa: F811
    # 同基地塘口：先有一份检测资料，开好“报告和检测资料”，记下现在的样子
    _lab(ins, "塘口水质化验", [ins.pond_a], "green")
    pond_grant = grant(ins, [ins.pond_a], ["PROFILE", "DOCUMENTS"])
    before = pond_documents(ins)
    assert len(before["insurer"]["lab_documents"]) == 1

    # 1) 建地块；上传土壤化验单并关联到地块。没填日期的正式保存被拒（三期新规）
    field = new_field(ins, "荔枝一区")
    asset, raw = _upload(ins, "LAB_REPORT", "brown")
    url = f"{PREFIX}/organizations/{ins.org}/lab-documents"
    refused = ins.farm.post(url, json=soil_lab_body(asset, field))
    assert refused.status_code == 422 and DATE_MESSAGE in refused.text
    saved = data(ins.farm.post(url, json=soil_lab_body(asset, field, sample_date=sampled_on())), 201)

    # 2) 公司成员：三项数值、分级、采样日期、机构；能换原件凭据并下载到同一份文件
    company = data(ins.farm.get(f"{PREFIX}/organizations/{ins.org}/units/{field}/soil-nutrients"))
    assert company["available"] is True
    assert [(i["code"], i["value_text"], i["grade"]) for i in company["items"]] == EXPECTED
    assert (company["sampled_on"], company["institution"], company["stale"]) == (
        sampled_on(),
        "示例检测中心",
        False,
    )
    assert company["basis"] == "全国第二次土壤普查养分分级"
    assert (company["document_id"], company["asset_id"]) == (saved["document_id"], asset)
    assert company_download(ins, asset) == raw

    # 3) 保险人员：没开“报告和检测资料”时 404；开了以后数值相同、能下载原件
    nutrients = f"{PREFIX}/insurer/units/{field}/soil-nutrients"
    readings_only = grant(ins, [field], ["PROFILE", "READINGS"])
    assert ins.client.get(nutrients).status_code == 404
    assert _access(ins.client, field, asset).status_code == 404
    field_grant = grant(ins, [field], ["PROFILE", "DOCUMENTS"])
    insurer = data(ins.client.get(nutrients))
    assert insurer == company
    documents = data(ins.client.get(f"{PREFIX}/insurer/units/{field}/documents"))
    assert [d["asset_id"] for d in documents["lab_documents"]] == [asset]
    assert _download(ins.client, data(_access(ins.client, field, asset))).content == raw

    # 4) 另一块没有化验的地块：不可用
    other = new_field(ins, "荔枝二区")
    empty = {"available": False, "items": []}
    assert data(ins.farm.get(f"{PREFIX}/organizations/{ins.org}/units/{other}/soil-nutrients")) == empty
    other_grant = grant(ins, [other], ["PROFILE", "DOCUMENTS"])
    assert data(ins.client.get(f"{PREFIX}/insurer/units/{other}/soil-nutrients")) == empty

    # 5) 收回授权后拿不到；同基地塘口的检测资料列表和原件下载和之前一样
    for grant_id in (readings_only, field_grant, other_grant):
        revoke(ins, grant_id)
    assert ins.client.get(nutrients).status_code == 404
    assert _access(ins.client, field, asset).status_code == 404
    assert pond_documents(ins) == before
    revoke(ins, pond_grant)
