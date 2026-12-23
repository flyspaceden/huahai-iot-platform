"""锦鲤通道第 6 步：鱼池看板的纯函数（build_items / build_notices）。"""

import math
from datetime import UTC, datetime, timedelta

import pytest

from huahai_iot_farm.koi_board import (
    OVERVIEW_IOT_MAX_CODES,
    PROBE_CODES,
    _natural_key,
    build_items,
    build_notices,
)
from huahai_iot_farm.koi_indicators import INDICATORS

NOW = datetime(2026, 11, 25, 6, 0, tzinfo=UTC)


def reading(value, age=60, display=600, gw="g1", ch="c1"):
    """造一条探头读数：age 秒前采到，上报周期 display 秒。"""
    return {
        "value": value,
        "observed_at": NOW - timedelta(seconds=age),
        "freshness_seconds": age,
        "display_seconds": display,
        "gateway_id": gw,
        "channel_id": ch,
    }


def by(items, key):
    return next(i for i in items if i["key"] == key)


def test_all_eighteen_indicators_always_present():
    items = build_items({}, {}, {}, NOW)
    assert [i["key"] for i in items] == list(INDICATORS)
    assert by(items, "do")["state"] == "NOT_CONNECTED"
    assert by(items, "kh")["state"] == "NOT_MEASURED"
    assert by(items, "nh3")["state"] == "MISSING_INPUT" and "氨氮" in by(items, "nh3")["state_text"]
    assert by(items, "nh3")["state_text"] == "缺少氨氮、pH、水温数据"
    assert by(items, "ph_swing")["state_text"] == "数据不足 12 小时"
    for item in items:
        assert item["level"] is None and item["value"] is None
        assert set(item) >= {"key", "name", "unit", "group", "kind", "state", "state_text", "level", "value",
                             "value_text", "source", "observed_at", "manual_allowed", "channel"}


def test_stale_probe_has_no_level_and_blocks_derived():
    probe = {41201: [reading(24)], 41202: [reading(7.4)], 41207: [reading(0.02, age=7200, display=900)]}
    items = build_items(probe, {}, {}, NOW)
    assert by(items, "tan")["state"] == "STALE" and by(items, "tan")["level"] is None
    assert by(items, "tan")["state_text"] == "数据已停更"
    assert by(items, "nh3")["state"] == "MISSING_INPUT"
    assert by(items, "nh3")["state_text"] == "缺少氨氮数据"


def test_stale_threshold_is_at_least_half_an_hour():
    # 上报周期 30 秒：3 倍只有 90 秒，按 1800 秒算；1800 秒整不算停更
    assert by(build_items({41206: [reading(7, age=1800, display=30)]}, {}, {}, NOW), "do")["state"] == "OK"
    assert by(build_items({41206: [reading(7, age=1801, display=30)]}, {}, {}, NOW), "do")["state"] == "STALE"
    # 上报周期 1 小时：3 小时内不算停更
    assert by(build_items({41206: [reading(7, age=10000, display=3600)]}, {}, {}, NOW), "do")["state"] == "OK"


def test_abnormal_value():
    items = build_items({41207: [reading(-0.104)]}, {}, {}, NOW)
    assert by(items, "tan")["state"] == "ABNORMAL" and by(items, "tan")["level"] is None
    assert by(items, "tan")["state_text"] == "读数异常"
    nan = by(build_items({41206: [reading(math.nan)]}, {}, {}, NOW), "do")
    # 解析不了的读数：读数异常、不给数值（NaN 不能进 JSON）
    assert nan["state"] == "ABNORMAL" and nan["value"] is None and nan["value_text"] is None


def test_two_probes_takes_latest():
    probe = {41206: [reading(5.5, age=600, ch="old"), reading(6.8, age=60, ch="new")]}
    item = by(build_items(probe, {}, {}, NOW), "do")
    assert item["value"] == 6.8 and item["channel"]["channel_id"] == "new"
    assert item["source"] == "PROBE" and item["level"] == "OK" and item["value_text"] == "6.8"


def test_manual_fills_in_when_no_probe():
    item = by(build_items({}, {"nitrite": {"value": 0.03, "measured_at": NOW}}, {}, NOW), "nitrite")
    assert item["source"] == "MANUAL" and item["level"] == "GREAT"
    assert item["state"] == "OK" and item["channel"] is None and item["observed_at"] == NOW


def test_probe_wins_over_manual():
    item = by(build_items({41208: [reading(0.2)]}, {"nitrite": {"value": 0.03, "measured_at": NOW}}, {}, NOW), "nitrite")
    assert item["source"] == "PROBE" and item["level"] == "WARN"


def test_manual_only_indicator():
    item = by(build_items({}, {"kh": {"value": 40, "measured_at": NOW}}, {}, NOW), "kh")
    assert item["source"] == "MANUAL" and item["state"] == "OK" and item["level"] == "DANGER"


