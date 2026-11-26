from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from huahai_iot.metrics import (
    METRIC_REGISTRY,
    MetricStatus,
    StorageTarget,
    ValueType,
    get_metric,
    iter_metrics,
    physical_sanity_range,
    require_metric,
)

APPENDIX_A_CODES = {
    41101,
    41102,
    41105,
    41107,
    41108,
    41201,
    41202,
    41203,
    41204,
    41206,
    41207,
    41208,
    41301,
    41302,
    41303,
    41304,
    41307,
    41308,
    41309,
    41311,
    42201,
    42202,
    42203,
    42204,
    42208,
    42211,
    42215,
    42216,
    42301,
    42302,
    42303,
    42304,
    42305,
    42306,
    42310,
    42312,
    42401,
    42402,
    42403,
    42404,
    42405,
    42406,
    42407,
    42410,
    42411,
    42413,
    42414,
}


def test_registry_covers_every_appendix_a_metric() -> None:
    assert METRIC_REGISTRY.keys() >= APPENDIX_A_CODES
    assert len(APPENDIX_A_CODES) == 47


def test_phec5_extensions_are_distinct_from_nitrite_and_reported_in_ppm():
    for code in (41210, 41211):
        assert require_metric(code).unit == "ppm"
        assert physical_sanity_range(code) == (0, 65535)
    assert require_metric(41208).name == "亚硝酸盐"


def test_registry_entries_preserve_protocol_metadata() -> None:
    dissolved_oxygen = require_metric(41206)
    assert dissolved_oxygen.name == "溶解氧"
    assert dissolved_oxygen.unit == "mg/L"
    assert dissolved_oxygen.value_type is ValueType.NUMBER
    assert dissolved_oxygen.display_interval_seconds == 300
    assert dissolved_oxygen.recommended_interval_seconds == 300
    assert dissolved_oxygen.storage == (StorageTarget.TDENGINE,)
    assert dissolved_oxygen.status is MetricStatus.CONSISTENT


def test_registry_includes_explicit_v21_heartbeat_as_event() -> None:
    heartbeat = require_metric(40105)
    assert heartbeat.name == "在线状态"
    assert heartbeat.value_type is ValueType.BOOLEAN
    assert heartbeat.storage == (StorageTarget.POSTGRESQL,)
    assert heartbeat.status is MetricStatus.EVENT
    assert heartbeat.display_interval_seconds is None


def test_registry_does_not_hide_frequency_conflicts() -> None:
    ph = require_metric(41202)
    assert ph.display_schedule == "30m"
    assert ph.recommended_schedule == "15m"
    assert ph.display_interval_seconds == 1800
    assert ph.recommended_interval_seconds == 900
    assert ph.status is MetricStatus.NEEDS_CONFIRMATION


def test_registry_preserves_event_and_inspection_types() -> None:
    growth_stage = require_metric(42413)
    assert growth_stage.value_type is ValueType.STRING
    assert growth_stage.display_interval_seconds is None
    assert growth_stage.recommended_interval_seconds == 604800
    assert growth_stage.storage == (StorageTarget.POSTGRESQL,)

    dna = require_metric(42414)
    assert dna.value_type is ValueType.STRING
    assert dna.storage == (StorageTarget.POSTGRESQL, StorageTarget.OSS)
    assert dna.status is MetricStatus.INSPECTION


def test_registry_marks_known_protocol_gap_instead_of_inventing_frequency() -> None:
    feed = require_metric(42208)
    assert feed.recommended_schedule == "专项表缺行"
    assert feed.recommended_interval_seconds is None
    assert feed.status is MetricStatus.PROTOCOL_REVISION


def test_registry_and_definitions_are_immutable() -> None:
    with pytest.raises(TypeError):
        METRIC_REGISTRY[49999] = require_metric(41206)  # type: ignore[index]

    metric = require_metric(41206)
    with pytest.raises(FrozenInstanceError):
        metric.name = "changed"  # type: ignore[misc]


def test_unknown_code_fails_closed() -> None:
    assert get_metric(41999) is None
    with pytest.raises(KeyError, match="unknown v2.1 production metric code"):
        require_metric(41999)


def test_iteration_is_stable_and_sorted() -> None:
    codes = [metric.code for metric in iter_metrics()]
    assert codes == sorted(codes)
    assert set(codes) == set(METRIC_REGISTRY)


def test_every_registered_metric_is_a_five_digit_uplink_code() -> None:
    assert all(40_000 <= metric.code <= 49_999 for metric in iter_metrics())
    assert all(metric.storage for metric in iter_metrics())


def test_every_numeric_metric_has_a_governed_physical_sanity_range() -> None:
    numeric = [metric for metric in iter_metrics() if metric.is_numeric]
    assert numeric
    assert all(physical_sanity_range(metric.code) is not None for metric in numeric)


def test_weather_extension_preserves_existing_codes_and_documents_units():
    expected = {
        41103: ("大气压力", "hPa"), 41104: ("风速", "m/s"),
        41111: ("PM2.5", "μg/m³"), 41112: ("PM10", "μg/m³"),
        41115: ("风向", "°"), 41116: ("风力等级", "级"), 41117: ("雨量", "mm"),
        41118: ("噪声", "dB"), 41119: ("电子罗盘角度", "°"), 41120: ("太阳总辐射", "W/m²"),
    }
    for code, identity in expected.items():
        metric = require_metric(code)
        assert (metric.name, metric.unit) == identity
        assert metric.is_numeric and physical_sanity_range(code) is not None
    assert require_metric(41105).unit == "lux"
    assert get_metric(41106) is None  # PAR is not total solar irradiance.


def test_koi_metrics_registered():
    from huahai_iot.metrics import METRIC_REGISTRY, PHYSICAL_SANITY_RANGES
    assert METRIC_REGISTRY[41212].name == "硝酸盐" and METRIC_REGISTRY[41212].unit == "mg/L"
    assert METRIC_REGISTRY[41213].unit == "mV"
    assert PHYSICAL_SANITY_RANGES[41213] == (-2000.0, 2000.0)


def test_koi_registration_script_only_whitelists_new_codes():
    import importlib.util
    from pathlib import Path

    import pytest

    spec = importlib.util.spec_from_file_location(
        "koi_registration", Path(__file__).resolve().parents[1] / "scripts/register_koi_metric_catalog.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.KOI_CODES == (41212, 41213)
    with pytest.raises(ValueError, match="UNREVIEWED_CATALOG"):
        module.register(object(), codes=(41211,))
    payload = module.metric_payload(41213)
    assert (payload["unit"], payload["valid_min"], payload["valid_max"]) == ("mV", -2000.0, 2000.0)
    assert payload["recommended_interval_seconds"] == payload["display_interval_seconds"] == 900

    class Client:
        writes = []

        def call(self, path, body=None, *, key=None):
            if body is not None:
                self.writes.append(path)
            if path == "/me":
                return {"roles": ["PLATFORM_SUPER_ADMIN"], "mfa_assurance": True}
            return []

    client = Client()
    assert module.register(client)["missing_codes"] == [41212, 41213]
    assert client.writes == []
