from __future__ import annotations

import asyncio

from huahai_iot.config import Settings
from huahai_iot.demo_generator import (
    AQUACULTURE_CODES,
    MULTI_SITE_CODES,
    ProtocolCadenceGenerator,
    generated_payload,
    generated_value,
    sampling_interval,
    time_bucket,
)
from huahai_iot.metrics import StorageTarget, physical_sanity_range, require_metric
from huahai_iot.repository import InMemoryPlatformRepository
from huahai_iot.service import PlatformService


def _settings() -> Settings:
    return Settings(
        environment="demo",
        api_host="127.0.0.1",
        api_port=8080,
        tcp_host="127.0.0.1",
        tcp_port=10010,
        max_jsonl_bytes=16_384,
        storage_backend="memory",
        postgres_dsn=None,
        tdengine_url=None,
        tdengine_database="huahai_telemetry",
        allow_test_source=True,
        demo_generator_enabled=True,
    )


def test_profile_uses_frozen_display_intervals_and_governed_models() -> None:
    assert len(AQUACULTURE_CODES) == len(set(AQUACULTURE_CODES))
    assert {code for code in AQUACULTURE_CODES if sampling_interval(code) == 300} == {
        41101,
        41102,
        41105,
        41107,
        41206,
    }
    for code in AQUACULTURE_CODES:
        value = generated_value(code, 1_800_000_000)
        assert generated_value(code, 1_800_000_000) == value
        minimum, maximum = physical_sanity_range(code)
        assert minimum is None or value >= minimum
        assert maximum is None or value <= maximum
        payload = generated_payload(code, 1_800_000_000)
        assert payload["code"] == code
        assert payload["data"]["node_id"] == "aquaculture_station_01"

    # A daily fact aligns to midnight in Asia/Shanghai, not UTC midnight.
    assert time_bucket(42402, 1_800_000_000) % 86_400 == 57_600


def test_generator_is_bucket_idempotent_and_preserves_test_provenance() -> None:
    repository = InMemoryPlatformRepository()
    service = PlatformService(_settings(), repository)
    generator = ProtocolCadenceGenerator(service)

    async def exercise():
        first = await generator.emit_due(now=1_800_000_000)
        same_bucket = await generator.emit_due(now=1_800_000_001)
        next_five_minutes = await generator.emit_due(now=1_800_000_300)
        return first, same_bucket, next_five_minutes

    first, same_bucket, next_five_minutes = asyncio.run(exercise())

    assert first.attempted == len(AQUACULTURE_CODES)
    assert first.accepted == len(AQUACULTURE_CODES)
    assert first.duplicates == 0
    assert same_bucket.attempted == 0
    assert next_five_minutes.attempted == 5
    assert next_five_minutes.accepted == 5
    latest = repository.latest("aquaculture_station_01")
    assert latest
    assert {item.source_type for item in latest} == {"TEST_GENERATOR"}
    assert {item.time_source for item in latest} == {"SERVER_RECEIVE"}
    assert isinstance(next(item.value for item in latest if item.code == 42403), int | float)


def test_generator_restart_replays_same_bucket_as_database_safe_duplicates() -> None:
    repository = InMemoryPlatformRepository()
    service = PlatformService(_settings(), repository)

    async def exercise():
        first = await ProtocolCadenceGenerator(service).emit_due(now=1_800_000_000)
        restarted = await ProtocolCadenceGenerator(service).emit_due(now=1_800_000_001)
        return first, restarted

    first, restarted = asyncio.run(exercise())
    assert first.accepted == len(AQUACULTURE_CODES)
    assert restarted.attempted == len(AQUACULTURE_CODES)
    assert restarted.accepted == 0
    assert restarted.duplicates == len(AQUACULTURE_CODES)


def test_multi_site_profile_emits_distinct_governed_test_series() -> None:
    repository = InMemoryPlatformRepository()
    service = PlatformService(_settings(), repository)
    generator = ProtocolCadenceGenerator(service, profile="multi_site")

    result = asyncio.run(generator.emit_due(now=1_800_000_000))

    assert result.attempted == sum(len(codes) for codes in MULTI_SITE_CODES.values())
    assert result.accepted == result.attempted
    assert result.duplicates == 0
    assert set(repository.station_ids()) == set(MULTI_SITE_CODES)
    for station_id, codes in MULTI_SITE_CODES.items():
        latest = repository.latest(station_id)
        assert {item.code for item in latest} == set(codes)
        assert {item.source_type for item in latest} == {"TEST_GENERATOR"}
    assert generated_value(41101, 1_800_000_000, "maoming_station_01") != generated_value(
        41101, 1_800_000_000, "guizhou_station_01"
    )


def test_expanded_profiles_are_numeric_unique_and_keep_wuhan_unchanged() -> None:
    assert MULTI_SITE_CODES["aquaculture_station_01"] == AQUACULTURE_CODES
    assert len(MULTI_SITE_CODES) == 10
    for station, codes in MULTI_SITE_CODES.items():
        if station == "aquaculture_station_01":
            continue
        assert len(codes) == len(set(codes)) >= 10
        for code in codes:
            assert StorageTarget.TDENGINE in require_metric(code).storage
            low, high = physical_sanity_range(code)
            for timestamp in (1_800_000_000, 1_800_043_200, 1_800_086_400):
                value = generated_value(code, time_bucket(code, timestamp), station)
                assert low is None or value >= low
                assert high is None or value <= high
    for code in (41307, 41308, 41309):
        assert sampling_interval(code) == 86400


def test_poultry_count_and_rate_use_the_same_test_flock() -> None:
    node = "poultry_station_01"
    for now in (1_800_000_000, 1_800_086_400, 1_800_172_800):
        stamp = time_bucket(42305, now)
        eggs = generated_value(42305, stamp, node)
        flock = generated_value(42301, stamp, node)
        rate = generated_value(42306, stamp, node)
        assert isinstance(eggs, int) and 0 <= eggs <= flock
        assert rate == round(eggs / flock * 100, 2)


def test_planned_site_profiles_do_not_generate_pending_protocol_or_pg_only_facts() -> None:
    from huahai_iot.metrics import MetricStatus

    for node in ("crop_station_01", "mixed_station_01", "livestock_station_01", "poultry_station_01"):
        for code in MULTI_SITE_CODES[node]:
            metric = require_metric(code)
            assert metric.status not in (
                MetricStatus.PROTOCOL_REVISION,
                MetricStatus.COMPUTED,
                MetricStatus.INSPECTION,
            )
            assert StorageTarget.TDENGINE in metric.storage
