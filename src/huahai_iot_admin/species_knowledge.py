"""品种病虫害知识：作物（荔枝、龙眼、圣女果、沉香）与罗非鱼资料文件 → 接口形状。

作物药按品种过滤、过滤空了降级为“未查到登记药物”；罗非鱼引用条目的名称、图片、药取病原知识库。
开关关闭时接口不返回剂量类字段（不只是前端隐藏）。资料缺失或损坏时 catalog/build 直接抛出，由调用方降级。
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from .pathogen_guide import DATA
from .pathogen_guide import _catalog as _pathogen_catalog

SPECIES_ORDER: tuple[str, ...] = ("fish", "tilapia", "lychee", "longan", "cherry_tomato", "agarwood")
CROP_KEYS = ("lychee", "longan", "cherry_tomato", "agarwood")
CROP_PATH: Path = DATA / "crop_pest_knowledge.json"
TILAPIA_PATH: Path = DATA / "tilapia_disease_knowledge.json"

# 禁限用清单：RESTRICTED（在蔬菜、瓜果、茶叶、菌类、中草药材上禁用）对三类作物都显示；
# SCOPED 只在 classes 含所选品种的 crop_class 时显示（如毒死蜱、三唑磷只对蔬菜）
RESTRICTED_CROP_CLASSES = frozenset({"FRUIT", "VEGETABLE", "HERBAL"})

# 开关关闭时不返回的字段；作物药始终返回 name/type/registered_crop/target/group_basis
CROP_DETAIL_FIELDS = ("dose", "method", "phi", "max_uses", "notes")
# 罗非鱼药同病原库：保留 withdrawal（受开关控制），始终返回 name/type/prescription/applies_to/indication
TILAPIA_DETAIL_FIELDS = ("dose", "course", "withdrawal", "not_for", "notes")

_TILAPIA_REF_FIELDS = ("name", "latin", "hosts", "signs", "confirmation", "images")
_TILAPIA_OWN_FIELDS = ("id", "name", "latin", "category", "hosts", "signs", "confirmation", "images",
                       "actions")
_TILAPIA_TREATMENT_FIELDS = ("status", "summary", "prevention")

log = logging.getLogger(__name__)

# 按 (路径) → (修改时间, 内容) 缓存；测试改路径后各自独立
_cache: dict[str, tuple[int, dict]] = {}


def _load(path: Path) -> dict:
    # 文件缺失（FileNotFoundError）或 JSON 错（JSONDecodeError）直接抛出
    mtime = path.stat().st_mtime_ns
    cached = _cache.get(str(path))
    if cached is None or cached[0] != mtime:
        cached = (mtime, json.loads(path.read_text(encoding="utf-8")))
        _cache[str(path)] = cached
    return cached[1]


def crop_catalog() -> dict:
    return _load(CROP_PATH)


def tilapia_catalog() -> dict:
    return _load(TILAPIA_PATH)


def species_list() -> list[dict]:
    """约定 C 的 items：按 SPECIES_ORDER；某份资料读不到时跳过它负责的品种并记警告。"""
    items: dict[str, dict] = {}
    try:
        items["fish"] = {"key": "fish", "name": "鱼类通用", "group": "AQUATIC", "source": "PATHOGEN",
                         "count": len(_pathogen_catalog()["entries"])}
    except Exception:
        log.warning("病原知识资料读取失败，品种列表跳过鱼类通用", exc_info=True)
    try:
        items["tilapia"] = {"key": "tilapia", "name": "罗非鱼", "group": "AQUATIC", "source": "SPECIES",
                            "count": len(tilapia_catalog()["entries"])}
    except Exception:
        log.warning("罗非鱼病害资料读取失败，品种列表跳过罗非鱼", exc_info=True)
    try:
        crop = crop_catalog()
        for item in crop["species"]:
            key = item["key"]
            if key not in CROP_KEYS:
                continue
            items[key] = {"key": key, "name": item["name"], "group": "CROP", "source": "SPECIES",
                          "count": sum(key in entry["species"] for entry in crop["entries"])}
    except Exception:
        log.warning("作物病虫害资料读取失败，品种列表跳过作物", exc_info=True)
    return [items[key] for key in SPECIES_ORDER if key in items]


class UnknownSpecies(KeyError):
    """未知品种 key、fish、资料里没有该作物：接口按 404 处理。"""


class CatalogError(Exception):
    """资料读不到或内容出错（出处 id 查不到、缺字段、引用条目或药名不存在等）：接口按 503 处理。

    故意不继承 KeyError，避免资料写错被当成“没有这个品种”。
    """


def build(key: str, detail_enabled: bool) -> dict:
    """未知 key、fish 抛 UnknownSpecies（KeyError 子类）；资料缺失、损坏或组装失败一律抛 CatalogError。"""
    if key != "tilapia" and key not in CROP_KEYS:
        raise UnknownSpecies(key)
    try:
        return _build_tilapia(detail_enabled) if key == "tilapia" else _build_crop(key, detail_enabled)
    except (UnknownSpecies, CatalogError):
        raise
    except Exception as exc:
        raise CatalogError(f"品种知识资料组装失败：{key}") from exc


def _basis_fn(sources: dict[str, dict]):
    def basis(keys):
        return [{"id": k, "title": sources[k]["title"], "locator": sources[k].get("locator")} for k in keys]

    return basis


def _build_crop(key: str, detail_enabled: bool) -> dict:
    content = crop_catalog()
    meta = next((item for item in content["species"] if item["key"] == key), None)
    if meta is None:
        raise UnknownSpecies(key)
    basis = _basis_fn({source["id"]: source for source in content["sources"]})

    def drug(item):
        value = {k: v for k, v in item.items()
                 if k not in ("species", "basis") and (detail_enabled or k not in CROP_DETAIL_FIELDS)}
        value["basis"] = basis(item["basis"])
        return value

    def entry(item):
        value = {k: v for k, v in item.items() if k not in ("species", "treatment", "sources", "quarantine")}
        # 共用条目的配图可标适用品种（如荔枝照片只给荔枝看）；未标的各品种都显示。
        value["images"] = [{k: v for k, v in image.items() if k != "species"}
                           for image in item.get("images", []) if key in image.get("species", [key])]
        if "quarantine" in item:
            value["quarantine"] = {"text": item["quarantine"]["text"],
                                   "basis": basis(item["quarantine"]["basis"])}
        treatment = item["treatment"]
        drugs = [drug(d) for d in treatment["drugs"] if key in d["species"]]
        value["treatment"] = {**treatment, "drugs": drugs, "basis": basis(treatment["basis"])}
        if not drugs and treatment["status"] == "REGISTERED":
            # 共用条目里的药都没登记在当前品种上：降级为未查到登记药物
            value["treatment"]["status"] = "NO_REGISTERED_DRUG"
            value["treatment"]["summary"] = (
                f"未查到登记在{meta['name']}上的药物；以农艺、物理和生物措施为主。")
        value["sources"] = basis(item.get("sources", []))
        return value

    def banned_item(item):
        # 返回 name/scope/basis，range（适用范围原文）有就带上；classes 只用于过滤，不返回
        value = {"name": item["name"], "scope": item["scope"], "basis": basis(item["basis"])}
        if item.get("range"):
            value["range"] = item["range"]
        return value

    guide = content["drug_guide"]
    shown_banned = banned_for(meta["crop_class"], guide.get("banned", []))
    return {
        "species": {"key": key, "name": meta["name"], "latin": meta["latin"], "group": "CROP",
                    "crop_class": meta["crop_class"]},
        "version": content["version"],
        "detail_enabled": bool(detail_enabled),
        "categories": content["categories"],
        "drug_guide": {**guide, "banned": [banned_item(item) for item in shown_banned]},
        "entries": [entry(item) for item in content["entries"] if key in item["species"]],
    }


def banned_for(crop_class: str, banned: list[dict]) -> list[dict]:
    """按作物类别过滤禁限用清单：ALL 全显示；RESTRICTED 三类作物都显示；SCOPED 只在 classes 含该类别时显示。

    出现未知 scope 抛 CatalogError（资料写错不静默漏掉禁用药）。
    """
    shown = []
    for item in banned:
        scope = item["scope"]
        if scope == "ALL":
            applies = True
        elif scope == "RESTRICTED":
            applies = crop_class in RESTRICTED_CROP_CLASSES
        elif scope == "SCOPED":
            applies = crop_class in item["classes"]
        else:
            raise CatalogError(f"禁限用清单范围未知：{scope}")
        if applies:
            shown.append(item)
    return shown


def _build_tilapia(detail_enabled: bool) -> dict:
    # 照 koi_disease_guide.build：区别是保留 withdrawal（受开关控制）、tilapia_note、无 koi_warning/koi_note
    content, pathogens = tilapia_catalog(), _pathogen_catalog()
    basis = _basis_fn({**{s["id"]: s for s in pathogens["sources"]},
                       **{s["id"]: s for s in content["sources"]}})
    pathogen_entries = {entry["id"]: entry for entry in pathogens["entries"]}

    def drug(item):
        value = {k: item[k] for k in item if detail_enabled or k not in TILAPIA_DETAIL_FIELDS}
        value["basis"] = basis(item["basis"])
        return value

    def entry(item):
        treatment = item["treatment"]
        if "ref" in item:
            source = pathogen_entries[item["ref"]]
            rows = {row["name"]: row for row in source["treatment"]["drugs"]}
            value = {"id": item["id"], **{k: source[k] for k in _TILAPIA_REF_FIELDS},
                     "category": item["category"], "actions": item["actions"]}
            drugs = [drug(rows[listed["name"]]) for listed in item["drugs"]]
        else:
            value = {k: item[k] for k in _TILAPIA_OWN_FIELDS}
            drugs = [drug(row) for row in treatment["drugs"]]
        if "tilapia_note" in item:
            value["tilapia_note"] = item["tilapia_note"]
        if "reportable" in item:
            reportable = item["reportable"]
            value["reportable"] = {"text": reportable["text"], "basis": basis(reportable["basis"])}
        value["treatment"] = {**{k: treatment[k] for k in _TILAPIA_TREATMENT_FIELDS},
                              "basis": basis(treatment["basis"]), "drugs": drugs}
        return value

    guide = pathogens["drug_guide"]
    return {
        "species": {"key": "tilapia", "name": "罗非鱼", "group": "AQUATIC"},
        "version": content["version"],
        "detail_enabled": bool(detail_enabled),
        "categories": content["categories"],
        "drug_guide": {**guide, "banned": [{**item, "basis": basis(item["basis"])}
                                           for item in guide.get("banned", [])]},
        "entries": [entry(item) for item in content["entries"]],
    }


def media_names() -> set[str]:
    """作物条目和罗非鱼自写条目登记的图片名；两份资料各自读，一份坏了只记警告，不影响另一份。"""
    names: set[str] = set()
    files = (("作物病虫害", crop_catalog, False), ("罗非鱼病害", tilapia_catalog, True))
    for label, loader, skip_ref in files:
        try:
            entries = loader()["entries"]
        except Exception:
            log.warning("%s资料读取失败，图片放行跳过该资料", label, exc_info=True)
            continue
        names |= {image[k] for entry in entries if not (skip_ref and "ref" in entry)
                  for image in entry.get("images", []) for k in ("file", "thumb") if image.get(k)}
    return names
