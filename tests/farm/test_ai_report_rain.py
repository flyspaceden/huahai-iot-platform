"""AI 分析报告：雨量差值算法和 20 时气象日（设计稿 §7.4）。"""

from datetime import date, datetime
from decimal import Decimal

from huahai_iot_farm.ai_report_rain import (
    LOCAL,
    DayRain,
    RainCounter,
    rain_grade,
    weather_bounds,
    weather_day,
)

T = lambda d, h, m=0, s=0: datetime(2026, 11, d, h, m, s, tzinfo=LOCAL)  # noqa: E731


def test_weather_day_boundary():
    assert weather_day(T(23, 20, 0, 0)) == date(2026, 11, 23)
    assert weather_day(T(23, 20, 0, 1)) == date(2026, 11, 24)
    assert weather_bounds(date(2026, 11, 1), date(2026, 11, 30)) == (
        datetime(2026, 10, 31, 20, tzinfo=LOCAL),
        T(30, 20),
    )


def test_increments_are_summed_and_a_reset_is_not_negative():
    c = RainCounter()
    for at, v in [(T(23, 8), "2.4"), (T(23, 8, 30), "2.7"), (T(23, 9), "0.0"), (T(23, 9, 30), "0.3")]:
        c.add(at, Decimal(v))
    r = c.finish()
    assert r.daily[date(2026, 11, 23)] == DayRain(Decimal("0.6"), False)
    assert (r.total, r.resets, r.unassigned) == (Decimal("0.6"), 1, Decimal("0"))


def test_gap_across_days_is_not_assigned_to_a_day():
    # 中断期间计数器复位（1.8 → 1.2），且跨了多个气象日：不得出现负数，也不得记到某一天
    c = RainCounter()
    c.add(T(16, 14, 33), Decimal("1.8"))
    c.add(T(20, 11, 36), Decimal("1.2"))
    r = c.finish()
    assert r.total == r.unassigned == Decimal("1.2")
    assert r.resets == 1
    assert all(d.incomplete and d.mm == 0 for d in r.daily.values())
    assert set(r.daily) == {date(2026, 11, d) for d in (16, 17, 18, 19, 20)}


def test_gap_within_one_day_is_kept_but_marked_incomplete():
    c = RainCounter()
    c.add(T(23, 8), Decimal("1.0"))
    c.add(T(23, 12), Decimal("2.5"))
    r = c.finish()
    assert r.daily == {date(2026, 11, 23): DayRain(Decimal("1.5"), True)}
    assert r.unassigned == 0


def test_impossible_jump_is_rejected():
    c = RainCounter()
    c.add(T(23, 8, 0, 0), Decimal("0"))
    c.add(T(23, 8, 0, 30), Decimal("60"))
    r = c.finish()
    assert (r.total, r.rejected) == (Decimal("0"), 1)


def test_grades():
    assert [rain_grade(Decimal(v)) for v in ("0.04", "9.9", "25.0", "49.95", "250")] == [
        None,
        "小雨",
        "大雨",
        "暴雨",
        "特大暴雨",
    ]


def _run(readings):
    c = RainCounter()
    for at, v in readings:
        c.add(at, Decimal(v))
    return c.finish()


def test_single_spike_is_not_used_as_baseline():
    # 20 → 80 尖峰被拒，下一条 20.3 仍按 20 算：只有 0.3，不当成复位；当天标不完整
    r = _run([(T(23, 8), "20"), (T(23, 8, 0, 30), "80"), (T(23, 8, 1), "20.3")])
    assert (r.total, r.resets, r.rejected) == (Decimal("0.3"), 0, 1)
    assert r.daily[date(2026, 11, 23)] == DayRain(Decimal("0.3"), True)


def test_real_level_jump_is_adopted_after_a_consistent_second_reading():
    # 20 → 80 → 80.3：第二条与被拒的 80 自洽，改用它作基准，不计台阶雨量；之后正常累加
    r = _run([(T(23, 8), "20"), (T(23, 8, 0, 30), "80"), (T(23, 8, 1), "80.3"), (T(23, 8, 2), "80.6")])
    assert (r.total, r.resets, r.rejected) == (Decimal("0.3"), 0, 2)


def test_gap_segment_over_hourly_limit_is_rejected():
    # 中断 3 小时，按每小时 240 mm 折算上限 720 mm；801 mm 超限
    r = _run([(T(23, 8), "1.0"), (T(23, 11), "802.0")])
    assert (r.total, r.rejected) == (Decimal("0"), 1)
    assert r.daily[date(2026, 11, 23)] == DayRain(Decimal("0"), True)


def test_negative_reading_is_rejected_and_not_a_baseline():
    r = _run([(T(23, 8), "1.0"), (T(23, 8, 1), "-5"), (T(23, 8, 2), "1.3")])
    assert (r.total, r.resets, r.rejected) == (Decimal("0.3"), 0, 1)


def test_gap_starting_exactly_at_20_belongs_to_next_day():
    r = _run([(T(23, 20), "1.0"), (T(24, 8), "2.0")])
    assert r.daily == {date(2026, 11, 24): DayRain(Decimal("1.0"), True)}
    assert r.unassigned == 0


def test_hourly_limit_discard_marks_day_incomplete():
    readings = [(T(23, 8, m), str(30 * m)) for m in range(0, 10)]  # 每分钟 30 mm，9 分钟合计 270 mm
    r = _run(readings)
    assert (r.total, r.rejected) == (Decimal("0"), 9)
    assert r.daily[date(2026, 11, 23)] == DayRain(Decimal("0"), True)


def test_naive_datetime_is_rejected():
    import pytest

    with pytest.raises(ValueError):
        RainCounter().add(datetime(2026, 11, 23, 8), Decimal("1"))
