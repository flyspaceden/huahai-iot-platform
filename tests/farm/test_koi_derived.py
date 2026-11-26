import pytest

from huahai_iot_farm.koi_derived import swing, unionized_ammonia


def test_unionized_ammonia():
    assert unionized_ammonia(1.0, 7.0, 25.0) == pytest.approx(0.00566, rel=0.02)
    assert unionized_ammonia(1.0, 8.5, 25.0) == pytest.approx(0.1525, rel=0.02)
    assert unionized_ammonia(0.0, 8.0, 25.0) == 0.0


def test_swing():
    assert swing([7.2, 7.9, 7.4]) == pytest.approx(0.7)
    assert swing([7.2]) is None
