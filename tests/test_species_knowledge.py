"""品种知识通用模块：品种列表、作物药按品种过滤与降级、开关裁剪、罗非鱼引用展开、图片放行。"""

import json
from pathlib import Path

import pytest

from huahai_iot_admin import pathogen_guide

FIXTURES = Path(__file__).parent / "fixtures" / "species"


@pytest.fixture
def species(monkeypatch):
    from huahai_iot_admin import species_knowledge

    monkeypatch.setattr(species_knowledge, "CROP_PATH", FIXTURES / "crop_pest_fixture.json")
    monkeypatch.setattr(species_knowledge, "TILAPIA_PATH", FIXTURES / "tilapia_fixture.json")
    species_knowledge._cache.clear()
    yield species_knowledge
    species_knowledge._cache.clear()


def test_species_list_order_and_counts(species):
    items = species.species_list()
    assert [i["key"] for i in items][:4] == ["fish", "tilapia", "lychee", "longan"]
    assert items[0] == {"key": "fish", "name": "鱼类通用", "group": "AQUATIC", "source": "PATHOGEN",
                        "count": len(pathogen_guide._catalog()["entries"])}
    assert next(i for i in items if i["key"] == "lychee")["count"] == 4
    assert next(i for i in items if i["key"] == "longan")["count"] == 2


def test_species_list_skips_unreadable_file(species, monkeypatch, tmp_path):
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(species, "CROP_PATH", broken)
    assert [i["key"] for i in species.species_list()] == ["fish", "tilapia"]
    monkeypatch.setattr(species, "TILAPIA_PATH", tmp_path / "missing.json")
    assert [i["key"] for i in species.species_list()] == ["fish"]


def test_crop_build_filters_drugs_by_species(species):
    lychee, longan = species.build("lychee", True), species.build("longan", True)
    shared = lambda g: next(e for e in g["entries"] if e["id"] == "fixture-shared")  # noqa: E731
    assert len(shared(lychee)["treatment"]["drugs"]) == 2
    assert len(shared(longan)["treatment"]["drugs"]) == 1
    assert all("species" not in d for e in lychee["entries"] for d in e["treatment"]["drugs"])
    assert "species" not in lychee["entries"][0]
    assert [e["id"] for e in longan["entries"]] == ["fixture-shared", "fixture-lychee-drug-only"]
    assert lychee["species"] == {"key": "lychee", "name": "荔枝", "latin": "Litchi chinensis",
                                 "group": "CROP", "crop_class": "FRUIT"}


def test_crop_status_downgrades_when_no_drug_left(species):
    item = next(e for e in species.build("longan", True)["entries"] if e["id"] == "fixture-lychee-drug-only")
    assert item["treatment"]["drugs"] == [] and item["treatment"]["status"] == "NO_REGISTERED_DRUG"
    assert item["treatment"]["summary"] == "未查到登记在龙眼上的药物；以农艺、物理和生物措施为主。"


def test_switch_off_strips_detail_fields(species):
    off = species.build("lychee", False)
    drugs = [d for e in off["entries"] for d in e["treatment"]["drugs"]]
    assert drugs and all(set(species.CROP_DETAIL_FIELDS).isdisjoint(d) for d in drugs)
    assert all({"name", "type", "registered_crop", "target", "group_basis"} <= set(d) for d in drugs)
    assert off["detail_enabled"] is False
    t_off = species.build("tilapia", False)
    assert all({"dose", "course", "withdrawal", "not_for", "notes"}.isdisjoint(d)
               for e in t_off["entries"] for d in e["treatment"]["drugs"])
    assert all({"name", "type", "prescription", "applies_to", "indication"} <= set(d)
               for e in t_off["entries"] for d in e["treatment"]["drugs"])


def test_crop_warning_is_always_returned(species, monkeypatch, tmp_path):
    # warning 不属于开关裁剪字段：开关开、关都原样返回
    content = json.loads((FIXTURES / "crop_pest_fixture.json").read_text(encoding="utf-8"))
    shared = next(e for e in content["entries"] if e["id"] == "fixture-shared")
    shared["treatment"]["drugs"][0]["warning"] = "测试夹具：常显提醒。"
    path = tmp_path / "crop.json"
    path.write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(species, "CROP_PATH", path)
    for detail in (True, False):
        drugs = next(e for e in species.build("lychee", detail)["entries"]
                     if e["id"] == "fixture-shared")["treatment"]["drugs"]
        assert drugs[0]["warning"] == "测试夹具：常显提醒。"
        assert "warning" not in drugs[1]


def test_tilapia_keeps_withdrawal_when_on_and_expands_ref(species):
    on = species.build("tilapia", True)
    assert any("withdrawal" in d for e in on["entries"] for d in e["treatment"]["drugs"])
    ref = next(e for e in on["entries"] if e["id"] == "trichodina")
    assert ref["name"] == "车轮虫" and ref["images"] and ref["treatment"]["drugs"][0]["applies_to"]
    assert ref["tilapia_note"].startswith("测试夹具") and "ref" not in ref
    assert all("koi_warning" not in d and "koi_note" not in e
               for e in on["entries"] for d in e["treatment"]["drugs"])
    assert on["species"] == {"key": "tilapia", "name": "罗非鱼", "group": "AQUATIC"}
    assert "koi_note" not in on["drug_guide"]
    assert on["drug_guide"]["disclaimer"] == pathogen_guide.build(False)["drug_guide"]["disclaimer"]
    own = next(e for e in on["entries"] if e["id"] == "fixture-tilapia-new")
    assert set(own["reportable"]["basis"][0]) == {"id", "title", "locator"}


