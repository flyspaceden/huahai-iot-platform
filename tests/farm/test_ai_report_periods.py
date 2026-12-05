"""承保基地 AI 分析报告：保险期的月度期次日期。"""

from calendar import monthrange
from datetime import date, datetime, timedelta

from huahai_iot_farm.ai_report_periods import (
    LOCAL,
    Period,
    due_months,
    month_period,
    next_month,
    period_label,
)


def test_month_periods_follow_the_insured_start_day():
    f, u = date(2026, 11, 17), date(2027, 11, 16)
    assert month_period(f, u, 1) == Period("MONTH", 1, date(2026, 11, 17), date(2026, 12, 16))
    assert month_period(f, u, 12) == Period("MONTH", 12, date(2027, 10, 17), date(2027, 11, 16))
    assert month_period(f, u, 13) is None


def test_start_on_the_31st_does_not_drift_or_overlap():
    f, u = date(2026, 1, 31), date(2027, 1, 30)
    got = [month_period(f, u, k) for k in (1, 2, 3)]
    assert [(p.start, p.end) for p in got] == [
        (date(2026, 1, 31), date(2026, 2, 27)),
        (date(2026, 2, 28), date(2026, 3, 30)),
        (date(2026, 3, 31), date(2026, 4, 29)),
    ]


def test_late_start_days_cover_the_whole_term_without_gaps():
    # 起始日 29/30/31（含闰年 2 月）：各期首尾相接，不重叠、不跳天，正好铺满保险期
    for f in (date(2027, 1, 29), date(2027, 1, 30), date(2027, 1, 31)):
        u = date(f.year + 1, f.month, f.day) - timedelta(days=1)
        periods = [month_period(f, u, k) for k in range(1, 13)]
        assert periods[0].start == f and periods[-1].end == u
        assert all(a.end + timedelta(days=1) == b.start for a, b in zip(periods, periods[1:], strict=False))
        assert all(p.start.day == min(f.day, monthrange(p.start.year, p.start.month)[1]) for p in periods)
        assert month_period(f, u, 13) is None


def test_last_period_is_cut_at_the_insured_end():
    assert month_period(date(2026, 11, 17), date(2026, 12, 31), 2) == Period(
        "MONTH", 2, date(2026, 12, 17), date(2026, 12, 31)
    )


def test_due_only_after_six_on_the_next_morning():
    f, u = date(2026, 11, 17), date(2027, 11, 16)
    at = lambda h, m: datetime(2026, 12, 17, h, m, tzinfo=LOCAL)  # noqa: E731
    assert due_months(f, u, at(5, 59)) == []
    assert [p.index for p in due_months(f, u, at(6, 0))] == [1]
    assert next_month(f, u, at(5, 59)) == (month_period(f, u, 1), date(2026, 12, 17))


def test_label():
    assert (
        period_label(month_period(date(2026, 11, 17), date(2027, 11, 16), 1))
        == "2026-11-17 至 2026-12-16（保险期第 1 个月）"
    )