def test_low_temperature_notice():
    assert any(n["key"] == "temp" and "少喂" in n["text"] for n in build_notices(build_items({41201: [reading(9)]}, {}, {}, NOW)))
    assert not any(n["key"] == "temp" for n in build_notices(build_items({41201: [reading(20)]}, {}, {}, NOW)))
    # 低温提示的级别跟随水温格子的级别
    notices = build_notices(build_items({41201: [reading(9)]}, {}, {}, NOW))
    cold = next(n for n in notices if n["key"] == "temp")
    assert cold == {"key": "temp", "level": "WARN", "text": "低温期，少喂或停喂。"}
    # 停更的水温不给低温提示
    stale = build_items({41201: [reading(9, age=7200, display=300)]}, {}, {}, NOW)
    assert not any(n["key"] == "temp" for n in build_notices(stale))


def test_derived_ok():
    probe = {41201: [reading(25)], 41202: [reading(8.5)], 41207: [reading(1.0)]}
    item = by(build_items(probe, {}, {"ph": [8.1, 8.5, 8.8] * 20}, NOW), "nh3")
    assert item["level"] == "DANGER" and item["value"] == pytest.approx(0.1525, rel=0.02)
    assert item["source"] == "DERIVED" and item["state"] == "OK"


def test_derived_needs_probe_source():
    # 氨氮只有手工数：非离子氨不算
    probe = {41201: [reading(25)], 41202: [reading(8.5)]}
    item = by(build_items(probe, {"tan": {"value": 1.0, "measured_at": NOW}}, {}, NOW), "nh3")
    assert item["state"] == "MISSING_INPUT" and item["state_text"] == "缺少氨氮数据"


def test_swings_and_their_notices():
    items = build_items({}, {}, {"ph": [7.6, 8.6, 99, 8.0], "temp": [20, 24.5, -40, 22]}, NOW)
    # 超出合理范围的点（pH 99、水温 -40）先剔除
    assert by(items, "ph_swing")["value"] == pytest.approx(1.0) and by(items, "ph_swing")["level"] == "WARN"
    assert by(items, "temp_swing")["value"] == pytest.approx(4.5)
    assert by(items, "temp_swing")["level"] == "WARN"
    notices = {n["key"]: n for n in build_notices(items)}
    assert notices["ph_swing"]["text"] == "pH 一天内波动 1，偏大。通常是碱度（KH）偏低，建议测一次 KH。"
    assert notices["temp_swing"]["text"] == "水温一天内变化 4.5℃，偏大，注意保温或遮阳。"
    # 剔除后不足 2 个点：按数据不足
    assert by(build_items({}, {}, {"ph": [8.0, 99]}, NOW), "ph_swing")["state"] == "MISSING_INPUT"


def test_manual_notices():
    manual = {k: {"value": v, "measured_at": NOW} for k, v in {"kh": 40, "gh": 400, "chlorine": 0.1}.items()}
    notices = build_notices(build_items({}, manual, {}, NOW))
    assert notices == [
        {"key": "kh", "level": "DANGER", "text": "KH 40 mg/L，偏离建议范围，pH 可能不稳。"},
        {"key": "gh", "level": "WARN", "text": "GH 400 mg/L，偏离建议范围。"},
        {"key": "chlorine", "level": "DANGER", "text": "检出余氯，请立即除氯。"},
    ]
    # 正常范围内的手工数不提示
    assert build_notices(build_items({}, {"kh": {"value": 120, "measured_at": NOW}}, {}, NOW)) == []


def test_nh3_notice():
    probe = {41201: [reading(25)], 41202: [reading(8.5)], 41207: [reading(1.0)]}
    notice = next(n for n in build_notices(build_items(probe, {}, {}, NOW)) if n["key"] == "nh3")
    text = "非离子氨 0.152 mg/L，偏高，建议减少投喂并换水。"
    assert notice == {"key": "nh3", "level": "DANGER", "text": text}


def test_unrated_indicators_show_value_without_level():
    item = by(build_items({41204: [reading(850)]}, {}, {}, NOW), "ec")
    assert item["state"] == "OK" and item["level"] is None and item["value"] == 850


def test_probe_codes_within_overview_iot_cap():
    """farm.overview_iot 一次最多 12 个指标码：多于 12 个时整次查询失败，看板探头格子全部“未接入”。"""
    assert OVERVIEW_IOT_MAX_CODES == 12
    assert len(PROBE_CODES) <= OVERVIEW_IOT_MAX_CODES


def test_pool_names_sort_by_number_inside():
    names = ["10号塘", "2号塘", "1号塘", "东池", "1号塘B", None, "池²", "１２号"]
    expected = [None, "1号塘", "1号塘B", "2号塘", "10号塘", "１２号", "东池", "池²"]
    assert sorted(names, key=_natural_key) == expected
    groups = ["十组", "二组", "一组", "二十一组", "十二组"]
    assert sorted(groups, key=_natural_key) == ["一组", "二组", "十组", "十二组", "二十一组"]
