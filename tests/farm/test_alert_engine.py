"""新评价器纯状态机：不连数据库，逐条喂读数验证开启 / 升级 / 恢复 / 抖动 / 不可信 / 断数。"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from huahai_iot_farm import alert_engine as e
from huahai_iot_farm import soil_alert_rules

T0 = datetime(2026, 11, 18, 2, 0, tzinfo=UTC)
# 溶氧默认：预警 <4，严重 <3，持续 5 分钟（恢复需 2.5 分钟）。
OXYGEN = {
    "metric_code": 41206,
    "warn_low": Decimal("4"),
    "warn_high": None,
    "crit_low": Decimal("3"),
    "crit_high": None,
    "sustain_minutes": 5,
}
TEMP = {
    "metric_code": 41201,
    "warn_low": Decimal("15"),
    "warn_high": Decimal("32"),
    "crit_low": Decimal("12"),
    "crit_high": Decimal("34"),
    "sustain_minutes": 15,
}


def reading(minute, value, *, quality="GOOD", resolution="RESOLVED", calibration="VERIFIED"):
    return {
        "metric_code": 41206,
        "value_text": str(value),
        "observed_at": (T0 + timedelta(minutes=minute)).isoformat(),
        "quality": quality,
        "calibration_state": calibration,
        "source_type": "DEVICE",
        "collection_provenance": {"resolution_state": resolution},
    }


def feed(item, series, state=None):
    """series: [(分钟, 值)]；评价时刻 = 读数时刻 + 10 秒。返回最终状态与按分钟的动作。"""
    log = []
    for minute, value in series:
        r = value if isinstance(value, dict) else reading(minute, value)
        state, actions = e.step(item, state, r, T0 + timedelta(minutes=minute, seconds=10))
        log.extend((minute, a) for a in actions)
    return state, log


def kinds(log, kind):
    return [(m, a) for m, a in log if a[0] == kind]


# ---- level_of / threshold_text ----


def test_level_of_uses_strict_lines_on_both_sides():
    assert e.level_of(OXYGEN, Decimal("4")) == "NORMAL"
    assert e.level_of(OXYGEN, Decimal("3.99")) == "WARNING"
    assert e.level_of(OXYGEN, Decimal("3")) == "WARNING"
    assert e.level_of(OXYGEN, Decimal("2.99")) == "CRITICAL"
    assert e.level_of(TEMP, Decimal("33")) == "WARNING"
    assert e.level_of(TEMP, Decimal("34.5")) == "CRITICAL"
    assert e.level_of(TEMP, Decimal("11")) == "CRITICAL"
    assert e.level_of(TEMP, Decimal("20")) == "NORMAL"
    # 只有严重线、没有同侧预警线：越线直接算严重。
    only_crit = {**OXYGEN, "warn_low": None, "warn_high": Decimal("9")}
    assert e.level_of(only_crit, Decimal("2")) == "CRITICAL"


def test_threshold_text_chinese_and_trimmed_numbers():
    assert e.threshold_text(OXYGEN, "CRITICAL", "mg/L") == "低于 3 mg/L"
    assert e.threshold_text(OXYGEN, "WARNING", "mg/L") == "低于 4 mg/L"
    assert e.threshold_text(TEMP, "WARNING", "℃", value=Decimal("33")) == "高于 32 ℃"
    assert e.threshold_text(TEMP, "CRITICAL", "℃", value=Decimal("11")) == "低于 12 ℃"
    assert e.threshold_text(TEMP, "WARNING", "℃") == "低于 15 或高于 32 ℃"
    ph = {"warn_low": Decimal("6.50"), "warn_high": Decimal("9.0"), "crit_low": None, "crit_high": None}
    assert e.threshold_text(ph, "WARNING", "", value=Decimal("6")) == "低于 6.5"
    assert e.threshold_text(ph, "WARNING", "—", value=Decimal("9.2")) == "高于 9"
    ammonia = {"warn_low": None, "warn_high": Decimal("0.5"), "crit_low": None, "crit_high": Decimal("1.0")}
    assert e.threshold_text(ammonia, "CRITICAL", "mg/L") == "高于 1 mg/L"


def test_recovery_window_half_sustain_at_least_two_minutes():
    assert e.recovery_window({"sustain_minutes": 5}) == timedelta(minutes=2.5)
    assert e.recovery_window({"sustain_minutes": 1}) == timedelta(minutes=2)
    assert e.recovery_window({"sustain_minutes": 30}) == timedelta(minutes=15)


def test_trust_and_calibration_note():
    assert e.is_trusted(reading(0, 3))
    assert not e.is_trusted(reading(0, 3, quality="SUSPECT"))
    assert not e.is_trusted(reading(0, 3, resolution="PENDING"))
    assert not e.is_trusted({**reading(0, 3), "collection_provenance": None})
    assert e.reading_notes(reading(0, 3)) == []
    assert e.reading_notes(reading(0, 3, calibration="AUTO_CHECKED")) == []
    assert e.reading_notes(reading(0, 3, calibration="UNVERIFIED")) == ["探头未校准"]
    assert e.reading_notes(reading(0, 3, calibration=None)) == ["探头未校准"]


# ---- step：计划要求的 7 个场景 ----


def test_open_after_sustain():
    state, log = feed(OXYGEN, [(m, "3.5") for m in range(5)])
    assert log == []  # 持续 4 分钟不开
    state, log = feed(OXYGEN, [(5, "3.5")], state)
    assert log == [(5, ("OPEN", "WARNING"))]
    assert state["active"] == "WARNING"


def test_escalate_in_place():
    state, log = feed(OXYGEN, [(m, "3.5") for m in range(6)])
    assert kinds(log, "OPEN") == [(5, ("OPEN", "WARNING"))]
    # 严重同样需持续 5 分钟：6..10 低于 3 → 第 11 分钟（持续满 5 分钟）升级，不另开。
    state, log = feed(OXYGEN, [(m, "2.8") for m in range(6, 11)], state)
    assert log == []
    state, log = feed(OXYGEN, [(11, "2.8")], state)
    assert log == [(11, ("ESCALATE", "CRITICAL"))]
    assert state["active"] == "CRITICAL"
    state, log = feed(OXYGEN, [(m, "2.5") for m in range(12, 20)], state)
    assert log == []


def test_open_directly_critical_when_critical_sustained():
    state, log = feed(OXYGEN, [(m, "2.5") for m in range(6)])
    assert log == [(5, ("OPEN", "CRITICAL"))]


def test_mixed_run_opens_warning_then_escalates_from_critical_start():
    # 0..2 预警，3.. 严重：越线满 5 分钟（第 5 分钟）开预警；严重从第 3 分钟起算，第 8 分钟升级。
    state, log = feed(OXYGEN, [(0, "3.5"), (1, "3.5"), (2, "3.5")] + [(m, "2.8") for m in range(3, 9)])
    assert log == [(5, ("OPEN", "WARNING")), (8, ("ESCALATE", "CRITICAL"))]


def test_no_downgrade_on_partial_recovery():
    state, log = feed(OXYGEN, [(m, "2.8") for m in range(6)])
    assert state["active"] == "CRITICAL"
    state, log = feed(OXYGEN, [(m, "3.5") for m in range(6, 30)], state)
    assert log == [] and state["active"] == "CRITICAL"


def test_recover_needs_half_sustain():
    state, _ = feed(OXYGEN, [(m, "3.5") for m in range(6)])
    # 恢复需持续 2.5 分钟：6、7、8 分钟正常仍进行中，第 9 分钟（6 起满 3 分钟）恢复。
    state, log = feed(OXYGEN, [(6, "5"), (7, "5"), (8, "5")], state)
    assert log == []
    state, log = feed(OXYGEN, [(9, "5")], state)
    assert log == [(9, ("RECOVER", ""))]
    assert state["active"] is None
    # 恢复后再越线是新的一件事，重新计时。
    state, log = feed(OXYGEN, [(m, "3.5") for m in range(10, 16)], state)
    assert log == [(15, ("OPEN", "WARNING"))]


def test_recover_minimum_two_minutes_for_short_sustain():
    item = {**OXYGEN, "sustain_minutes": 1}
    state, log = feed(item, [(0, "3.5"), (1, "3.5")])
    assert log == [(1, ("OPEN", "WARNING"))]
    state, log = feed(item, [(2, "5"), (3, "5")], state)
    assert log == []
    state, log = feed(item, [(4, "5")], state)
    assert log == [(4, ("RECOVER", ""))]


def test_recovery_interrupted_by_breach_restarts_timer():
    state, _ = feed(OXYGEN, [(m, "3.5") for m in range(6)])
    state, log = feed(OXYGEN, [(6, "5"), (7, "5"), (8, "3.5"), (9, "5"), (10, "5"), (11, "5")], state)
    assert log == []
    state, log = feed(OXYGEN, [(12, "5")], state)
    assert log == [(12, ("RECOVER", ""))]


def test_flapping_reading_does_not_reopen():
    # 越限/正常每分钟交替 20 次：只开 1 次、不恢复。
    series = [(m, "3.5" if m % 2 == 0 else "5") for m in range(40)]
    state, log = feed(OXYGEN, series)
    assert kinds(log, "OPEN") == [(6, ("OPEN", "WARNING"))]
    assert kinds(log, "RECOVER") == []
    assert state["active"] == "WARNING"


def test_flapping_between_warning_and_critical_still_escalates():
    # 严重/预警来回跳（严重线附近抖动）：严重计时按恢复窗口去抖，满 5 分钟直接开严重，不先开预警再升级。
    state, log = feed(OXYGEN, [(m, "2.9" if m % 2 == 0 else "3.1") for m in range(20)])
    assert log == [(5, ("OPEN", "CRITICAL"))]
    assert state["active"] == "CRITICAL"


def test_single_critical_blip_does_not_double_notify():
    # 一直严重、中间一条预警读数：仍在第 5 分钟直接开严重（只通知一次）。
    state, log = feed(OXYGEN, [(m, "2.5" if m != 3 else "3.2") for m in range(15)])
    assert log == [(5, ("OPEN", "CRITICAL"))]


def test_old_critical_spike_does_not_escalate_later_spike_immediately():
    # 开预警后第 6 分钟一条严重，随后一小时在预警/正常间来回跳，第 70 分钟再来一条严重：不能立刻升级。
    series = [(m, "3.5") for m in range(6)] + [(6, "2.9")]
    series += [(m, "3.9" if m % 2 else "4.1") for m in range(7, 70)] + [(70, "2.9"), (71, "3.9")]
    state, log = feed(OXYGEN, series)
    assert log == [(5, ("OPEN", "WARNING"))]
    assert state["active"] == "WARNING"


def test_critical_timer_after_open_resets_only_after_recovery_window_below_critical():
    state, _ = feed(OXYGEN, [(m, "3.5") for m in range(6)])
    # 6、7 严重，8..11 预警（满 2.5 分钟不在严重线下）→ 严重计时清零；12 起重新计时，17 升级。
    state, log = feed(
        OXYGEN,
        [(6, "2.8"), (7, "2.8")] + [(m, "3.5") for m in range(8, 12)] + [(m, "2.8") for m in range(12, 18)],
        state,
    )
    assert log == [(17, ("ESCALATE", "CRITICAL"))]
    # 对照：预警只持续 2 分钟（8..10）不打断，严重仍从第 6 分钟起算，第 11 分钟升级。
    state, _ = feed(OXYGEN, [(m, "3.5") for m in range(6)])
    state, log = feed(
        OXYGEN, [(6, "2.8"), (7, "2.8"), (8, "3.5"), (9, "3.5"), (10, "3.5"), (11, "2.8")], state
    )
    assert log == [(11, ("ESCALATE", "CRITICAL"))]


def test_brief_normal_before_sustain_does_not_reset_breach_timer_but_long_normal_does():
    state, log = feed(OXYGEN, [(0, "3.5"), (1, "3.5"), (2, "5"), (3, "5"), (4, "3.5"), (5, "3.5")])
    assert log == [(5, ("OPEN", "WARNING"))]
    state, log = feed(OXYGEN, [(0, "3.5"), (1, "3.5"), (2, "5"), (3, "5"), (4, "5"), (5, "5"), (6, "3.5")])
    assert log == []  # 正常满 2.5 分钟后越线计时清零
    state, log = feed(OXYGEN, [(m, "3.5") for m in range(7, 12)], state)
    assert log == [(11, ("OPEN", "WARNING"))]


def test_untrusted_reading_ignored():
    state, _ = feed(OXYGEN, [(0, "3.5"), (1, "3.5")])
    before = dict(state)
    for minute in range(2, 20):
        for bad in (
            reading(minute, "1", resolution="PENDING"),
            reading(minute, "1", quality="SUSPECT"),
            reading(minute, "abc"),
        ):
            state, actions = e.step(OXYGEN, state, bad, T0 + timedelta(minutes=minute, seconds=10))
            assert actions == []
    assert state == before
    # 未校准只附注、不挡评价。
    state, log = feed(OXYGEN, [(m, reading(m, "3.5", calibration="UNVERIFIED")) for m in range(20, 26)])
    assert log == [(25, ("OPEN", "WARNING"))]


def test_no_new_reading_does_not_advance_timers():
    state, _ = feed(OXYGEN, [(0, "3.5")])
    same = reading(0, "3.5")
    for minute in range(1, 10):
        state, actions = e.step(OXYGEN, state, same, T0 + timedelta(minutes=minute))
        assert actions == []
    assert state["active"] is None
    # 迟到 / 时间倒退的读数同样不推进。
    state, actions = e.step(OXYGEN, state, reading(-3, "3.5"), T0 + timedelta(minutes=10))
    assert actions == [] and state["last_observed_at"] == T0
    # 远在未来的读数（设备时钟错）不可信。
    state, actions = e.step(OXYGEN, state, reading(60, "3.5"), T0 + timedelta(minutes=10))
    assert actions == [] and state["last_observed_at"] == T0


def test_stale_keeps_alert():
    state, _ = feed(OXYGEN, [(m, "2.5") for m in range(6)])
    assert state["active"] == "CRITICAL"
    for minute in range(6, 200, 7):
        state, actions = e.step(OXYGEN, state, None, T0 + timedelta(minutes=minute))
        assert actions == [("STALE", "")]
        assert state["active"] == "CRITICAL"
    # 网关离线时读数停在最后一条：30 分钟内无动作，满 30 分钟起附注断数，但不关闭。
    last = reading(5, "2.5")
    state, actions = e.step(OXYGEN, state, last, T0 + timedelta(minutes=20))
    assert actions == []
    state, actions = e.step(OXYGEN, state, last, T0 + timedelta(minutes=35))
    assert actions == [("STALE", "")] and state["active"] == "CRITICAL"
    # 数据回来：新读数正常也要持续恢复窗口才恢复。
    state, log = feed(OXYGEN, [(300, "5"), (302, "5")], state)
    assert log == []
    state, log = feed(OXYGEN, [(303, "5")], state)
    assert log == [(303, ("RECOVER", ""))]


def test_threshold_widened_reevaluates_with_new_lines():
    state, _ = feed(OXYGEN, [(m, "3.5") for m in range(6)])
    wider = {**OXYGEN, "warn_low": Decimal("3.2"), "crit_low": Decimal("2.5")}
    state, log = feed(wider, [(6, "3.5"), (7, "3.5"), (8, "3.5")], state)
    assert log == []
    state, log = feed(wider, [(9, "3.5")], state)
    assert log == [(9, ("RECOVER", ""))]


def test_step_rejects_naive_now():
    with pytest.raises(ValueError):
        e.step(OXYGEN, None, reading(0, "3"), datetime(2026, 11, 18))


def test_pick_prefers_newest_trusted_then_worst():
    newer_bad = {**reading(3, "1"), "quality": "SUSPECT"}
    picked = e._pick(OXYGEN, [reading(1, "5"), reading(2, "5"), reading(2, "2.5"), newer_bad])
    assert picked["value_text"] == "2.5"
    assert e._pick(OXYGEN, [newer_bad]) is newer_bad
    assert e._pick(OXYGEN, []) is None


def test_recovery_needs_no_gap_longer_than_stale_window():
    state, _ = feed(OXYGEN, [(m, "3.5") for m in range(6)])
    # 7 分钟正常一条，然后 43 分钟没有读数，第 50 分钟正常：中间断档不算“持续正常”，从 50 重新计时。
    state, log = feed(OXYGEN, [(7, "4.5"), (50, "4.5"), (51, "4.5"), (52, "4.5")], state)
    assert log == []
    state, log = feed(OXYGEN, [(53, "4.5")], state)
    assert log == [(53, ("RECOVER", ""))]


def test_state_has_four_timers():
    state, _ = feed(OXYGEN, [(0, "2.5"), (1, "3.5")])
    assert state["breach_since"] == T0 and state["crit_since"] == T0
    assert state["noncrit_since"] == T0 + timedelta(minutes=1) and state["normal_since"] is None
    assert state["breach_level"] == "WARNING"


def test_latest_readings_chunks_codes_by_twelve():
    calls = []

    class FakeTx:
        def one(self, sql, params):
            calls.append(params[1])
            return {"facts": {"readings": [{"metric_code": c} for c in params[1]]}}

    codes = list(range(41200, 41225))
    out = e._latest_readings(FakeTx(), ["u"], codes)
    assert [len(c) for c in calls] == [12, 12, 1]
    assert [r["metric_code"] for r in out] == codes


def test_batches_group_by_base_and_cover_enabled_codes():
    def unit(name, base, codes=(), kind="POND"):
        return {"unit_id": name, "station_id": base, "unit_type": kind, "enabled_codes": list(codes)}

    units = [
        unit("p1", "b2", [41206]),
        unit("p2", "b1", [41201, 41206]),
        unit("p3", "b2", [41202]),
        unit("p4", "b1"),  # 一项都没开：不取
        unit("p5", "b1", [41203]),
        unit("f1", "b1", kind="FIELD"),  # 地块没设提醒也有国标默认线
        unit("f2", "b1", [41301], kind="FIELD"),
    ]
    soil = list(soil_alert_rules.DEFAULT_METRICS)
    assert e._batches(units) == [
        (["p1", "p3"], [41202, 41206]),
        (["p2", "p5"], [41201, 41203, 41206]),
        (["f1", "f2"], sorted([41301, *soil])),
    ]


def test_batches_know_every_default_soil_metric():
    # default_items 加了新的默认线、这里没跟上时，地块会退回逐块取读数（不会漏报，但变慢）
    unit = {"unit_id": "f", "created_at": T0}
    profile = {"soil_texture": "LOAM", "field_capacity_pct": Decimal("28"), "updated_at": T0}
    assert set(soil_alert_rules.default_items(unit, profile)) == set(soil_alert_rules.DEFAULT_METRICS)


def test_gap_restarts_critical_sustain_clock():
    # J：一条严重，断 40 分钟，再来严重：“持续”要连续观测，从第 40 分钟重新计时，第 45 分钟才开。
    state, log = feed(OXYGEN, [(0, "2.5"), (40, "2.5")])
    assert log == []
    state, log = feed(OXYGEN, [(m, "2.5") for m in range(41, 46)], state)
    assert log == [(45, ("OPEN", "CRITICAL"))]


def test_gap_restarts_warning_sustain_clock():
    # K：预警读数 0..3，断 37 分钟，40 起继续预警：第 45 分钟开预警，而不是第 40 分钟。
    state, log = feed(OXYGEN, [(m, "3.5") for m in range(4)] + [(40, "3.5")])
    assert log == []
    state, log = feed(OXYGEN, [(m, "3.5") for m in range(41, 46)], state)
    assert log == [(45, ("OPEN", "WARNING"))]


def test_gap_does_not_recover_or_downgrade_active_alert():
    state, _ = feed(OXYGEN, [(m, "2.5") for m in range(6)])
    state, log = feed(OXYGEN, [(50, "3.5"), (90, "2.5")], state)
    assert log == [] and state["active"] == "CRITICAL"
