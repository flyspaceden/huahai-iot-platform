"""锦鲤病害知识库：资料文件结构与用药约束校验。"""

import re

from huahai_iot_admin import koi_disease_guide
from huahai_iot_admin.pathogen_guide import MEDIA_DIR, _catalog as pathogen_catalog

STRESSOR_KEYS = {"do", "ph", "tan", "nitrite", "nh3", "temp_swing", "ph_swing", "salinity", "turbidity"}
SCALELESS_WARNING = "原文：无鳞鱼禁用。德系（少鳞、无鳞）锦鲤请勿使用。"
DRUG_NOTE = "锦鲤为观赏鱼，此处不列休药期；以上药物参考的是国家批准的水产养殖用兽药。"
USER_SOURCES = {"user-water", "user-disease"}

KOI = koi_disease_guide.catalog()
PATHOGEN = pathogen_catalog()
PATHOGEN_ENTRIES = {entry["id"]: entry for entry in PATHOGEN["entries"]}


def _ref_drug(entry, name):
    return next(d for d in PATHOGEN_ENTRIES[entry["ref"]]["treatment"]["drugs"] if d["name"] == name)


def _all_drugs():
    """(条目 id, 锦鲤文件里的药, 原文药) — 引用条目的原文取病原知识库。"""
    for entry in KOI["entries"]:
        if "ref" in entry:
            for drug in entry["drugs"]:
                yield entry["id"], drug, _ref_drug(entry, drug["name"])
        else:
            for drug in entry["treatment"]["drugs"]:
                yield entry["id"], drug, drug


def _has_key(value, key):
    if isinstance(value, dict):
        return key in value or any(_has_key(v, key) for v in value.values())
    if isinstance(value, list):
        return any(_has_key(v, key) for v in value)
    return False


def test_refs_and_drug_names_resolve():
    ids = [entry["id"] for entry in KOI["entries"]]
    assert len(ids) == len(set(ids)) == 16
    assert "ichthyobodo" not in ids
    for entry in KOI["entries"]:
        if "ref" not in entry:
            continue
        assert entry["ref"] in PATHOGEN_ENTRIES, entry["id"]
        names = {d["name"] for d in PATHOGEN_ENTRIES[entry["ref"]]["treatment"]["drugs"]}
        for drug in entry["drugs"]:
            assert drug["name"] in names, (entry["id"], drug["name"])
    names = koi_disease_guide.entry_names()
    assert names["ich"] == PATHOGEN_ENTRIES["ich"]["name"]
    assert names["khv"] == "锦鲤疱疹病毒病"
    assert names["columnaris"] == "细菌性烂鳃病"


def test_no_withdrawal_and_no_banned_drug():
    assert not _has_key(KOI, "withdrawal")
    assert KOI["drug_note"] == DRUG_NOTE
    for entry in KOI["entries"]:
        texts = [entry["treatment"]["summary"], *entry["treatment"]["prevention"], *entry["actions"]]
        assert not [t for t in texts if "休药期" in t], entry["id"]
    # 禁用药名称取中文名片段（含别名、分项），取法同 tests/test_pathogen_catalog.py
    banned_terms = {t for b in PATHOGEN["drug_guide"]["banned"] for t in re.findall(r"[一-鿿]{2,}", b["name"])}
    banned_terms -= {"及其盐", "类及其盐"}
    assert banned_terms
    for entry_id, drug, _ in _all_drugs():
        assert not [t for t in banned_terms if t in drug["name"]], (entry_id, drug["name"])


def test_scaleless_drugs_carry_warning():
    warned = 0
    for entry_id, drug, original in _all_drugs():
        scaleless = any("无鳞鱼" in (original.get(key) or "") for key in ("applies_to", "not_for", "notes"))
        if scaleless:
            assert drug.get("koi_warning") == SCALELESS_WARNING, (entry_id, drug["name"])
            warned += 1
    assert warned == 9 + 3  # 引用 3 条 × 3 味 + 鱼鲺病 3 味


def test_virus_entries_list_no_chemical_drug():
    for entry in KOI["entries"]:
        if entry["category"] != "virus":
            continue
        drugs = entry["drugs"] if "ref" in entry else entry["treatment"]["drugs"]
        originals = [_ref_drug(entry, d["name"]) for d in drugs] if "ref" in entry else drugs
        assert all(d["type"] in ("VACCINE", "TCM") for d in originals), entry["id"]


def test_every_rule_is_sourced():
    entry_ids = {entry["id"] for entry in KOI["entries"]}
    source_ids = {s["id"] for s in KOI["sources"]} | {s["id"] for s in PATHOGEN["sources"]}
    assert len(KOI["risk_rules"]) == 9
    for rule in KOI["risk_rules"]:
        assert rule["entry"] in entry_ids, rule["id"]
        temp = rule["temp"]
        assert "min" in temp or "max" in temp, rule["id"]
        if "min" in temp and "max" in temp:
            assert temp["min"] < temp["max"], rule["id"]
        assert set(rule["stressors"]) <= STRESSOR_KEYS, rule["id"]
        assert rule["basis"] and set(rule["basis"]) <= source_ids, rule["id"]
        assert set(rule["basis"]) - USER_SOURCES, rule["id"]


def test_displayed_text_has_no_english_quotes():
    # 养殖户看中文：显示给用户的文字不夹英文原文摘句（拉丁名、药品字段除外；机构缩写单列放行）
    allowed = {"WOAH"}
    for entry in KOI["entries"]:
        texts = [entry.get(key, "") for key in ("hosts", "signs", "confirmation", "koi_note")]
        texts += [*entry["actions"], entry["treatment"]["summary"], *entry["treatment"]["prevention"]]
        texts.append(entry.get("reportable", {}).get("text", ""))
        words = {w for text in texts for w in re.findall(r"[A-Za-z]{4,}", text)} - allowed
        assert not words, (entry["id"], words)
        assert not [w for w in ("seems", "responsible", "资料", "原文") if w in entry.get("latin", "")], entry["id"]


def test_sources_and_images():
    koi_ids = {s["id"] for s in KOI["sources"]}
    assert all(key.startswith("koi-") for key in koi_ids)
    source_ids = koi_ids | {s["id"] for s in PATHOGEN["sources"]}
    pattern = re.compile(r"^[a-z0-9-]{1,64}\.webp$")
    for entry in KOI["entries"]:
        used = list(entry["treatment"]["basis"]) + list(entry.get("sources", []))
        used += entry.get("reportable", {}).get("basis", [])
        if "ref" not in entry:
            used += [key for drug in entry["treatment"]["drugs"] for key in drug["basis"]]
        assert used and set(used) <= source_ids, (entry["id"], set(used) - source_ids)
        for image in entry.get("images", []):
            for key in ("file", "thumb"):
                assert pattern.match(image[key]) and image[key].startswith("koi-"), image[key]
                assert (MEDIA_DIR / image[key]).is_file(), image[key]
            for key in ("credit", "license", "source_url"):
                assert image[key].strip(), image["file"]
    reportable = {entry["id"] for entry in KOI["entries"] if "reportable" in entry}
    assert reportable == {"khv", "svc", "cev", "aeromonas"}
    assert koi_disease_guide.media_names() == {
        image[key] for entry in KOI["entries"] for image in entry.get("images", []) for key in ("file", "thumb")
    }
