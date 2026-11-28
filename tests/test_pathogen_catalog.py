"""病原知识库：图片与国标用药建议的结构校验。"""

import json
import re
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "src" / "huahai_iot_admin" / "data"
CATALOG = json.loads((DATA / "pathogen_knowledge.json").read_text(encoding="utf-8"))
MEDIA = DATA / "pathogen_media"

DISCLAIMER = (
    "以上用药为参考建议，不构成诊疗处方。用药前请核对药品说明书，并咨询执业兽医；"
    "处方药须凭执业兽医处方使用。因用药产生的后果由使用者自行承担，平台不承担法律责任。"
)
STATUSES = {"APPROVED_DRUGS", "VACCINE_PREVENTION", "NO_APPROVED_DRUG", "NOT_IN_FISH"}
DRUG_TYPES = {"CHEMICAL", "TCM", "VACCINE", "DISINFECTANT"}


def _filled(value):
    return isinstance(value, str) and value.strip() != ""


def test_every_entry_has_images_and_treatment():
    assert len(CATALOG["entries"]) == 21
    for entry in CATALOG["entries"]:
        treatment = entry["treatment"]
        assert isinstance(entry["images"], list), entry["id"]
        assert treatment["status"] in STATUSES, entry["id"]
        assert _filled(treatment["summary"]), entry["id"]
        if treatment["status"] == "APPROVED_DRUGS":
            assert treatment["drugs"], entry["id"]
        if treatment["status"] in {"NO_APPROVED_DRUG", "NOT_IN_FISH"}:
            assert treatment["drugs"] == [], entry["id"]
        if entry["category"] == "virus":
            assert all(d["type"] in ("VACCINE", "TCM") for d in treatment["drugs"]), entry["id"]


def test_every_drug_is_sourced_and_not_banned():
    guide = CATALOG["drug_guide"]
    assert guide["disclaimer"] == DISCLAIMER
    source_ids = {s["id"] for s in CATALOG["sources"]}
    # 禁用药名称取中文名片段（含别名、分项），逐一不得出现在药名里
    banned_terms = {t for b in guide["banned"] for t in re.findall(r"[一-鿿]{2,}", b["name"])}
    banned_terms -= {"及其盐", "类及其盐"}
    assert len(guide["banned"]) == 21 + 2 and banned_terms  # 公告250号21项 + 明白纸1号停用兽药2组（原文分组）
    for entry in CATALOG["entries"]:
        for drug in entry["treatment"]["drugs"]:
            label = (entry["id"], drug.get("name"))
            for key in ("name", "applies_to", "indication", "dose", "withdrawal"):
                assert _filled(drug[key]), label
            assert drug["type"] in DRUG_TYPES, label
            assert isinstance(drug["prescription"], bool), label
            assert drug["basis"] and set(drug["basis"]) <= source_ids, label
            assert not [t for t in banned_terms if t in drug["name"]], label


def test_every_image_file_exists_with_license():
    pattern = re.compile(r"^[a-z0-9-]{1,64}\.webp$")
    for entry in CATALOG["entries"]:
        for image in entry["images"]:
            for key in ("file", "thumb"):
                assert pattern.match(image[key]), image[key]
                assert (MEDIA / image[key]).is_file(), image[key]
            assert (MEDIA / image["file"]).stat().st_size <= 120_000, image["file"]
            assert _filled(image["credit"]) and _filled(image["license"]), image["file"]
            assert image["source_url"].startswith("https://"), image["file"]
