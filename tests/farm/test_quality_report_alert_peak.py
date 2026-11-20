"""质量报告的预警峰值按本报告区间算（T6 M4）：跨出区间的预警用区间内采样重算，区间内的保持生命周期峰值。"""

from datetime import UTC, datetime, timedelta

from huahai_iot_farm.quality_report_facts import PeriodPeaks

T0 = datetime(2026, 11, 1, tzinfo=UTC)
FROM, TO = T0, T0 + timedelta(days=1)
UNIT = "11111111-1111-4111-8111-111111111111"


def alert(opened, ended=None, *, peak="1.5", text="低于 3 mg/L", metric=41206, kind="WATER"):
    return {
        "kind": kind,
        "metric_code": metric,
        "unit_id": UNIT,
        "triggered_at": opened,
        "recovered_at": ended,
        "peak_value": peak,
        "threshold_text": text,
    }


def reading(at, value, *, metric=41206, quality="GOOD", source="DEVICE", resolved=True):
    return at, {
        "frozen": {"metric_code": metric, "value": value, "quality": quality, "source_type": source},
        "provenance": {"resolution_state": "RESOLVED" if resolved else "UNPROVEN"},
    }


def feed(peaks, *rows):
    for at, row in rows:
        peaks.add(UNIT, row, at)
    peaks.apply()


def test_alert_inside_period_keeps_lifetime_peak():
    inside = alert(T0 + timedelta(hours=2), T0 + timedelta(hours=3))
    feed(PeriodPeaks([inside], FROM, TO), reading(T0 + timedelta(hours=2, minutes=5), "2.9"))
    assert inside["peak_value"] == "1.5"


def test_alert_started_before_period_uses_in_period_minimum():
    """区间前就开始（最差值 1.5 发生在区间前）：报告只算区间内那一段的最差值。"""
    early = alert(T0 - timedelta(hours=5), T0 + timedelta(hours=2))
    feed(
        PeriodPeaks([early], FROM, TO),
        reading(T0 + timedelta(minutes=10), "2.6"),
        reading(T0 + timedelta(hours=1), "2.2"),
        reading(T0 + timedelta(hours=1, minutes=5), "1.0", quality="BAD"),  # 质量不合格不算
        reading(T0 + timedelta(hours=1, minutes=6), "0.9", resolved=False),  # 归属未核实不算
        reading(T0 + timedelta(hours=1, minutes=7), "0.8", source="MANUAL"),  # 非设备读数不算
        reading(T0 + timedelta(hours=1, minutes=8), "0.7", metric=41201),  # 别的指标不算
        reading(T0 + timedelta(hours=3), "0.5"),  # 预警已恢复之后不算
    )
    assert early["peak_value"] == "2.2"


def test_still_active_high_side_alert_uses_in_period_maximum():
    active = alert(T0 + timedelta(hours=20), None, peak="36", text="高于 34 ℃", metric=41201)
    feed(
        PeriodPeaks([active], FROM, TO),
        reading(T0 + timedelta(hours=21), "34.5", metric=41201),
        reading(T0 + timedelta(hours=22), "35.1", metric=41201),
    )
    assert active["peak_value"] == "35.1"


def test_no_in_period_readings_drops_peak_and_device_alerts_untouched():
    quiet = alert(T0 - timedelta(hours=5), None)
    device = alert(T0 - timedelta(hours=5), None, kind="DEVICE", metric=None, peak=None)
    feed(PeriodPeaks([quiet, device], FROM, TO))
    assert quiet["peak_value"] is None and device["peak_value"] is None


def test_direction_falls_back_to_lifetime_peak_side():
    unknown = alert(T0 - timedelta(hours=1), None, peak="9.8", text="")
    feed(
        PeriodPeaks([unknown], FROM, TO),
        reading(T0 + timedelta(hours=1), "6.0"),
        reading(T0 + timedelta(hours=2), "9.6"),
    )
    assert unknown["peak_value"] == "9.6"
