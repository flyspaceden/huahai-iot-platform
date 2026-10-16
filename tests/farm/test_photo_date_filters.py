import pytest

from huahai_iot_farm.photo_dates import validate_filter
from huahai_iot_farm.repository import FarmError


def test_photo_day_filter_is_an_explicit_calendar_date_or_unknown():
    for value in [None, "", "UNKNOWN", "2026-10-16", "0001-01-01", "9999-12-31"]:
        assert validate_filter(value) == (value or None)
    for value in ["2026-02-30", "2026-10-16T00:00:00Z", "20261016", "16/10/2026", "unknown", "0000-01-01"]:
        with pytest.raises(FarmError, match="YYYY-MM-DD"):
            validate_filter(value)
