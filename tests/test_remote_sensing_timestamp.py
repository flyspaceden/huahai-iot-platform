"""遥感时间解析：小数秒不足 6 位也要认（物联网主机导出入口跑系统 Python 3.10，2026-12-19 修）。"""

from datetime import datetime, timezone

import pytest

from huahai_iot.remote_sensing_store import timestamp

UTC = timezone.utc  # noqa: UP017


@pytest.mark.parametrize(
    ("text", "micro"),
    [
        ("2026-11-30T18:26:04.01029+08:00", 10290),
        ("2026-11-30T18:26:04.1+08:00", 100000),
        ("2026-11-30T18:26:04.123456+08:00", 123456),
        ("2026-11-30T18:26:04+08:00", 0),
    ],
)
def test_any_fraction_length_parses(text, micro):
    assert timestamp(text) == datetime(2026, 11, 30, 10, 26, 4, micro, tzinfo=UTC)


def test_z_suffix_and_missing_zone():
    assert timestamp("2026-11-30T10:26:04.5Z") == datetime(2026, 11, 30, 10, 26, 4, 500000, tzinfo=UTC)
    with pytest.raises(ValueError):
        timestamp("2026-11-30T10:26:04.5")
