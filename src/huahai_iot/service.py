"""Application service joining protocol, storage, advice, and feeding rules."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Any

from .advice import (
    AdviceStatus,
    DataQuality,
    DecisionAdvice,
    TelemetryReading,
    create_water_quality_advice,
    review_advice,
)
from .config import Settings
from .events import EventHub
from .feeding import (
    FeederCalibration,
    FeedingCommand,
    FeedingControlContext,
    FeedingFactors,
    FeedingPlan,
    FeedingPlanStatus,
    FeedingPolicy,
    build_feeding_command,
    create_feeding_plan,
    transition_feeding_plan,
)
from .metrics import get_metric
from .protocol import (
    ProtocolMessage,
    ProtocolValidationError,
    SourceType,
    TimeSource,
    parse_jsonl_line,
)
from .rejections import RejectionSink
from .repository import (
    IngestReceipt,
    InMemoryPlatformRepository,
    ObservationConflictError,
    PlatformRepository,
    TelemetryRecord,
)

WATER_CODES = (41202, 41206, 41207, 41208)
BIOLOGICAL_FEEDING_CODES = (42403, 42404)
BIOLOGICAL_FRESHNESS = {
    42403: timedelta(hours=36),
    42404: timedelta(days=10, hours=12),
}


class ApplicationError(ValueError):
    pass


class NotFoundError(ApplicationError):
    pass


class ConflictError(ApplicationError):
    pass


class PlatformService:
    def __init__(
        self,
        settings: Settings,
        repository: PlatformRepository,
        event_hub: EventHub | None = None,
        rejection_sink: RejectionSink | None = None,
    ) -> None:
        self.settings = settings
        self.repository = repository
        self.events = event_hub or EventHub()
        self.rejection_sink = rejection_sink
        self._command_lock = asyncio.Lock()

    @property
    def storage_mode(self) -> str:
        """Report the implementation actually in use, not an env label."""

        return (
            "memory"
            if isinstance(self.repository, InMemoryPlatformRepository)
            else "database"
        )

    async def ingest_line(
        self,
        line: bytes | str,
        *,
        source_type: SourceType,
        received_at: int | None = None,
        remote_address: str | None = None,
        time_source: TimeSource | str | None = None,
    ) -> IngestReceipt:
        if source_type is SourceType.TEST_GENERATOR and not self.settings.allow_test_source:
            raise ApplicationError("TEST_GENERATOR is disabled in this environment")
        try:
            message = parse_jsonl_line(
                line,
                source_type=source_type,
                received_at=received_at,
                time_source=time_source,
                max_line_bytes=self.settings.max_jsonl_bytes,
            )
        except ProtocolValidationError as exc:
            if self.rejection_sink is not None:
                try:
                    self.rejection_sink.record(
                        line,
                        reason_code=exc.reason_code,
                        remote_address=remote_address,
                    )
                except Exception as audit_error:
                    raise ApplicationError(
                        "protocol rejection audit is unavailable"
                    ) from audit_error
            raise
        return await self.ingest_message(message)

    async def ingest_message(self, message: ProtocolMessage) -> IngestReceipt:
        if (
            message.source_type is SourceType.TEST_GENERATOR
            and not self.settings.allow_test_source
        ):
            raise ApplicationError("TEST_GENERATOR is disabled in this environment")
        try:
            receipt = await asyncio.to_thread(
                self.repository.append_telemetry, message
            )
        except ObservationConflictError as exc:
            if self.rejection_sink is not None:
                await asyncio.to_thread(
                    self.rejection_sink.record,
                    message.raw_json + "\n",
                    reason_code="observation_timestamp_conflict",
                )
            raise ConflictError(str(exc)) from exc
        if not receipt.duplicate:
            await self.events.publish(
                {
                    "event": (
                        "telemetry.accepted"
                        if self.storage_mode == "memory"
                        else "telemetry.enqueued"
                    ),
                    "trace_id": receipt.trace_id,
                    "telemetry_id": receipt.telemetry_id,
                    "node_id": message.node_id,
                    "code": message.code,
                    "metric": message.metric.name,
                    "value": message.value,
                    "unit": message.metric.unit,
                    "timestamp": message.timestamp,
                    "quality": message.quality.value,
                    "source_type": message.source_type.value,
                }
            )
        return receipt

    def overview(self) -> dict[str, Any]:
        station_ids = self.repository.station_ids()
        return {
            "environment": self.settings.environment,
            "storage_backend": self.storage_mode,
            "station_count": len(station_ids),
            "stations": station_ids,
            "telemetry_count": self.repository.telemetry_count(),
            "data_mode": "in-memory demo" if self.storage_mode == "memory" else "database",
        }

    def latest(self, station_id: str, codes: Iterable[int] | None = None) -> list[TelemetryRecord]:
        return self.repository.latest(station_id, codes)

    def series(
        self,
        station_id: str,
        codes: Iterable[int] | None = None,
        *,
        limit: int = 500,
        start_timestamp: int | None = None,
        end_timestamp: int | None = None,
        max_points_per_code: int | None = None,
        scan_limit_per_code: int = 2000,
    ) -> list[TelemetryRecord]:
        if max_points_per_code is None:
            return self.repository.series(
                station_id,
                codes,
                limit=limit,
                start_timestamp=start_timestamp,
                end_timestamp=end_timestamp,
            )
        if (
            isinstance(max_points_per_code, bool)
            or not isinstance(max_points_per_code, int)
            or not 1 <= max_points_per_code <= 500
        ):
            raise ApplicationError("max_points_per_code must be between 1 and 500")
        if (
            isinstance(scan_limit_per_code, bool)
            or not isinstance(scan_limit_per_code, int)
            or not 1 <= scan_limit_per_code <= 4999
        ):
            raise ApplicationError("scan_limit_per_code must be between 1 and 4999")
        requested_codes = None if codes is None else tuple(dict.fromkeys(codes))
        if requested_codes is None:
            requested_codes = tuple(
                record.code for record in self.repository.latest(station_id)
            )
        records: list[TelemetryRecord] = []
        for code in requested_codes:
            code_records = self.repository.series(
                station_id,
                (code,),
                limit=scan_limit_per_code + 1,
                start_timestamp=start_timestamp,
                end_timestamp=end_timestamp,
            )
            if len(code_records) > scan_limit_per_code:
                raise ApplicationError(
                    f"series window for code {code} exceeds scan_limit_per_code; narrow the window"
                )
            records.extend(code_records)
        grouped: dict[int, list[TelemetryRecord]] = {}
        for record in records:
            grouped.setdefault(record.code, []).append(record)
        sampled: list[TelemetryRecord] = []
        for code_records in grouped.values():
            if len(code_records) <= max_points_per_code:
                sampled.extend(code_records)
                continue
            if max_points_per_code == 1:
                sampled.append(code_records[-1])
                continue
            last_index = len(code_records) - 1
            indices = {
                round(index * last_index / (max_points_per_code - 1))
                for index in range(max_points_per_code)
            }
            sampled.extend(code_records[index] for index in sorted(indices))
        return sorted(
            sampled,
            key=lambda item: (item.timestamp, item.received_at, item.code),
        )

    @staticmethod
    def _to_advice_reading(record: TelemetryRecord) -> TelemetryReading:
        try:
            quality = DataQuality(record.quality)
        except ValueError as exc:
            raise ApplicationError(f"unsupported stored quality: {record.quality}") from exc
        return TelemetryReading(
            telemetry_id=record.telemetry_id,
            code=record.code,
            value=record.value,
            observed_at=record.observed_at,
            quality=quality,
            unit=record.unit,
            source_type=record.source_type,
        )

    def _required_readings(self, station_id: str, codes: Iterable[int]) -> list[TelemetryReading]:
        expected = tuple(codes)
        records = self.repository.latest(station_id, expected)
        by_code = {record.code: record for record in records}
        missing = [code for code in expected if code not in by_code]
        if missing:
            raise ApplicationError(
                "missing required telemetry: " + ", ".join(str(code) for code in missing)
            )
        return [self._to_advice_reading(by_code[code]) for code in expected]

    async def create_water_advice(
        self,
        station_id: str,
        *,
        batch_id: str | None = None,
        validity_minutes: int = 15,
        now: datetime | None = None,
    ) -> DecisionAdvice:
        generated_at = now or datetime.now(UTC)
        readings = self._required_readings(station_id, WATER_CODES)
        advice = create_water_quality_advice(
            station_id=station_id,
            batch_id=batch_id,
            readings=readings,
            generated_at=generated_at,
            valid_until=generated_at + timedelta(minutes=validity_minutes),
        )
        self.repository.save_advice(advice)
        # PENDING_REVIEW is internal review data and must not reach the public
        # dashboard event stream.
        return advice

    async def review_water_advice(
        self,
        advice_id: str,
        *,
        decision: AdviceStatus,
        reviewer: str,
        comment: str | None = None,
        at: datetime | None = None,
    ) -> DecisionAdvice:
        advice = self.repository.get_advice(advice_id)
        if advice is None:
            raise NotFoundError(f"advice not found: {advice_id}")
        reviewed = review_advice(
            advice,
            decision=decision,
            reviewer=reviewer,
            reviewed_at=at,
            comment=comment,
        )
        self.repository.save_advice(reviewed)
        if reviewed.review_status is AdviceStatus.APPROVED:
            await self.events.publish(
                {
                    "event": "advice.approved",
                    "advice_id": reviewed.advice_id,
                    "station_id": reviewed.station_id,
                    "status": reviewed.review_status.value,
                    "severity": reviewed.severity.value,
                }
            )
        return reviewed

    @staticmethod
    def _require_biological_freshness(
        readings: Iterable[TelemetryReading], *, at: datetime
    ) -> None:
        now = at.astimezone(UTC)
        for reading in readings:
            limit = BIOLOGICAL_FRESHNESS.get(reading.code)
            if limit is None:
                raise ApplicationError(
                    f"missing biological freshness policy for {reading.code}"
                )
            observed_at = reading.observed_at.astimezone(UTC)
            if observed_at > now + timedelta(seconds=30):
                raise ApplicationError(
                    f"biological telemetry {reading.code} is future-dated"
                )
            if now - observed_at > limit:
                raise ApplicationError(
                    f"biological telemetry {reading.code} is stale"
                )

    async def create_feed_plan(
        self,
        station_id: str,
        *,
        node_id: str,
        batch_id: str,
        policy: FeedingPolicy,
        already_fed_today_kg: float,
        remaining_windows: int,
        machine_and_batch_limit_kg: float,
        valid_minutes: int,
        factors: FeedingFactors | None = None,
        now: datetime | None = None,
    ) -> FeedingPlan:
        created_at = now or datetime.now(UTC)
        biological = self._required_readings(station_id, BIOLOGICAL_FEEDING_CODES)
        self._require_biological_freshness(biological, at=created_at)
        water = self._required_readings(station_id, WATER_CODES)
        by_code = {item.code: item for item in biological}
        plan = create_feeding_plan(
            station_id=station_id,
            node_id=node_id,
            batch_id=batch_id,
            policy=policy,
            surviving_count=float(by_code[42403].value),
            average_weight_kg=float(by_code[42404].value),
            already_fed_today_kg=already_fed_today_kg,
            remaining_windows=remaining_windows,
            machine_and_batch_limit_kg=machine_and_batch_limit_kg,
            evidence_readings=biological,
            water_readings=water,
            valid_until=created_at + timedelta(minutes=valid_minutes),
            factors=factors,
            created_at=created_at,
        )
        self.repository.save_feeding_plan(plan)
        return plan

    async def transition_feed_plan(
        self,
        plan_id: str,
        *,
        target: FeedingPlanStatus,
        actor: str,
        comment: str | None = None,
        at: datetime | None = None,
    ) -> FeedingPlan:
        plan = self.repository.get_feeding_plan(plan_id)
        if plan is None:
            raise NotFoundError(f"feeding plan not found: {plan_id}")
        changed = transition_feeding_plan(
            plan, target=target, actor=actor, comment=comment, at=at
        )
        self.repository.save_feeding_plan(changed)
        if changed.status is FeedingPlanStatus.APPROVED:
            await self.events.publish(
                {
                    "event": "feeding.plan.approved",
                    "plan_id": changed.plan_id,
                    "station_id": changed.station_id,
                    "status": changed.status.value,
                    "target_kg": changed.target_kg,
                }
            )
        elif plan.status is FeedingPlanStatus.APPROVED and changed.status in {
            FeedingPlanStatus.CANCELLED,
            FeedingPlanStatus.EXPIRED,
        }:
            await self.events.publish(
                {
                    "event": "feeding.plan.withdrawn",
                    "plan_id": changed.plan_id,
                    "station_id": changed.station_id,
                    "status": changed.status.value,
                }
            )
        return changed

    async def build_feed_command(
        self,
        plan_id: str,
        *,
        calibration: FeederCalibration,
        context: FeedingControlContext,
        now: datetime | None = None,
    ) -> FeedingCommand:
        created_at = now or datetime.now(UTC)
        async with self._command_lock:
            if self.repository.get_feeding_command_for_plan(plan_id) is not None:
                raise ConflictError(
                    f"feeding plan has already produced a command: {plan_id}"
                )
            plan = self.repository.get_feeding_plan(plan_id)
            if plan is None:
                raise NotFoundError(f"feeding plan not found: {plan_id}")
            water = self._required_readings(plan.station_id, WATER_CODES)
            command = build_feeding_command(
                plan,
                current_water_readings=water,
                calibration=calibration,
                control_context=context,
                created_at=created_at,
            )
            try:
                self.repository.save_feeding_command(command)
            except ValueError as exc:
                raise ConflictError(
                    f"feeding plan has already produced a command: {plan_id}"
                ) from exc
        return command


def serializable(value: Any) -> Any:
    """Convert nested dataclasses/enums/datetimes to JSON-ready primitives."""

    if hasattr(value, "__dataclass_fields__"):
        return serializable(asdict(value))
    if isinstance(value, dict):
        return {str(key): serializable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [serializable(item) for item in value]
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if hasattr(value, "value"):
        return serializable(value.value)
    return value


def telemetry_view(
    record: TelemetryRecord, *, at: datetime | None = None
) -> dict[str, Any]:
    """Add design-defined sampling freshness without changing the raw fact."""

    payload = serializable(record)
    now = (at or datetime.now(UTC)).astimezone(UTC)
    observed_at = record.observed_at
    age_seconds = (now - observed_at).total_seconds()
    metric = get_metric(record.code)
    interval = None
    if metric is not None:
        interval = (
            metric.display_interval_seconds
            or metric.recommended_interval_seconds
        )
    if age_seconds < -30:
        freshness = "FUTURE"
    elif interval is None:
        freshness = "EVENT"
    elif age_seconds <= interval * 1.5:
        freshness = "FRESH"
    elif age_seconds <= interval * 3:
        freshness = "DELAYED"
    else:
        freshness = "STALE"
    payload.update(
        {
            "age_seconds": round(age_seconds, 3),
            "freshness": freshness,
            "expected_interval_seconds": interval,
        }
    )
    return payload


__all__ = [
    "ApplicationError",
    "BIOLOGICAL_FRESHNESS",
    "BIOLOGICAL_FEEDING_CODES",
    "ConflictError",
    "NotFoundError",
    "PlatformService",
    "WATER_CODES",
    "serializable",
    "telemetry_view",
]
