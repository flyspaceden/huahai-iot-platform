"""保险查看地块的土壤化验值和化验单（土壤氮磷钾第 3 期 Task 4）。

真实 HTTP + 本机专用测试库（已执行 081、082）。化验单用 soil_lab_scene.soil_lab 直接写库。"""

from field_scene import make_field
from insurer_scene import grant, ins, revoke, scene  # noqa: F401
from people_scene import PREFIX, data
from soil_lab_scene import R, soil_lab

EMPTY = {"available": False, "items": []}


def nutrients(ins, unit):  # noqa: F811
    return ins.client.get(f"{PREFIX}/insurer/units/{unit}/soil-nutrients")


def access(ins, unit, asset):  # noqa: F811
    return ins.client.post(f"{PREFIX}/insurer/units/{unit}/media/{asset}/access").status_code


def test_insurer_sees_field_nutrients_and_the_original(ins):  # noqa: F811
    field = make_field(ins)
    doc = soil_lab(
        ins, field, sample_date="2026-12-01", institution="示例检测中心",
        results=[R("碱解氮", "85"), R("速效钾", "160")],
    )
    grant(ins, [str(field)], ["PROFILE", "DOCUMENTS"])
    got = data(nutrients(ins, field))
    assert [(i["code"], i["grade"]) for i in got["items"]] == [("N", 4), ("P", None), ("K", 2)]
    assert got["asset_id"] == doc.asset_id and got["institution"] == "示例检测中心"
    docs = data(ins.client.get(f"{PREFIX}/insurer/units/{field}/documents"))
    assert docs["available"] is True and docs["reports"] == []
    assert docs["lab_documents"][0]["asset_id"] == doc.asset_id
    assert access(ins, field, doc.asset_id) == 200


def test_category_grant_and_shared_documents(ins):  # noqa: F811
    field, other = make_field(ins), make_field(ins)
    shared = soil_lab(ins, field, also_units=[other], sample_date="2026-12-01", results=[R("碱解氮", "85")])
    a = grant(ins, [str(field)], ["PROFILE", "READINGS"])
    assert nutrients(ins, field).status_code == 404  # 没开这一类
    assert access(ins, field, shared.asset_id) == 404
    b = grant(ins, [str(field)], ["PROFILE", "DOCUMENTS"])
    # 单子还关联了没授权的地块（within 不命中）
    assert data(nutrients(ins, field)) == EMPTY
    assert access(ins, field, shared.asset_id) == 404
    c = grant(ins, [str(field), str(other)], ["PROFILE", "DOCUMENTS"])
    assert data(nutrients(ins, field))["available"] is True
    assert access(ins, field, shared.asset_id) == 200
    for g in (a, b, c):
        revoke(ins, g)
    assert nutrients(ins, field).status_code == 404


def test_pond_gets_unavailable(ins):  # noqa: F811
    grant(ins, [ins.pond_a], ["PROFILE", "DOCUMENTS"])
    assert data(nutrients(ins, ins.pond_a)) == EMPTY
