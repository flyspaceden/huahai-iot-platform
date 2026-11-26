import math

import pytest

from huahai_iot_farm import koi_indicators as k


@pytest.mark.parametrize("key,value,level", [
    ("temp", 24.1, "GREAT"), ("temp", 25, "GREAT"), ("temp", 25.1, "OK"), ("temp", 28, "OK"),
    ("temp", 30, "WARN"), ("temp", 30.1, "DANGER"), ("temp", 4, "WARN"), ("temp", 3.9, "DANGER"),
    ("do", 8, "GREAT"), ("do", 6, "OK"), ("do", 5, "WARN"), ("do", 4.99, "DANGER"),
    ("ph", 7.0, "GREAT"), ("ph", 6.8, "OK"), ("ph", 8.6, "WARN"),
    ("ph", 9.01, "DANGER"), ("ph", 6.49, "DANGER"),
    ("tan", 0.02, "GREAT"), ("tan", 0.25, "WARN"), ("tan", 0.26, "DANGER"),
    ("nitrite", 0.03, "GREAT"), ("nitrite", 0.3, "DANGER"),
    ("nitrate", 18, "GREAT"), ("nitrate", 81, "DANGER"),
    ("orp", 342, "GREAT"), ("orp", 199, "DANGER"), ("orp", 501, "DANGER"), ("orp", 460, "WARN"),
    ("salinity", 620, "GREAT"), ("salinity", 3000, "WARN"), ("salinity", 5001, "DANGER"),
    ("nh3", 0.001, "GREAT"), ("nh3", 0.06, "DANGER"),
    ("ph_swing", 0.7, "WARN"), ("temp_swing", 1.8, "GREAT"),
    ("kh", 120, "GREAT"), ("kh", 49, "DANGER"), ("kh", 260, "WARN"),
    ("gh", 40, "WARN"), ("gh", 500, "WARN"),
    ("chlorine", 0, "GREAT"), ("chlorine", 0.01, "DANGER"),
])
def test_rate(key, value, level):
    assert k.rate(key, value) == level


def test_unrated_and_abnormal():
    assert k.rate("ec", 410) is None and k.rate("tds", 205) is None
    assert k.rate("tan", -0.104) is None          # 负数：读数异常，不评级
    assert k.rate("ph", 15) is None


@pytest.mark.parametrize("key", ["do", "gh", "chlorine", "temp"])
@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_non_finite_not_rated(key, value):
    assert k.rate(key, value) is None


def test_catalog_shape():
    assert list(k.INDICATORS)[:5] == ["temp", "do", "ph", "tan", "nitrite"]
    assert len(k.INDICATORS) == 18
    manual = {i.key for i in k.INDICATORS.values() if i.manual_allowed}
    assert manual == {"tan", "nitrite", "nitrate", "kh", "gh", "chlorine"}
    assert k.danger_line("do") == (5, None) and k.danger_line("orp") == (200, 500)


def test_texts_complete():
    from huahai_iot_farm.koi_texts import FORBIDDEN_TERMS, TEXTS
    for key in k.INDICATORS:
        for part in ("intro", "effect", "action"):
            text = TEXTS[key][part]
            assert 10 <= len(text) <= 200
            assert not any(term in text for term in FORBIDDEN_TERMS)
