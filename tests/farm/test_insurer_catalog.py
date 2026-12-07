"""保险查看授权的九类数据与四套权限包（只测规范化规则）。"""

import pytest

from huahai_iot_farm.insurer_catalog import CATEGORIES, CATEGORY_CODES, PRESETS, normalize_categories


def test_normalize_adds_profile_orders_and_rejects_unknown():
    assert normalize_categories(["WEATHER", "READINGS", "READINGS"]) == ["PROFILE", "READINGS", "WEATHER"]
    assert normalize_categories([]) == ["PROFILE"]
    for bad in (["FOO"], "PROFILE", None, [1]):
        with pytest.raises(ValueError):
            normalize_categories(bad)
    presets = {preset["code"]: preset["categories"] for preset in PRESETS}
    assert presets["BASIC"] == ["PROFILE", "READINGS", "DEVICES", "WEATHER"]
    assert set(presets["ALL"]) == CATEGORY_CODES and len(CATEGORY_CODES) == 9


def test_documents_hint_mentions_ai_reports():
    documents = next(item for item in CATEGORIES if item["code"] == "DOCUMENTS")
    assert documents["label"] == "报告和检测资料"
    assert "AI 分析报告" in documents["hint"]
