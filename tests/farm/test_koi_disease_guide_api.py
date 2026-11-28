"""锦鲤病害知识接口：引用条目展开、用药按开关裁剪且永不返回休药期、权限与图片放行、水产接口不变。"""

from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from huahai_iot_admin import koi_disease_guide, pathogen_guide
from huahai_iot_admin.farm_read import FarmIotReader
from huahai_iot_farm.api import install_farm_routes
from huahai_iot_farm.permissions import route_permission
from huahai_iot_farm.repository import FarmError

DETAIL = {"dose", "course", "not_for", "notes"}
DRUG_NOTE = "锦鲤为观赏鱼，此处不列休药期；以上药物参考的是国家批准的水产养殖用兽药。"
ORG = "/api/iot/farm/v1/organizations/{}"


def drugs(guide):
    return [drug for entry in guide["entries"] for drug in entry["treatment"]["drugs"]]


def entry(guide, entry_id):
    return next(item for item in guide["entries"] if item["id"] == entry_id)


def test_build_never_returns_withdrawal_and_hides_dose_when_off():
    off, on = koi_disease_guide.build(False), koi_disease_guide.build(True)
    assert off["detail_enabled"] is False and on["detail_enabled"] is True
    assert all("withdrawal" not in drug for drug in drugs(off) + drugs(on))
    assert all(DETAIL.isdisjoint(drug) for drug in drugs(off))
    assert any("dose" in drug for drug in drugs(on))
    assert all({"applies_to", "indication"} <= set(drug) for drug in drugs(off))
    warned_on = [drug["name"] for drug in drugs(on) if "koi_warning" in drug]
    assert warned_on and warned_on == [drug["name"] for drug in drugs(off) if "koi_warning" in drug]


def test_ref_entries_are_expanded_and_filtered():
    guide = koi_disease_guide.build(False)
    item = entry(guide, "dactylogyrus")
    assert item["name"] == "指环虫" and item["images"]
    listed = [drug["name"] for drug in next(e for e in koi_disease_guide.catalog()["entries"]
                                             if e["id"] == "dactylogyrus")["drugs"]]
    assert [drug["name"] for drug in item["treatment"]["drugs"]] == listed
    assert "复方甲苯咪唑粉" not in listed
    assert set(item["treatment"]["drugs"][0]["basis"][0]) == {"id", "title", "locator"}
    assert "ref" not in item and "sources" not in item


def test_drug_guide_keeps_disclaimer_and_adds_koi_note():
    koi, pathogen = koi_disease_guide.build(False)["drug_guide"], pathogen_guide.build(False)["drug_guide"]
    assert koi["disclaimer"] == pathogen["disclaimer"]
    assert koi["koi_note"] == DRUG_NOTE
    assert len(koi["banned"]) == len(pathogen["banned"])


def test_reportable_entries_expand_basis():
    reportable = entry(koi_disease_guide.build(False), "khv")["reportable"]
    assert reportable["text"]
    assert reportable["basis"]
    assert all(set(item) == {"id", "title", "locator"} for item in reportable["basis"])


def test_route_permission_and_media():
    base = ORG.format(uuid4())
    assert route_permission(base + "/koi/disease-knowledge", "GET") == "iot.knowledge.read"
    assert route_permission(base + "/koi/pools", "GET") == "iot.telemetry.read"
    for name in koi_disease_guide.media_names():  # Task 2 加图之前名单为空，循环不执行
        assert pathogen_guide.media_path(name) is not None


def test_aquaculture_knowledge_response_unchanged():
    reader = FarmIotReader(None)
    reader.drug_detail_enabled = lambda actor, organization_id: False
    data = reader({"user_id": "u"}, str(uuid4()), None, "knowledge", {})
    ids = {item["id"] for item in data["pathogens"]["entries"]}
    assert len(ids) == 21 and "khv" not in ids


def test_route_koi_200_aquaculture_409_no_permission_403():
    state = {"granted": {"iot.knowledge.read"}, "business_type": "KOI"}

    def context(request, organization_id, write=False):
        # 与真实 service.context 同一判断：按 route_permission 取权限码，没有就 403
        permission = route_permission(request.url.path, request.method)
        if permission is None or permission not in state["granted"]:
            raise FarmError("PERMISSION_DENIED", "无权限", 403)
        return {"user_id": "u"}

    tx = SimpleNamespace(one=lambda sql, *args: {"business_type": state["business_type"]})
    service = SimpleNamespace(
        context=context, run=lambda actor, org, operation: operation(tx), iot_reader=None
    )
    client = TestClient(install_farm_routes(FastAPI(), service=service))
    url = ORG.format(uuid4()) + "/koi/disease-knowledge"

    response = client.get(url)
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["version"] == "2026.11.28-k1" and data["detail_enabled"] is False
    assert all("withdrawal" not in drug and "dose" not in drug for drug in drugs(data))

    # 开关开：返回剂量类字段，休药期仍永不返回
    tx.one = lambda sql, *args: ({"enabled": True} if "pathogen_drug_detail_enabled" in sql
                                 else {"business_type": state["business_type"]})
    data = client.get(url).json()["data"]
    assert data["detail_enabled"] is True
    assert any("dose" in drug for drug in drugs(data))
    assert all("withdrawal" not in drug for drug in drugs(data))
    tx.one = lambda sql, *args: {"business_type": state["business_type"]}

    state["business_type"] = "AQUACULTURE"
    response = client.get(url)
    assert response.status_code == 409 and response.json()["error"]["reason_code"] == "KOI_ONLY"

    state["business_type"] = "KOI"
    state["granted"] = set()
    assert client.get(url).status_code == 403


def test_route_503_when_catalog_unreadable(monkeypatch, tmp_path):
    monkeypatch.setattr(koi_disease_guide, "CATALOG_PATH", tmp_path / "missing.json")
    monkeypatch.setattr(koi_disease_guide, "_cache", None)
    service = SimpleNamespace(
        context=lambda request, organization_id, write=False: {"user_id": "u"},
        run=lambda actor, org, operation: operation(SimpleNamespace(one=lambda *a: {"business_type": "KOI"})),
        iot_reader=None,
    )
    client = TestClient(install_farm_routes(FastAPI(), service=service))
    response = client.get(ORG.format(uuid4()) + "/koi/disease-knowledge")
    assert response.status_code == 503 and response.json()["error"]["reason_code"] == "KNOWLEDGE_UNAVAILABLE"
    # 锦鲤资料读不到时图片放行只用病原名单，不报错
    assert pathogen_guide.media_path("not-in-catalog.webp") is None
    pathogen_image = next(image["file"] for item in pathogen_guide._catalog()["entries"]
                          for image in item.get("images", []) if image.get("file"))
    assert pathogen_guide.media_path(pathogen_image) is not None


def test_media_falls_back_to_pathogen_list_on_any_koi_error(monkeypatch):
    def broken():
        raise RuntimeError("koi catalog broken")

    monkeypatch.setattr(koi_disease_guide, "media_names", broken)
    pathogen_image = next(image["file"] for item in pathogen_guide._catalog()["entries"]
                          for image in item.get("images", []) if image.get("file"))
    assert pathogen_guide.media_path(pathogen_image) is not None
    assert pathogen_guide.media_path("not-in-catalog.webp") is None
