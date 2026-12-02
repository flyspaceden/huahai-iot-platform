"""真实资料文件校验：作物病虫害（荔枝、龙眼、圣女果、沉香）与罗非鱼病害。

只读 src/huahai_iot_admin/data 下的正式资料，不用夹具；资料写错时在这里发现，而不是等接口返回 503。
"""

import json
import re
from collections import Counter

import pytest

from huahai_iot_admin import species_knowledge
from huahai_iot_admin.pathogen_guide import DATA

CROP = json.loads((DATA / "crop_pest_knowledge.json").read_text(encoding="utf-8"))
TILAPIA = json.loads((DATA / "tilapia_disease_knowledge.json").read_text(encoding="utf-8"))
PATHOGEN = json.loads((DATA / "pathogen_knowledge.json").read_text(encoding="utf-8"))

DISCLAIMER = ("以上用药为参考建议，不构成植保处方。用药前请核对农药标签，"
              "按标签登记的作物、用量和安全间隔期使用，并咨询当地植保技术人员。"
              "因用药产生的后果由使用者自行承担，平台不承担法律责任。")
CROP_CLASSES = {"FRUIT", "VEGETABLE", "HERBAL"}
CATEGORIES = {"DISEASE": {"FUNGUS", "OOMYCETE", "BACTERIA", "VIRUS", "NEMATODE", "OTHER"},
              "PEST": {"INSECT", "MITE"}}
DRUG_TYPES = {"CHEMICAL", "BIOLOGICAL", "BOTANICAL", "MINERAL"}
ENTRY_KEYS = {"id", "name", "latin", "kind", "category", "species", "parts", "period", "conditions", "signs",
              "confirmation", "actions", "images", "treatment", "sources"}
DRUG_KEYS = {"name", "type", "species", "registered_crop", "target", "group_basis", "dose", "method", "phi",
             "max_uses", "notes", "basis"}
IMAGE_KINDS = {"SYMPTOM", "PEST", "MICROSCOPE", "FIELD"}
RESTRICTED_RANGE = "禁止在蔬菜、瓜果、茶叶、菌类、中草药材上使用。"
# 名录“限制使用的农药”里与本平台作物有关的行，range 为原文逐字
REQUIRED_SCOPED = {
    "毒死蜱": (["VEGETABLE"], "禁止在蔬菜上使用。"),
    "三唑磷": (["VEGETABLE"], "禁止在蔬菜上使用。"),
    "氟虫腈": (["FRUIT", "VEGETABLE", "HERBAL"], "禁止在所有农作物上使用（玉米等部分旱田种子包衣除外）。"),
}
# 用途限定（不直接施用于农作物）或不涉及本平台作物的限制使用品种，按裁定不列
NOT_LISTED = {"溴甲烷", "磷化铝", "氯化苦", "丁酰肼", "丁酰肼（比久）",
              "氰戊菊酯", "氟苯虫酰胺", "杀鼠灵", "溴敌隆"}

CROP_SOURCES = {s["id"] for s in CROP["sources"]}
SPECIES = {s["key"]: s for s in CROP["species"]}


def crop_drugs():
    return [(e, d) for e in CROP["entries"] for d in e["treatment"]["drugs"]]


def test_versions():
    assert CROP["version"] == CROP["drug_guide"]["version"] == "2026.12.02-c1"
    assert TILAPIA["version"] == "2026.12.02-t1"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", CROP["drug_guide"]["reviewed_on"])
    assert CROP["drug_guide"]["edition"]


