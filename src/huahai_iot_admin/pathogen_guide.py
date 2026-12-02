"""病原知识目录 → 接口形状：图片只给文件名，用药按开关裁掉剂量类字段，图片文件名按目录白名单校验。"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path

DATA = Path(__file__).parent / "data"
CATALOG_PATH = DATA / "pathogen_knowledge.json"
MEDIA_DIR = DATA / "pathogen_media"
# 开关关闭时接口不返回这五个字段（不只是前端隐藏）；indication（适应证原文）始终返回
DETAIL_FIELDS = ("dose", "course", "withdrawal", "not_for", "notes")
ENTRY_FIELDS = ("id", "name", "latin", "category", "hosts", "signs", "confirmation", "images")
_MEDIA_NAME = re.compile(r"[a-z0-9-]{1,64}\.webp")
log = logging.getLogger(__name__)


_cache: tuple[int, dict] | None = None


def _catalog() -> dict:
    # 按文件修改时间缓存解析结果：目录更新后自动重读，图片请求不必每次重新解析
    global _cache
    mtime = CATALOG_PATH.stat().st_mtime_ns
    if _cache is None or _cache[0] != mtime:
        _cache = (mtime, json.loads(CATALOG_PATH.read_text(encoding="utf-8")))
    return _cache[1]


def build(detail_enabled: bool) -> dict:
    content = _catalog()
    sources = {source["id"]: source for source in content["sources"]}

    def basis(keys):
        return [{"id": key, "title": sources[key]["title"], "locator": sources[key].get("locator")} for key in keys]

    def drug(item):
        value = {key: item[key] for key in item if detail_enabled or key not in DETAIL_FIELDS}
        return {**value, "basis": basis(item["basis"])}

    def entry(item):
        treatment = item["treatment"]
        return {
            **{key: item[key] for key in ENTRY_FIELDS},
            "treatment": {**treatment, "drugs": [drug(d) for d in treatment["drugs"]],
                          "basis": basis(treatment["basis"])},
        }

    return {
        "version": content["version"],
        "detail_enabled": bool(detail_enabled),
        "drug_guide": {**content["drug_guide"],
                       "banned": [{**item, "basis": basis(item["basis"])}
                                  for item in content["drug_guide"].get("banned", [])]},
        "categories": content["categories"],
        "entries": [entry(item) for item in content["entries"]],
    }


def media_path(filename: str) -> Path | None:
    if not isinstance(filename, str) or not _MEDIA_NAME.fullmatch(filename):
        return None
    listed = {name for entry in _catalog()["entries"] for image in entry.get("images", [])
              for name in (image.get("file"), image.get("thumb"))}
    try:
        # 锦鲤病害资料登记的图片也放行；延迟导入避免循环导入，资料读不到时只用病原名单
        from .koi_disease_guide import media_names

        listed |= media_names()
    except Exception:
        # 锦鲤资料任何异常都不能拖垮病原图片：记一条警告，只用病原名单
        log.warning("锦鲤病害资料读取失败，图片放行只用病原名单", exc_info=True)
    try:
        # 品种（作物、罗非鱼）资料登记的图片也放行；与锦鲤各自独立，一份坏了不影响另一份
        from .species_knowledge import media_names as species_media_names

        listed |= species_media_names()
    except Exception:
        log.warning("品种知识资料读取失败，图片放行不含品种图片", exc_info=True)
    if filename not in listed:
        return None
    path = MEDIA_DIR / filename
    return path if path.is_file() else None
