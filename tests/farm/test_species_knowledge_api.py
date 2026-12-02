"""品种知识接口：列表与详情两条路由、开关裁剪、未知 key 404、资料坏了 503、权限与 nginx 白名单。"""

import re
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from huahai_iot_admin.farm_read import FarmIotReader
from huahai_iot_farm.api import install_farm_routes
from huahai_iot_farm.permissions import route_permission
from huahai_iot_farm.repository import FarmError

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "species"
EXAMPLE = Path(__file__).resolve().parents[2] / "deploy/farm/nginx-farm-route-map.conf.example"
ORG = "/api/iot/farm/v1/organizations/{}"
DETAIL = {"dose", "method", "phi", "max_uses", "notes"}


@pytest.fixture
def species(monkeypatch):
    from huahai_iot_admin import species_knowledge

    monkeypatch.setattr(species_knowledge, "CROP_PATH", FIXTURES / "crop_pest_fixture.json")
    monkeypatch.setattr(species_knowledge, "TILAPIA_PATH", FIXTURES / "tilapia_fixture.json")
    species_knowledge._cache.clear()
    yield species_knowledge
    species_knowledge._cache.clear()


def make_client(switch_on=False, granted=("iot.knowledge.read",)):
    def context(request, organization_id, write=False):
        # 与真实 service.context 同一判断：按 route_permission 取权限码，没有就 403
        permission = route_permission(request.url.path, request.method)
        if permission is None or permission not in granted:
            raise FarmError("PERMISSION_DENIED", "无权限", 403)
        return {"user_id": "u"}

    def one(sql, *args):
        if "pathogen_drug_detail_enabled" in sql:
            return {"enabled": switch_on}
        raise AssertionError("品种知识接口不应查公司类型等其他数据: " + sql)

    reader = FarmIotReader(None)
    reader.drug_detail_enabled = lambda actor, organization_id: False
    service = SimpleNamespace(
        context=context,
        run=lambda actor, org, operation: operation(SimpleNamespace(one=one)),
        iot_reader=reader,
    )
    return TestClient(install_farm_routes(FastAPI(), service=service))


@pytest.fixture
def client(species):
    return make_client()


def crop_drugs(data):
    return [drug for entry in data["entries"] for drug in entry["treatment"]["drugs"]]


def test_species_list_route(client):
    response = client.get(ORG.format(uuid4()) + "/knowledge/species")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["detail_enabled"] is False
    assert data["items"][0]["key"] == "fish" and data["items"][0]["source"] == "PATHOGEN"
    assert [item["key"] for item in data["items"]][:4] == ["fish", "tilapia", "lychee", "longan"]


def test_species_detail_route_respects_switch(species):
    url = ORG.format(uuid4()) + "/knowledge/species/lychee"
    on = make_client(switch_on=True).get(url)
    off = make_client(switch_on=False).get(url)
    assert on.status_code == 200 and off.status_code == 200
    on, off = on.json()["data"], off.json()["data"]
    assert on["detail_enabled"] is True and off["detail_enabled"] is False
    assert any("dose" in drug and "phi" in drug for drug in crop_drugs(on))
    assert crop_drugs(off) and all(DETAIL.isdisjoint(drug) for drug in crop_drugs(off))
    assert on["species"]["key"] == "lychee" and on["species"]["group"] == "CROP"
    assert make_client(switch_on=True).get(url).json()["data"]["detail_enabled"] is True
    # 罗非鱼：开时保留休药期，关时不返回
    t_url = ORG.format(uuid4()) + "/knowledge/species/tilapia"
    t_on = make_client(switch_on=True).get(t_url).json()["data"]
    t_off = make_client(switch_on=False).get(t_url).json()["data"]
    assert any("withdrawal" in drug for drug in crop_drugs(t_on))
    assert all("withdrawal" not in drug and "dose" not in drug for drug in crop_drugs(t_off))