def test_species_and_entry_shape():
    assert [s["key"] for s in CROP["species"]] == list(species_knowledge.CROP_KEYS)
    for item in CROP["species"]:
        assert item["name"] and item["latin"] and item["crop_class"] in CROP_CLASSES and item["crop_names"]
    assert SPECIES["cherry_tomato"]["crop_names"] == ["番茄", "樱桃番茄"]
    assert SPECIES["agarwood"]["crop_names"] == ["沉香", "白木香", "土沉香"]
    assert [c["id"] for c in CROP["categories"]] == ["DISEASE", "PEST"]
    assert len(CROP_SOURCES) == len(CROP["sources"])
    assert all(s["title"] and s["url"] for s in CROP["sources"])
    ids = [e["id"] for e in CROP["entries"]]
    assert len(ids) == len(set(ids))
    for entry in CROP["entries"]:
        assert set(entry) >= ENTRY_KEYS, entry["id"]
        assert set(entry) <= ENTRY_KEYS | {"aliases", "quarantine"}, entry["id"]
        assert entry["category"] in CATEGORIES[entry["kind"]], entry["id"]
        assert entry["species"] and set(entry["species"]) <= set(SPECIES), entry["id"]
        assert entry["name"] and entry["signs"] and entry["actions"] and entry["sources"], entry["id"]
        assert entry["id"].startswith(("litchi-", "longan-", "tomato-", "agarwood-")), entry["id"]


def test_entry_counts():
    for key in SPECIES:
        count = sum(key in e["species"] for e in CROP["entries"])
        # 上限 12；少于 8 条的品种在对照表里写明原因（沉香 6 条）
        assert 1 <= count <= 12, key
    assert 1 <= len(TILAPIA["entries"]) <= 12


def test_every_drug_is_traceable():
    for entry, drug in crop_drugs():
        assert set(drug) == DRUG_KEYS, (entry["id"], drug["name"])
        assert drug["type"] in DRUG_TYPES
        assert drug["basis"] and set(drug["basis"]) <= CROP_SOURCES, (entry["id"], drug["name"])
        assert drug["species"] and set(drug["species"]) <= set(entry["species"]), (entry["id"], drug["name"])
        assert drug["registered_crop"] and drug["target"] and drug["dose"] and drug["phi"]
        assert drug["notes"].endswith("不同产品标签有差别，以所购产品标签为准。"), (entry["id"], drug["name"])
    for entry in CROP["entries"]:
        refs = set(entry["sources"]) | set(entry["treatment"]["basis"])
        refs |= set(entry.get("quarantine", {}).get("basis", []))
        assert refs <= CROP_SOURCES, (entry["id"], refs - CROP_SOURCES)
        # 有药的条目必须写明用药依据；没有登记药物的条目 basis 可为空
        assert entry["treatment"]["basis"] or not entry["treatment"]["drugs"], entry["id"]


def test_drug_cap_and_unique_names_per_species():
    # 只管作物：每个品种视角下每条最多 6 种，药名不重复（荔枝、龙眼共用条目里同名药按品种拆开）
    for entry in CROP["entries"]:
        for key in entry["species"]:
            names = [d["name"] for d in entry["treatment"]["drugs"] if key in d["species"]]
            assert len(names) <= 6, (entry["id"], key)
            assert len(names) == len(set(names)), (entry["id"], key)


def test_registered_crop_matches_species():
    for entry, drug in crop_drugs():
        if drug["group_basis"]:
            continue
        for key in drug["species"]:
            assert any(name in drug["registered_crop"] for name in SPECIES[key]["crop_names"]), \
                (entry["id"], drug["name"], key)


def test_status_matches_drugs():
    for entry in CROP["entries"]:
        treatment = entry["treatment"]
        assert treatment["status"] in {"REGISTERED", "NO_REGISTERED_DRUG"}
        assert (treatment["status"] == "REGISTERED") == bool(treatment["drugs"]), entry["id"]
        assert treatment["summary"], entry["id"]


def test_no_brand_or_maker_words():
    for _, drug in crop_drugs():
        assert not any(word in drug["name"] for word in ("公司", "有限", "牌", "®", "™")), drug["name"]


def test_banned_scopes_and_disclaimer():
    guide = CROP["drug_guide"]
    assert guide["disclaimer"] == DISCLAIMER
    banned = guide["banned"]
    names = [b["name"] for b in banned]
    assert len(names) == len(set(names))
    assert Counter(b["scope"] for b in banned) == {"ALL": 60, "RESTRICTED": 3, "SCOPED": 3}
    for item in banned:
        assert item["scope"] in {"ALL", "RESTRICTED", "SCOPED"}
        assert item["basis"] and set(item["basis"]) <= CROP_SOURCES, item["name"]
        if item["scope"] == "SCOPED":
            classes, text = REQUIRED_SCOPED[item["name"]]
            assert item["classes"] == classes and item["range"] == text, item["name"]
        else:
            assert "classes" not in item, item["name"]
        if item["scope"] == "RESTRICTED":
            assert item["range"] == RESTRICTED_RANGE
    assert {b["name"] for b in banned if b["scope"] == "SCOPED"} == set(REQUIRED_SCOPED)
    assert not NOT_LISTED & set(names)


