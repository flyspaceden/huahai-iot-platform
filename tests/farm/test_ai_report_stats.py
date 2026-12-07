from datetime import date, datetime
from decimal import Decimal

from huahai_iot_farm.ai_report_stats import (
    LOCAL,
    DoCheck,
    Series,
    Stat,
    accept_water,
    accept_weather,
    completeness,
    natural_day,
    wind_grade,
    wind_grade_text,
    wind_rose,
)


def good(value, **over):
    frozen = {
        "quality": "GOOD",
        "source_type": "DEVICE",
        "calibration_state": "VERIFIED",
        "value": value,
        "test_only": False,
        "data_truth": "FIELD_VERIFIED",
    }
    frozen.update(over)
    return {"frozen": frozen, "provenance": {"resolution_state": "RESOLVED"}}


def test_only_real_good_readings_are_accepted():
    assert accept_water(good("5.6")) == Decimal("5.6")
    for bad in (
        good("5.6", quality="SUSPECT"),
        good("5.6", source_type="TEST_GENERATOR"),
        good("5.6", test_only=True),
        good("5.6", data_truth="TEST_ONLY"),
        good("5.6", calibration_state="UNKNOWN"),
        good("abc"),
    ):
        assert accept_water(bad) is None
    assert accept_water({**good("5.6"), "provenance": {"resolution_state": "PENDING"}}) is None
    # 气象另认 WEATHER_OBSERVED 来源和 NOT_APPLICABLE 标定
    assert accept_weather(
        good("3.2", source_type="WEATHER_OBSERVED", calibration_state="NOT_APPLICABLE")
    ) == Decimal("3.2")
    assert accept_weather(good("3.2", station_source_type_at_ingest="TEST_GENERATOR")) is None


def test_series_hours_daily_and_period():
    s = Series()
    s.add(datetime(2026, 11, 18, 9, 5, tzinfo=LOCAL), Decimal("2"))
    s.add(datetime(2026, 11, 18, 9, 50, tzinfo=LOCAL), Decimal("4"))
    s.add(datetime(2026, 11, 19, 1, 0, tzinfo=LOCAL), Decimal("6"))
    assert s.hours() == {datetime(2026, 11, 18, 9, tzinfo=LOCAL), datetime(2026, 11, 19, 1, tzinfo=LOCAL)}
    assert s.daily(natural_day)[date(2026, 11, 18)] == Stat(2, Decimal("2"), Decimal("4"), Decimal("3"))
    assert s.period() == Stat(3, Decimal("2"), Decimal("6"), Decimal("4"))
    assert Series().period() is None


def test_completeness_counts_hours_with_data_and_respects_since():
    hours = {datetime(2026, 11, 18, h, tzinfo=LOCAL) for h in range(12)}
    daily, overall = completeness(hours, date(2026, 11, 17), date(2026, 11, 18), since=date(2026, 11, 18))
    assert daily == {date(2026, 11, 17): None, date(2026, 11, 18): Decimal("50.0")}
    assert overall == Decimal("50.0")


def test_do_check_against_gb11607():
    c = DoCheck()
    for h in range(24):  # 11-24：前 2 小时 10 分低于 3，其余高于 5
        for m in (0, 10, 20, 30, 40, 50):
            at = datetime(2026, 11, 24, h, m, tzinfo=LOCAL)
            c.add(at, Decimal("2.6") if (h, m) < (2, 10) else Decimal("5.5"))
    r = c.finish()
    assert (r.days_judged, r.days_ok, r.below3_minutes, r.below3_days) == (1, 1, 130, [date(2026, 11, 24)])


def test_wind_rose_and_grade():
    rose = wind_rose([Decimal("0"), Decimal("11"), Decimal("350"), Decimal("90")])
    assert len(rose) == 16 and rose[0] == Decimal("0.75") and rose[4] == Decimal("0.25")
    assert wind_rose([]) is None
    # 方位以方位角为中心：11.25° 归东北偏北（第 1 个），348.75° 归正北
    edge = wind_rose([Decimal("11.25"), Decimal("348.75")])
    assert edge[1] == Decimal("0.5") and edge[0] == Decimal("0.5")
    assert (wind_grade(Decimal("10.7")), wind_grade(Decimal("12.4")), wind_grade(Decimal("17.2"))) == (
        None,
        6,
        8,
    )


def test_wind_grade_text_caps_at_twelve_and_above():
    # 12 级是 32.7–36.9 m/s；37.0 起只写“12 级以上”，不细分 13–17 级
    assert wind_grade_text(Decimal("10.7")) is None
    assert wind_grade_text(Decimal("10.8")) == "6 级"
    assert wind_grade_text(Decimal("32.7")) == "12 级"
    assert wind_grade_text(Decimal("36.9")) == "12 级"
    assert wind_grade_text(Decimal("37.0")) == "12 级以上"
    assert wind_grade_text(Decimal("45")) == "12 级以上"
    assert wind_grade(Decimal("45")) == 12
