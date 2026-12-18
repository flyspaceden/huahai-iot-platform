"""真实资料文件校验：作物病虫害（荔枝、龙眼、圣女果、沉香）与罗非鱼病害。

只读 src/huahai_iot_admin/data 下的正式资料，不用夹具；资料写错时在这里发现，而不是等接口返回 503。
"""

import json
import re
from collections import Counter
from pathlib import Path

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
# 用户裁定：沉香按“林木”大类登记的药常显这句提醒（不属于开关裁剪字段）
AGARWOOD_FOREST_WARNING = "登记作物为林木，标签未规定沉香叶、沉香药材的安全间隔期；采叶、采香前请咨询当地植保或林业部门。"
RESTRICTED_RANGE = "禁止在蔬菜、瓜果、茶叶、菌类、中草药材上使用。"
# 名录“限制使用的农药”里与本平台作物有关的行，range 为原文逐字
REQUIRED_SCOPED = {
    "毒死蜱": (["VEGETABLE"], "禁止在蔬菜上使用。"),
    "三唑磷": (["VEGETABLE"], "禁止在蔬菜上使用。"),
    "氟虫腈": (["FRUIT", "VEGETABLE", "HERBAL"], "禁止在所有农作物上使用（玉米等部分旱田种子包衣除外）。"),
}
# 用途限定（不直接施用于农作物）或不涉及本平台作物的限制使用品种，按裁定不列
NOT_LISTED = {"溴甲烷", "磷化铝", "氯化苦", "丁酰肼", "丁酰肼（比久）", "氰戊菊酯", "氟苯虫酰胺",
              "C 型肉毒梭菌毒素", "C型肉毒梭菌毒素", "敌鼠钠盐", "D 型肉毒梭菌毒素", "D型肉毒梭菌毒素",
              "氟鼠灵", "杀鼠灵", "杀鼠醚", "溴敌隆", "溴鼠灵"}

# M1 修复第 1 轮：荔枝龙眼、沉香稿的药名统一为圣女果写法“成分 含量剂型”（只改 name）。旧名 → 新名：
DRUG_RENAMES = {
    "80%代森锰锌可湿性粉剂": "代森锰锌 80%可湿性粉剂",
    "23.4%双炔酰菌胺悬浮剂": "双炔酰菌胺 23.4%悬浮剂",
    "60%唑醚·代森联水分散粒剂": "唑醚·代森联 60%水分散粒剂",
    "33.5%喹啉铜悬浮剂": "喹啉铜 33.5%悬浮剂",
    "250克/升嘧菌酯悬浮剂": "嘧菌酯 250克/升悬浮剂",
    "280克/升氟噻唑·双炔酰悬浮剂": "氟噻唑·双炔酰 280克/升悬浮剂",
    "25%咪鲜胺乳油": "咪鲜胺 25%乳油",
    "400克/升氯氟醚·吡唑酯悬浮剂": "氯氟醚·吡唑酯 400克/升悬浮剂",
    "325克/升苯甲·嘧菌酯悬浮剂": "苯甲·嘧菌酯 325克/升悬浮剂",
    "40%腈菌唑可湿性粉剂": "腈菌唑 40%可湿性粉剂",
    "10%苯醚甲环唑水分散粒剂": "苯醚甲环唑 10%水分散粒剂",
    "40%苯甲·吡唑酯微乳剂": "苯甲·吡唑酯 40%微乳剂",
    "200克/升四唑虫酰胺悬浮剂": "四唑虫酰胺 200克/升悬浮剂",
    "200克/升氯虫苯甲酰胺悬浮剂": "氯虫苯甲酰胺 200克/升悬浮剂",
    "35%氯虫苯甲酰胺水分散粒剂": "氯虫苯甲酰胺 35%水分散粒剂",
    "5%甲氨基阿维菌素苯甲酸盐微乳剂": "甲氨基阿维菌素苯甲酸盐 5%微乳剂",
    "16%氯氰·马拉松乳油": "氯氰·马拉松 16%乳油",
    "22%高氯·辛硫磷乳油": "高氯·辛硫磷 22%乳油",
    "25克/升溴氰菊酯乳油": "溴氰菊酯 25克/升乳油",
    "50克/升顺式氯氰菊酯乳油": "顺式氯氰菊酯 50克/升乳油",
    "25克/升高效氯氟氰菊酯乳油": "高效氯氟氰菊酯 25克/升乳油",
    "8%高效氯氰菊酯·虱螨脲乳油": "高效氯氰菊酯·虱螨脲 8%乳油",
    "40%除虫脲悬浮剂": "除虫脲 40%悬浮剂",
    "辛硫磷 40% 乳油": "辛硫磷 40%乳油",
    "金龟子绿僵菌CQMa421 80亿孢子/毫升 可分散油悬浮剂": "金龟子绿僵菌CQMa421 80亿孢子/毫升可分散油悬浮剂",
    "噻虫啉 2% 微囊悬浮剂": "噻虫啉 2%微囊悬浮剂",
    "吡虫啉 15% 微囊悬浮剂": "吡虫啉 15%微囊悬浮剂",
    "高效氯氰菊酯 3% 微囊悬浮剂": "高效氯氰菊酯 3%微囊悬浮剂",
    "氯氟·噻虫胺 25% 微囊悬浮-悬浮剂": "氯氟·噻虫胺 25%微囊悬浮-悬浮剂",
    "百菌清 10% 油剂": "百菌清 10%油剂",
    "百菌清 2.5% 烟剂": "百菌清 2.5%烟剂",
}
# 合并时经授权补的 basis（烟粉虱噻虫嗪补熊蜂提醒出处），其余字段都应与审查通过稿逐字相同
BASIS_ADDED = {("tomato-whitefly", "噻虫嗪 25%水分散粒剂"): ["bj-2024-overwinter"]}
DRAFTS = Path(__file__).resolve().parents[1] / "docs/plans/species_content"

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
        assert set(drug) - {"warning"} == DRUG_KEYS, (entry["id"], drug["name"])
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