def test_banned_shown_per_crop_class_on_real_data():
    for key, item in SPECIES.items():
        shown = species_knowledge.banned_for(item["crop_class"], CROP["drug_guide"]["banned"])
        shown = {b["name"] for b in shown}
        assert {"克百威", "乐果", "氟虫腈"} <= shown, key
        assert ("毒死蜱" in shown) == (item["crop_class"] == "VEGETABLE"), key


@pytest.mark.parametrize("key", species_knowledge.CROP_KEYS + ("tilapia",))
@pytest.mark.parametrize("detail", [True, False])
def test_real_catalog_builds(key, detail):
    species_knowledge._cache.clear()
    guide = species_knowledge.build(key, detail)
    assert guide["entries"]


def test_tilapia_refs_resolve_and_drugs_exist_in_pathogen():
    pathogens = {e["id"]: e for e in PATHOGEN["entries"]}
    sources = {s["id"] for s in PATHOGEN["sources"]} | {s["id"] for s in TILAPIA["sources"]}
    categories = {c["id"] for c in TILAPIA["categories"]}
    ids = [e["id"] for e in TILAPIA["entries"]]
    assert len(ids) == len(set(ids))
    for entry in TILAPIA["entries"]:
        assert entry["category"] in categories and entry["actions"], entry["id"]
        treatment = entry["treatment"]
        assert treatment["status"] in {"APPROVED_DRUGS", "VACCINE_PREVENTION", "NO_APPROVED_DRUG"}
        assert treatment["summary"] and set(treatment["basis"]) <= sources, entry["id"]
        if "ref" in entry:
            source = pathogens[entry["ref"]]
            assert entry["id"] == entry["ref"] and entry["category"] == source["category"]
            names = [d["name"] for d in entry["drugs"]]
            assert len(names) == len(set(names))
            assert set(names) <= {d["name"] for d in source["treatment"]["drugs"]}, entry["id"]
            assert (treatment["status"] == "NO_APPROVED_DRUG") == (not names), entry["id"]
        else:
            assert entry["name"] and entry["hosts"] and entry["signs"] and entry["confirmation"]
            assert set(entry["sources"]) <= sources, entry["id"]
            for drug in treatment["drugs"]:
                assert drug["applies_to"] and drug["indication"] and drug["withdrawal"], drug["name"]
                assert drug["basis"] and set(drug["basis"]) <= sources, drug["name"]
        if "tilapia_note" in entry:
            assert entry["tilapia_note"], entry["id"]


def test_tilapia_reportable_has_basis():
    sources = {s["id"] for s in PATHOGEN["sources"]} | {s["id"] for s in TILAPIA["sources"]}
    reportable = [e for e in TILAPIA["entries"] if "reportable" in e]
    assert {e["id"] for e in reportable} == {"aeromonas", "isknv"}
    for entry in reportable:
        assert entry["reportable"]["text"]
        assert "koi-moa-gg573" in entry["reportable"]["basis"]
        assert set(entry["reportable"]["basis"]) <= sources


def test_images_metadata_complete():
    groups = [(CROP["entries"], "crop-"), ([e for e in TILAPIA["entries"] if "ref" not in e], "tilapia-")]
    for entries, prefix in groups:
        for entry in entries:
            for image in entry.get("images", []):
                for field in ("file", "thumb"):
                    assert re.fullmatch(r"[a-z0-9-]{1,64}\.webp", image[field]), image[field]
                    assert image[field].startswith(prefix), image[field]
                assert image["kind"] in IMAGE_KINDS
                assert image["caption"] and image["credit"] and image["license"] and image["source_url"]
