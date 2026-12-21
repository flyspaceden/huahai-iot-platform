"""AI 看照片：问法内容、模型原话到结论的校验、要不要复核和抽查。"""

import json
from hashlib import sha256
from uuid import uuid4

import pytest

from huahai_iot_farm import camera_ai_prompt as p
from huahai_iot_farm import kb_recognition_knowledge as kb

NONE = {"程度": "没有", "位置": ""}
DISEASE = "litchi-downy-blight"


@pytest.fixture(scope="module")
def snap():
    return kb.snapshot("longan")


def _answer(**changes) -> dict:
    return {"照片能用": True, "不能用的原因": "", "物候期": "青果", "花量": "", "挂果": "中",
            "大面积落叶": NONE, "枯梢": NONE, "落果": NONE, "风害": NONE,
            "可能的病害": [], "说明": "一句话", **changes}


def _raw(**changes) -> str:
    return json.dumps(_answer(**changes), ensure_ascii=False)


def test_prompt_has_crop_purpose_month_and_entries(snap):
    text = p.build_prompt(snap, crop_name="龙眼", purpose="TREE", month=4)
    assert "作物：龙眼。" in text and "特写" in text and "拍摄月份：4月" in text
    assert all(c.entry_id in text for c in snap.entries)
    for placeholder in ("{作物名}", "{全景", "{月}", "{清单}"):
        assert placeholder not in text


@pytest.mark.parametrize("fence", ["%s", "```json\n%s\n```"])
def test_validate_maps_words_to_codes(snap, fence):
    raw = fence % _raw(大面积落叶={"程度": "疑似", "位置": "左下角"}, 可能的病害=[DISEASE])
    none = {"level": "NONE", "where": ""}
    assert p.validate(raw, snap) == {
        "usable": True, "unusable_reason": None, "phenology": "GREEN_FRUIT",
        "flower": None, "fruit": "MEDIUM",
        "leaf_drop": {"level": "SUSPECTED", "where": "左下角"}, "dieback": none,
        "fruit_drop": none, "wind_damage": none,
        "diseases": [{"entry_id": DISEASE, "name": "霜疫霉病"}], "summary": "一句话"}


def test_unusable_clears_everything(snap):
    result = p.validate(_raw(照片能用=False, 不能用的原因="逆光", 可能的病害=[DISEASE]), snap)
    assert result == {
        "usable": False, "unusable_reason": "BACKLIGHT", "phenology": None, "flower": None, "fruit": None,
        "leaf_drop": None, "dieback": None, "fruit_drop": None, "wind_damage": None,
        "diseases": [], "summary": None}


def test_flower_only_in_bloom(snap):
    assert p.validate(_raw(物候期="青果", 花量="多"), snap)["flower"] is None
    assert p.validate(_raw(物候期="盛花", 花量="多"), snap)["flower"] == "MANY"


@pytest.mark.parametrize("raw", [
    "看不清楚",
    "[]",
    _raw(物候期="开花了"),
    json.dumps({k: v for k, v in _answer().items() if k != "枯梢"}, ensure_ascii=False),
    _raw(可能的病害=["made-up"]),
    _raw(可能的病害=[DISEASE] * 4),
], ids=["not_json", "array", "unknown_word", "missing_item", "unknown_disease", "four_diseases"])
def test_invalid_results(snap, raw):
    with pytest.raises(kb.InvalidResult):
        p.validate(raw, snap)


def test_long_or_drug_text(snap):
    assert p.validate(_raw(说明="叶" * 80), snap)["summary"] == "叶" * 60
    assert p.validate(_raw(说明="建议喷施"), snap)["summary"] == ""
    assert p.validate(_raw(说明="约30%的叶子发黄"), snap)["summary"] == ""


@pytest.mark.parametrize("text", [
    "建议打药", "可喷 施多菌灵", "用波尔多液", "甲霜灵对水喷洒", "建议用咪鲜胺",
])
def test_orchard_drug_words_are_cleared(snap, text):
    """这几种说法拍照识别的药名检查认不出来，这里要单独拦。"""
    result = p.validate(_raw(说明=text, 枯梢={"程度": "疑似", "位置": text}), snap)
    assert (result["summary"], result["dieback"]) == ("", {"level": "SUSPECTED", "where": ""})


def test_plain_description_is_kept(snap):
    text = "右上角两棵树的枝梢干枯，树下有成批落果，果皮发褐"
    assert p.validate(_raw(说明=text), snap)["summary"] == text


def test_prompt_text_change_needs_new_version():
    """结论里只存问法版本号：改了字不升版本，以后就说不清当时是怎么问的。"""
    digest = sha256((p._PROMPT_HEAD + p._PROMPT_TAIL).encode()).hexdigest()
    assert (p.PROMPT_VERSION, digest) == (
        "camera-ai-v1", "1d1473ff7072bdf95ecd0e72522a4a1199d30f489f5aa4fdf6a4b66af5809ada")


@pytest.mark.parametrize("changes, expected", [
    ({}, False),
    ({"枯梢": {"程度": "疑似", "位置": "树顶"}}, True),
    ({"可能的病害": [DISEASE]}, True),
    ({"照片能用": False, "不能用的原因": "起雾"}, True),
])
def test_needs_review(snap, changes, expected):
    assert p.needs_review(p.validate(_raw(**changes), snap)) is expected


def test_spot_check_about_five_percent():
    ids = [uuid4() for _ in range(20000)]
    picked = [p.spot_check(i) for i in ids]
    assert 0.04 <= sum(picked) / len(ids) <= 0.06
    assert picked == [p.spot_check(i) for i in ids]
