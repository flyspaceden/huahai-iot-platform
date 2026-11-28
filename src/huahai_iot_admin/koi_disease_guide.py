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