def test_agarwood_forest_drugs_carry_warning():
    forest = [(e, d) for e, d in crop_drugs() if "agarwood" in d["species"] and "林木" in d["registered_crop"]]
    assert len(forest) == 8
    for entry, drug in crop_drugs():
        if (entry, drug) in forest:
            assert drug["group_basis"] and drug["warning"] == AGARWOOD_FOREST_WARNING, (entry["id"], drug["name"])
        else:
            assert "warning" not in drug, (entry["id"], drug["name"])
    assert "warning" not in species_knowledge.CROP_DETAIL_FIELDS
    built = species_knowledge.build("agarwood", False)
    shown = [d for e in built["entries"] for d in e["treatment"]["drugs"] if "warning" in d]
    assert len(shown) == 8 and all(d["warning"] == AGARWOOD_FOREST_WARNING for d in shown)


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


ATTRIBUTION = ("credit", "license", "source_url")


def check_image(image, prefix):
    for field in ("file", "thumb"):
        assert re.fullmatch(r"[a-z0-9-]{1,64}\.webp", image[field]), image[field]
        assert image[field].startswith(prefix), image[field]
    assert image["kind"] in IMAGE_KINDS
    assert image["caption"]
    # 公开授权照片三项都要有；自绘图三项同时为空字符串；不允许只空其中一两项
    filled = [bool(image[k]) for k in ATTRIBUTION]
    assert all(filled) or (not any(filled) and all(image[k] == "" for k in ATTRIBUTION)), image["file"]


def test_images_metadata_complete():
    groups = [(CROP["entries"], "crop-"), ([e for e in TILAPIA["entries"] if "ref" not in e], "tilapia-")]
    for entries, prefix in groups:
        for entry in entries:
            for image in entry.get("images", []):
                check_image(image, prefix)


def test_crop_image_species_tags_and_every_species_has_its_own_picture():
    """共用条目的配图可标适用品种：标签只能是条目自己的品种；每个品种看到的每一条都至少有一张图。"""
    for entry in CROP["entries"]:
        for image in entry["images"]:
            if "species" in image:
                assert image["species"] and set(image["species"]) <= set(entry["species"]), image["file"]
        for key in entry["species"]:
            visible = [i for i in entry["images"] if key in i.get("species", [key])]
            assert visible, (entry["id"], key)
            built = next(e for e in species_knowledge.build(key, False)["entries"] if e["id"] == entry["id"])
            assert [i["file"] for i in built["images"]] == [i["file"] for i in visible]
            assert all("species" not in i for i in built["images"])


