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
