from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from huahai_iot.advice import AdviceStatus
from huahai_iot.config import Settings
from huahai_iot.feeding import (
    FeederCalibration,
    FeedingControlContext,
    FeedingPlanStatus,
    FeedingPolicy,
)
from huahai_iot.protocol import ProtocolValidationError, SourceType, parse_jsonl_line
from huahai_iot.repository import InMemoryPlatformRepository
from huahai_iot.service import ApplicationError, ConflictError, PlatformService


def _settings(*, environment: str = "demo", allow_test_source: bool = True) -> Settings:
    return Settings(
        environment=environment,
        api_host="127.0.0.1",
        api_port=8080,
        tcp_host="127.0.0.1",
        tcp_port=10010,
        max_jsonl_bytes=16_384,
        storage_backend="memory",
        postgres_dsn=None,
        tdengine_url=None,
        tdengine_database="huahai_telemetry",
        allow_test_source=allow_test_source,
    )


def _line(code: int, value: object, timestamp: int) -> str:
    return json.dumps(
        {
            "code": code,
            "type": "json",
            "data": {
                "node_id": "aquaculture_station_01",
                "timestamp": timestamp,
                "value": value,
            },
        }
    ) + "\n"


@pytest.mark.asyncio
async def test_service_ingest_publishes_only_first_copy() -> None:
    repository = InMemoryPlatformRepository()
    service = PlatformService(_settings(), repository)
    now = int(datetime.now(UTC).timestamp())
    async with service.events.subscribe() as queue:
        first = await service.ingest_line(
            _line(41206, 6.8, now), source_type=SourceType.DEVICE
        )
        duplicate = await service.ingest_line(
            _line(41206, 6.8, now), source_type=SourceType.DEVICE
        )
        event = queue.get_nowait()

    assert first.duplicate is False
    assert duplicate.duplicate is True
    assert event["event"] == "telemetry.accepted"
    assert queue.empty()


@pytest.mark.asyncio
async def test_service_policy_rejects_test_generator_when_disabled() -> None:
    service = PlatformService(
        _settings(environment="demo", allow_test_source=False),
        InMemoryPlatformRepository(),
    )
    now = int(datetime.now(UTC).timestamp())
    with pytest.raises(ApplicationError, match="disabled"):
        await service.ingest_line(
            _line(41206, 6.8, now), source_type=SourceType.TEST_GENERATOR
        )


@pytest.mark.asyncio
async def test_protocol_rejection_is_audited_without_raw_payload_leak() -> None:
    records = []

    class Sink:
        def record(self, payload, *, reason_code, remote_address=None) -> None:
            records.append((payload, reason_code, remote_address))

    service = PlatformService(
        _settings(), InMemoryPlatformRepository(), rejection_sink=Sink()
    )
    with pytest.raises(ProtocolValidationError) as raised:
        await service.ingest_line(
            "not-json\n",
            source_type=SourceType.TEST_GENERATOR,
            remote_address="127.0.0.1",
        )

    assert raised.value.reason_code == "invalid_json"
    assert records == [("not-json\n", "invalid_json", "127.0.0.1")]


@pytest.mark.asyncio
async def test_stale_biological_evidence_cannot_create_feeding_plan() -> None:
    repository = InMemoryPlatformRepository()
    service = PlatformService(_settings(), repository)
    created_at = datetime.now(UTC)
    stale = int((created_at - timedelta(days=11)).timestamp())
    for code, value in ((42403, 1000), (42404, 0.5)):
        await service.ingest_line(
            _line(code, value, stale), source_type=SourceType.DEVICE
        )

    with pytest.raises(ApplicationError, match="stale"):
        await service.create_feed_plan(
            "aquaculture_station_01",
            node_id="aquaculture_station_01",
            batch_id="batch-01",
            policy=FeedingPolicy(
                species="grass-carp",
                growth_stage="adult",
                version="v1",
                base_feed_rate=0.03,
                approved_by="expert-01",
            ),
            already_fed_today_kg=0,
            remaining_windows=2,
            machine_and_batch_limit_kg=5,
            valid_minutes=15,
            now=created_at,
        )


@pytest.mark.asyncio
async def test_pending_advice_is_not_published_to_dashboard_stream() -> None:
    service = PlatformService(_settings(), InMemoryPlatformRepository())
    now = datetime.now(UTC)
    timestamp = int(now.timestamp())
    for code, value in ((41202, 7.4), (41206, 6.8), (41207, 0.2), (41208, 0.05)):
        await service.ingest_line(
            _line(code, value, timestamp), source_type=SourceType.DEVICE
        )

    async with service.events.subscribe() as queue:
        while not queue.empty():
            queue.get_nowait()
        advice = await service.create_water_advice(
            "aquaculture_station_01", now=now
        )
        assert queue.empty()
        approved = await service.review_water_advice(
            advice.advice_id,
            decision=AdviceStatus.APPROVED,
            reviewer="expert-01",
            at=now + timedelta(seconds=1),
        )
        event = queue.get_nowait()

    assert approved.review_status.value == "APPROVED"
    assert event["event"] == "advice.approved"