def test_image_attribution_all_or_nothing():
    base = {"file": "crop-x-1.webp", "thumb": "crop-x-1-thumb.webp", "kind": "SYMPTOM", "caption": "示意图",
            "credit": "作者", "license": "CC0", "source_url": "https://commons.wikimedia.org/wiki/File:X.jpg"}
    check_image(base, "crop-")
    check_image({**base, "credit": "", "license": "", "source_url": ""}, "crop-")
    for blank in (("credit",), ("license",), ("source_url",),
                  ("credit", "license"), ("license", "source_url"), ("credit", "source_url")):
        with pytest.raises(AssertionError):
            check_image({**base, **{k: "" for k in blank}}, "crop-")
    for missing in ("caption", "file", "thumb"):
        with pytest.raises(AssertionError):
            check_image({**base, "credit": "", "license": "", "source_url": "", missing: ""}, "crop-")


def registered_images():
    own_tilapia = [e for e in TILAPIA["entries"] if "ref" not in e]
    return [image for entry in CROP["entries"] + own_tilapia for image in entry.get("images", [])]


def test_registered_image_files_exist_and_all_media_registered():
    media = DATA / "pathogen_media"
    images = registered_images()
    registered = [image[k] for image in images for k in ("file", "thumb")]
    assert len(registered) == len(set(registered))
    for name in registered:
        assert (media / name).is_file(), name
    on_disk = {p.name for p in media.iterdir() if p.name.startswith(("crop-", "tilapia-"))}
    assert on_disk == set(registered)
    # 用户同意的清单：作物 24 张 + 2026-12-03 补图 17 张 + 自绘 7 张 + 2026-12-19 龙眼自绘 5 张、罗非鱼 7 张
    # 2026-12-19 另加龙眼照片 2 张（炭疽病、荔枝蝽成虫，用户同意下载）
    assert sum(i["file"].startswith("crop-") for i in images) == 55
    assert sum(not i["credit"] for i in images) == 12
    assert sum(i["file"].startswith("tilapia-") for i in images) == 7
    # 自绘图 source_url 为空字符串（三项署名同时为空，见 check_image）
    # 每个作物条目都至少有一张图（2026-12-03 用户要求全部补齐）
    assert all(e["images"] for e in CROP["entries"])
    assert all(not i["source_url"] or i["source_url"].startswith((
        "https://commons.wikimedia.org/wiki/File:", "https://pmc.ncbi.nlm.nih.gov/articles/PMC",
        "https://www.inaturalist.org/photos/",
        "https://std.vnuhcmjournal.com.vn/index.php/stdj/article/view/")) for i in images)


def test_drug_renames_only_change_name():
    # 新旧名去空格后字符相同（只调语序和空格）；资料里不再出现旧名
    for old, new in DRUG_RENAMES.items():
        assert sorted(old.replace(" ", "")) == sorted(new.replace(" ", "")), old
    names = {d["name"] for _, d in crop_drugs()}
    assert not names & set(DRUG_RENAMES)
    assert all(re.fullmatch(r"\S+ \S+", n) or n.count(" ") == 2 for n in names)
    # 除 name 外，每味药与审查通过稿（species_content/*.json）逐字相同
    drafts = {}
    for part in ("lychee_longan", "cherry_tomato", "agarwood"):
        for entry in json.loads((DRAFTS / f"{part}.json").read_text(encoding="utf-8"))["entries"]:
            for drug in entry["treatment"]["drugs"]:
                key = (entry["id"], DRUG_RENAMES.get(drug["name"], drug["name"]), tuple(drug["species"]))
                drafts[key] = drug
    for entry, drug in crop_drugs():
        draft = dict(drafts.pop((entry["id"], drug["name"], tuple(drug["species"]))))
        draft["basis"] = draft["basis"] + BASIS_ADDED.get((entry["id"], drug["name"]), [])
        # warning 是 I1 按用户裁定新增的常显提醒，审查通过稿里没有
        assert {k: v for k, v in drug.items() if k not in ("name", "warning")} == \
            {k: v for k, v in draft.items() if k != "name"}, (entry["id"], drug["name"])
    assert not drafts