def test_agarwood_forest_warning_returned_when_switch_off():
    # 真实资料：沉香“林木”大类登记的药，开关关时 warning 仍在接口里
    from huahai_iot_admin import species_knowledge

    species_knowledge._cache.clear()
    url = ORG.format(uuid4()) + "/knowledge/species/agarwood"
    off = make_client(switch_on=False).get(url).json()["data"]
    warned = [drug for drug in crop_drugs(off) if drug.get("warning")]
    assert len(warned) == 8 and all(DETAIL.isdisjoint(drug) for drug in warned)
    assert all(drug["warning"].startswith("登记作物为林木") for drug in warned)


def test_unknown_or_fish_key_is_404(client):
    base = ORG.format(uuid4()) + "/knowledge/species/"
    for key in ("fish", "mango", "a" * 40, "Lychee", "cherry_tomato"):
        response = client.get(base + key)
        assert response.status_code == 404, key
        assert response.json()["error"]["reason_code"] == "RESOURCE_NOT_FOUND"
        assert "json" not in response.text and "/Users" not in response.text


def test_broken_catalog_is_503_and_knowledge_route_untouched(species, monkeypatch, tmp_path):
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(species, "CROP_PATH", broken)
    monkeypatch.setattr(species, "TILAPIA_PATH", tmp_path / "missing.json")
    client = make_client()
    base = ORG.format(uuid4())
    for key in ("lychee", "tilapia"):
        response = client.get(base + "/knowledge/species/" + key)
        assert response.status_code == 503, key
        assert response.json()["error"]["reason_code"] == "KNOWLEDGE_UNAVAILABLE"
        assert "broken" not in response.text and "missing" not in response.text
    # 列表跳过读不到的资料，鱼类通用照常
    listed = client.get(base + "/knowledge/species")
    assert listed.status_code == 200
    assert [item["key"] for item in listed.json()["data"]["items"]] == ["fish"]
    knowledge = client.get(base + "/knowledge")
    assert knowledge.status_code == 200
    assert len(knowledge.json()["data"]["pathogens"]["entries"]) == 21


def test_list_503_when_assembly_fails(species, monkeypatch):
    def broken():
        raise RuntimeError("boom")

    monkeypatch.setattr(species, "species_list", broken)
    response = make_client().get(ORG.format(uuid4()) + "/knowledge/species")
    assert response.status_code == 503
    assert response.json()["error"]["reason_code"] == "KNOWLEDGE_UNAVAILABLE"


def test_no_permission_is_403(species):
    client = make_client(granted=())
    base = ORG.format(uuid4())
    assert client.get(base + "/knowledge/species").status_code == 403
    assert client.get(base + "/knowledge/species/lychee").status_code == 403


def test_route_permission():
    base = ORG.format(uuid4())
    assert route_permission(base + "/knowledge/species", "GET") == "iot.knowledge.read"
    assert route_permission(base + "/knowledge/species/lychee", "GET") == "iot.knowledge.read"


def test_nginx_example_lists_both_routes():
    lines = [line.strip() for line in EXAMPLE.read_text().splitlines()]
    org = "[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
    prefix = f"~^GET:/api/iot/farm/v1/organizations/{org}/knowledge/species"
    listing = f'"{prefix}$" 1;'
    detail = f'"{prefix}/[a-z_]{{1,32}}$" 1;'
    assert listing in lines and detail in lines
    # 紧跟在 /knowledge/pathogen-media 那行后面
    media = next(i for i, line in enumerate(lines) if "/knowledge/pathogen-media/" in line)
    assert lines[media + 1] == listing and lines[media + 2] == detail
    pattern = re.compile(detail.split('"')[1][1:])
    org_id = str(uuid4())
    assert pattern.match(f"GET:/api/iot/farm/v1/organizations/{org_id}/knowledge/species/cherry_tomato")
    assert not pattern.match(f"GET:/api/iot/farm/v1/organizations/{org_id}/knowledge/species/../x")
    assert not pattern.match(f"GET:/api/iot/farm/v1/organizations/{org_id}/knowledge/species/" + "a" * 33)
