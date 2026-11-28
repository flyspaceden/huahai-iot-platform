"""病原图片与用药建议：开关裁剪剂量字段、图片文件名白名单、图片路由与 /knowledge 同权限。"""

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from huahai_iot_admin.farm_read import FarmIotReader
from huahai_iot_admin.pathogen_guide import CATALOG_PATH, build, media_path
from huahai_iot_farm.api import install_farm_routes
from huahai_iot_farm.permissions import route_permission
from huahai_iot_farm.repository import FarmError

DETAIL = {"dose", "course", "withdrawal", "not_for", "notes"}


def first_image():
    catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    return next(image for entry in catalog["entries"] for image in entry["images"])


def first_drug(guide):
    return next(drug for entry in guide["entries"] for drug in entry["treatment"]["drugs"])


def test_build_hides_dose_fields_when_detail_disabled():
    off, on = build(False), build(True)
    drug_off, drug_on = first_drug(off), first_drug(on)
    assert DETAIL.isdisjoint(drug_off)
    assert {"name", "type", "prescription", "applies_to", "indication", "basis"} <= set(drug_off)
    assert DETAIL <= set(drug_on) and len(on["entries"]) == 21
    assert off["detail_enabled"] is False and on["detail_enabled"] is True
    assert set(drug_off["basis"][0]) == {"id", "title", "locator"}
    assert set(off["drug_guide"]["banned"][0]["basis"][0]) == {"id", "title", "locator"}


def test_media_path_rejects_unknown_and_traversal():
    assert media_path("../pathogen_knowledge.json") is None
    assert media_path("..%2Fx.webp") is None
    assert media_path("not-in-catalog.webp") is None
    image = first_image()
    assert media_path(image["file"]).is_file() and media_path(image["thumb"]).is_file()


@pytest.mark.parametrize("switch", [False, True])
def test_knowledge_response_keeps_items_and_follows_platform_switch(switch):
    reader, calls = FarmIotReader(None), []
    org = str(uuid4())
    reader.drug_detail_enabled = lambda actor, organization_id: calls.append((actor, organization_id)) or switch
    data = reader({"user_id": "u"}, org, None, "knowledge", {})
    assert calls == [({"user_id": "u"}, org)]
    assert data["items"] and data["version"] and data["policy"]
    assert data["pathogens"]["detail_enabled"] is switch
    if switch:
        assert set(first_drug(data["pathogens"])) >= DETAIL
    else:
        assert DETAIL.isdisjoint(first_drug(data["pathogens"]))


def test_media_route_requires_knowledge_permission_and_404s_unknown_files():
    company = str(uuid4())
    granted = {"iot.knowledge.read"}

    def context(request, organization_id, write=False):
        # 与真实 service.context 同一判断：按 route_permission 取权限码，没有就 403
        permission = route_permission(request.url.path, request.method)
        if permission is None or permission not in granted:
            raise FarmError("PERMISSION_DENIED", "无权限", 403)
        return {"user_id": "u"}

    service = SimpleNamespace(context=context, iot_reader=None)
    client = TestClient(install_farm_routes(FastAPI(), service=service))
    base = f"/api/iot/farm/v1/organizations/{company}/knowledge/pathogen-media/"
    name = first_image()["thumb"]
    assert route_permission(base + name, "GET") == route_permission(base.rsplit("/", 2)[0], "GET")
    response = client.get(base + name)
    assert response.status_code == 200 and response.headers["content-type"] == "image/webp"
    assert response.headers["cache-control"] == "private, max-age=86400"
    assert client.get(base + "not-in-catalog.webp").status_code == 404
    granted.clear()
    assert client.get(base + name).status_code == 403
