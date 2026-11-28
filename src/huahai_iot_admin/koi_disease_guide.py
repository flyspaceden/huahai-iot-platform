"""锦鲤病害知识库资料文件读取：按文件修改时间缓存，引用条目的名称取病原知识库。"""
from __future__ import annotations

import json

from .pathogen_guide import DATA, _catalog as _pathogen_catalog

CATALOG_PATH = DATA / "koi_disease_knowledge.json"

_cache: tuple[int, dict] | None = None


def catalog() -> dict:
    # 文件缺失（FileNotFoundError）或 JSON 错（JSONDecodeError）直接抛出，由调用方决定降级
    global _cache
    mtime = CATALOG_PATH.stat().st_mtime_ns
    if _cache is None or _cache[0] != mtime:
        _cache = (mtime, json.loads(CATALOG_PATH.read_text(encoding="utf-8")))
    return _cache[1]


def entry_names() -> dict[str, str]:
    pathogens = {entry["id"]: entry["name"] for entry in _pathogen_catalog()["entries"]}
    return {entry["id"]: pathogens[entry["ref"]] if "ref" in entry else entry["name"]
            for entry in catalog()["entries"]}


def media_names() -> set[str]:
    return {image[key] for entry in catalog()["entries"] if "ref" not in entry
            for image in entry.get("images", []) for key in ("file", "thumb") if image.get(key)}


# 每味药始终去掉 withdrawal（锦鲤为观赏鱼不列休药期）；开关关闭时再去掉剂量类字段
_ALWAYS_HIDDEN = ("withdrawal",)
_DETAIL_FIELDS = ("dose", "course", "not_for", "notes")
_REF_FIELDS = ("name", "latin", "hosts", "signs", "confirmation", "images")
_OWN_FIELDS = ("id", "name", "latin", "category", "hosts", "signs", "confirmation", "images", "actions")
_TREATMENT_FIELDS = ("status", "summary", "prevention")


def build(detail_enabled: bool) -> dict:
    content, pathogens = catalog(), _pathogen_catalog()
    # basis id 先在锦鲤 sources 里找，再到病原 sources 里找
    sources = {**{s["id"]: s for s in pathogens["sources"]}, **{s["id"]: s for s in content["sources"]}}
    pathogen_entries = {entry["id"]: entry for entry in pathogens["entries"]}

    def basis(keys):
        return [{"id": key, "title": sources[key]["title"], "locator": sources[key].get("locator")}
                for key in keys]

    def drug(item, koi_warning=None):
        value = {key: item[key] for key in item
                 if key not in _ALWAYS_HIDDEN and (detail_enabled or key not in _DETAIL_FIELDS)}
        value["basis"] = basis(item["basis"])
        if koi_warning:
            value["koi_warning"] = koi_warning
        return value

    def entry(item):
        treatment = item["treatment"]
        if "ref" in item:
            source = pathogen_entries[item["ref"]]
            rows = {row["name"]: row for row in source["treatment"]["drugs"]}
            value = {"id": item["id"], **{key: source[key] for key in _REF_FIELDS},
                     "category": item["category"], "actions": item["actions"]}
            drugs = [drug(rows[listed["name"]], listed.get("koi_warning")) for listed in item["drugs"]]
        else:
            value = {key: item[key] for key in _OWN_FIELDS}
            drugs = [drug(row) for row in treatment["drugs"]]
        if "koi_note" in item:
            value["koi_note"] = item["koi_note"]
        if "reportable" in item:
            reportable = item["reportable"]
            value["reportable"] = {"text": reportable["text"], "basis": basis(reportable["basis"])}
        value["treatment"] = {**{key: treatment[key] for key in _TREATMENT_FIELDS},
                              "basis": basis(treatment["basis"]), "drugs": drugs}
        return value

    guide = pathogens["drug_guide"]
    return {
        "version": content["version"],
        "detail_enabled": bool(detail_enabled),
        "categories": content["categories"],
        "drug_guide": {**guide,
                       "banned": [{**item, "basis": basis(item["basis"])}
                                  for item in guide.get("banned", [])],
                       "koi_note": content["drug_note"]},
        "entries": [entry(item) for item in content["entries"]],
    }