def test_series_downsamples_per_code_while_preserving_endpoints() -> None:
    repository = InMemoryPlatformRepository()
    service = PlatformService(_settings(), repository)
    for timestamp in range(1_800_000_000, 1_800_000_005):
        repository.append_telemetry(
            parse_jsonl_line(
                _line(41206, float(timestamp), timestamp), received_at=timestamp + 1
            )
        )

    sampled = service.series(
        "aquaculture_station_01", [41206], max_points_per_code=2
    )

    assert [item.timestamp for item in sampled] == [1_800_000_000, 1_800_000_004]


def test_series_per_code_sampling_does_not_starve_sparse_metric() -> None:
    repository = InMemoryPlatformRepository()
    service = PlatformService(_settings(), repository)
    base = 1_800_000_000
    repository.append_telemetry(
        parse_jsonl_line(_line(41207, 0.2, base), received_at=base + 1)
    )
    for offset in range(1, 601):
        timestamp = base + offset
        repository.append_telemetry(
            parse_jsonl_line(
                _line(41206, 6.0 + (offset % 3) / 10, timestamp),
                received_at=timestamp + 1,
            )
        )

    sampled = service.series(
        "aquaculture_station_01",
        [41206, 41207],
        limit=500,
        max_points_per_code=10,
    )

    assert {item.code for item in sampled} == {41206, 41207}
    assert sum(item.code == 41207 for item in sampled) == 1
    assert sum(item.code == 41206 for item in sampled) == 10
    dense = [item for item in sampled if item.code == 41206]
    assert dense[0].timestamp == base + 1
    assert dense[-1].timestamp == base + 600


@pytest.mark.asyncio
async def test_public_stream_only_sees_approved_feeding_summary() -> None:
    repository = InMemoryPlatformRepository()
    service = PlatformService(_settings(), repository)
    now = datetime.now(UTC)
    timestamp = int(now.timestamp())
    readings = {
        41202: 7.4,
        41206: 6.8,
        41207: 0.2,
        41208: 0.05,
        42403: 2000,
        42404: 0.8,
    }
    for code, value in readings.items():
        await service.ingest_line(
            _line(code, value, timestamp), source_type=SourceType.DEVICE
        )

    async with service.events.subscribe() as queue:
        plan = await service.create_feed_plan(
            "aquaculture_station_01",
            node_id="aquaculture_station_01",
            batch_id="batch-01",
            policy=FeedingPolicy(
                species="grass-carp",
                growth_stage="adult",
                version="v1",
                base_feed_rate=0.03,
                approved_by="expert-01",
            ),
            already_fed_today_kg=0,
            remaining_windows=3,
            machine_and_batch_limit_kg=20,
            valid_minutes=15,
            now=now,
        )
        assert queue.empty()
        pending = await service.transition_feed_plan(
            plan.plan_id,
            target=FeedingPlanStatus.PENDING_REVIEW,
            actor="expert-01",
            at=now + timedelta(seconds=1),
        )
        assert queue.empty()
        approved = await service.transition_feed_plan(
            pending.plan_id,
            target=FeedingPlanStatus.APPROVED,
            actor="expert-02",
            at=now + timedelta(seconds=2),
        )
        event = queue.get_nowait()
        assert event["event"] == "feeding.plan.approved"
        command = await service.build_feed_command(
            approved.plan_id,
            calibration=FeederCalibration(
                machine_id="feeder-01",
                version="cal-v1",
                rate_kg_per_sec=0.1,
                calibrated_at=now,
            ),
            context=FeedingControlContext(0),
            now=now + timedelta(seconds=3),
        )
        assert queue.empty()

    assert command.code == 30212
    assert repository.get_feeding_plan(plan.plan_id).status is FeedingPlanStatus.APPROVED
    restarted_service = PlatformService(_settings(), repository)
    with pytest.raises(ConflictError, match="already produced"):
        await restarted_service.build_feed_command(
            approved.plan_id,
            calibration=FeederCalibration(
                machine_id="feeder-01",
                version="cal-v1",
                rate_kg_per_sec=0.1,
                calibrated_at=now,
            ),
            context=FeedingControlContext(0),
            now=now + timedelta(seconds=4),
        )