def test_basis_and_sources_are_expanded(species):
    g = species.build("lychee", True)
    assert all(set(b) == {"id", "title", "locator"} for e in g["entries"] for b in e["sources"])
    assert g["drug_guide"]["disclaimer"].startswith("以上用药为参考建议，不构成植保处方。")
    quarantine = next(e for e in g["entries"] if e["id"] == "fixture-quarantine")["quarantine"]
    assert set(quarantine["basis"][0]) == {"id", "title", "locator"}
    assert set(g["drug_guide"]["banned"][0]["basis"][0]) == {"id", "title", "locator"}


def test_banned_filtered_by_crop_class(species):
    banned = species.build("lychee", True)["drug_guide"]["banned"]
    # 蔬菜专用的 SCOPED 不出现在荔枝（FRUIT）上；SCOPED 和 RESTRICTED 带原文适用范围，classes 不返回
    assert [b["name"] for b in banned] == ["测试夹具禁用药", "测试夹具限制使用药", "测试夹具果树限用药"]
    assert [b["scope"] for b in banned] == ["ALL", "RESTRICTED", "SCOPED"]
    assert "range" not in banned[0]
    assert banned[1]["range"] == "禁止在蔬菜、瓜果、茶叶、菌类、中草药材上使用。"
    assert banned[2]["range"] == "测试夹具：禁止在果树上使用。"
    assert all("classes" not in b for b in banned)
    items = [{"name": "全", "scope": "ALL"}, {"name": "限", "scope": "RESTRICTED"},
             {"name": "菜", "scope": "SCOPED", "classes": ["VEGETABLE"]},
             {"name": "三类", "scope": "SCOPED", "classes": ["FRUIT", "VEGETABLE", "HERBAL"]}]
    names = lambda crop_class: [b["name"] for b in species.banned_for(crop_class, items)]  # noqa: E731
    assert names("VEGETABLE") == ["全", "限", "菜", "三类"]
    assert names("FRUIT") == ["全", "限", "三类"]
    assert names("HERBAL") == ["全", "限", "三类"]
    assert names("OTHER") == ["全"]
    with pytest.raises(species.CatalogError):
        species.banned_for("FRUIT", [{"name": "错", "scope": "PARTIAL"}])


def test_unknown_key_and_fish_raise(species):
    for key in ("fish", "mango", "../x", "", "cherry_tomato"):
        with pytest.raises(species.UnknownSpecies) as info:
            species.build(key, True)
        assert isinstance(info.value, KeyError)


def test_broken_catalog_content_raises_catalog_error_not_key_error(species, monkeypatch, tmp_path):
    content = json.loads((FIXTURES / "crop_pest_fixture.json").read_text(encoding="utf-8"))
    content["entries"][0]["sources"].append("missing-src")
    broken = tmp_path / "crop.json"
    broken.write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(species, "CROP_PATH", broken)
    with pytest.raises(species.CatalogError) as info:
        species.build("lychee", True)
    assert not isinstance(info.value, KeyError)
    tilapia = json.loads((FIXTURES / "tilapia_fixture.json").read_text(encoding="utf-8"))
    tilapia["entries"][0]["drugs"] = [{"name": "病原库没有的药"}]
    (tmp_path / "tilapia.json").write_text(json.dumps(tilapia, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(species, "TILAPIA_PATH", tmp_path / "tilapia.json")
    with pytest.raises(species.CatalogError) as info:
        species.build("tilapia", True)
    assert not isinstance(info.value, KeyError)


def test_media_path_allows_species_images_and_survives_broken_species_file(species, monkeypatch, tmp_path):
    names = species.media_names()
    assert {"crop-fixture-shared-1.webp", "crop-fixture-quarantine-1-thumb.webp",
            "tilapia-fixture-1.webp"} <= names
    assert "trichodina-1.webp" not in names  # 引用条目的图片属于病原库
    media = tmp_path / "media"
    media.mkdir()
    (media / "crop-fixture-shared-1.webp").write_bytes(b"x")
    (media / "ich-1.webp").write_bytes(b"x")
    monkeypatch.setattr(pathogen_guide, "MEDIA_DIR", media)
    assert pathogen_guide.media_path("crop-fixture-shared-1.webp") == media / "crop-fixture-shared-1.webp"
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(species, "CROP_PATH", broken)
    assert pathogen_guide.media_path("ich-1.webp") == media / "ich-1.webp"
    assert pathogen_guide.media_path("crop-fixture-shared-1.webp") is None
    # 作物资料损坏时，罗非鱼图片仍放行
    assert "tilapia-fixture-1.webp" in species.media_names()
    (media / "tilapia-fixture-1.webp").write_bytes(b"x")
    assert pathogen_guide.media_path("tilapia-fixture-1.webp") == media / "tilapia-fixture-1.webp"
