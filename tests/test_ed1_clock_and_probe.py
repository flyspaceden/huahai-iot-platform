import importlib.util
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("telemetry_clock", ROOT / "firmware/ed1_v1/telemetry_clock.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class Clock:
    def __init__(self, year, value):
        self.year, self.value = year, value

    def gmtime(self, value):
        return (self.year, 1, 1, 0, 0, 0, 0, 0)

    def time(self):
        return self.value


def test_both_micropython_epochs_normalize_to_unix():
    assert module.unix_seconds(Clock(1970, 1789400000), True) == 1789400000
    assert module.unix_seconds(Clock(2000, 1789400000 - 946684800), True) == 1789400000


@pytest.mark.parametrize(
    "year,value,ready",
    [
        (1970, 1789400000, False),
        (1900, 1789400000, True),
        (1970, 0, True),
        (2000, True, True),
        (1970, 1789400000, 1),
    ],
)
def test_invalid_clock_is_not_published(year, value, ready):
    with pytest.raises(ValueError):
        module.unix_seconds(Clock(year, value), ready)


def test_ticks_wrap_does_not_reset_reconnect_schedule():
    class Ticks:
        value = 1010

        def ticks_ms(self):
            return self.value

        def ticks_diff(self, a, b):
            return ((a - b + 512) % 1024) - 512

    clock = Ticks()
    monotonic = module.MonotonicSeconds(clock)
    clock.value = 10
    assert monotonic.now() == 0.024
    clock.value = 40
    assert monotonic.now() == 0.054


def test_probe_detects_local_python_without_hardware_imports():
    result = subprocess.run(
        [sys.executable, str(ROOT / "firmware/ed1_v1/device_probe.py")],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "NOT_DEVICE" in result.stdout
    assert "PROBE_DONE" not in result.stdout
