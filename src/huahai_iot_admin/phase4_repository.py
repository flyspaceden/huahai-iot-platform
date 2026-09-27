"""Phase 4 AI-review and controlled-feeding memory persistence.

This adapter is deliberately process-local.  Its single re-entrant lock makes
domain mutation, idempotency storage, ledger reservation, and success audit
atomic for tests and demos.  It is not the PostgreSQL/RPC adapter required for
production.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from huahai_iot.advice import (
    DEFAULT_WATER_FRESHNESS,
    AdviceStatus,
    DataQuality,
    EvidenceReference,
    TelemetryReading,
)
from huahai_iot.feeding import (
    FeederCalibration,
    FeedingControlContext,
    FeedingFactors,
    FeedingPlan,
    FeedingPlanStatus,
    FeedingPolicy,
    build_feeding_command,
    create_feeding_plan,
)

from .metadata_repository import MetadataRepositoryError, WriteCommand, WriteResult
from .models import (
    BatchStatus,
    CommandPreparationStatus,
    DecisionAdviceRecord,
    EvidenceClass,
    EvidenceSourceType,
    FeedingCommandDraftRecord,
    FeedingDailyLedgerRecord,
    FeedingPlanRecord,
    FeedingReservationRecord,
    FeedingSafetyLockRecord,
    FeedingSafetyLockStatus,
    GatewayStatus,
    Phase4EvidenceRecord,
    StationStatus,
)
from .security import canonical_json_hash

_REAL_SOURCES = {
    EvidenceSourceType.DEVICE,
    EvidenceSourceType.LAB,
    EvidenceSourceType.MANUAL,
}
_OBSERVATION_CLASSES = {
    EvidenceClass.OBSERVATION,
    EvidenceClass.FISH_COUNT,
    EvidenceClass.FISH_WEIGHT,
    EvidenceClass.FISH_AGE,
    EvidenceClass.WATER_QUALITY,
    EvidenceClass.CLIMATE,
}
_FEEDING_CLASSES = {
    EvidenceClass.FISH_COUNT,
    EvidenceClass.FISH_WEIGHT,
    EvidenceClass.FISH_AGE,
    EvidenceClass.WATER_QUALITY,
    EvidenceClass.CLIMATE,
    EvidenceClass.FEEDER_CALIBRATION,
}
_DEFAULT_FRESHNESS = timedelta(hours=1)
_BIOLOGICAL_FRESHNESS = timedelta(hours=24)
_CLIMATE_FRESHNESS = timedelta(minutes=30)
_INSPECTION_FRESHNESS = timedelta(days=7)
_FRESH_EVIDENCE_CLASSES = _OBSERVATION_CLASSES | {EvidenceClass.INSPECTION}
_MAX_EVIDENCE_FUTURE_SKEW = timedelta(seconds=60)


def evidence_set_hash(evidence: tuple[Phase4EvidenceRecord, ...] | list[Phase4EvidenceRecord]) -> str:
    """Compute a stable hash over ordered, typed evidence snapshots."""

    ordered = sorted(evidence, key=lambda item: item.evidence_id)
    return canonical_json_hash([asdict(item) for item in ordered])


def _fresh_until(item: Phase4EvidenceRecord) -> datetime | None:
    if item.observed_at is None:
        return None
    if item.metric_code in DEFAULT_WATER_FRESHNESS:
        policy_deadline = item.observed_at + DEFAULT_WATER_FRESHNESS[item.metric_code]
    elif item.evidence_class in {
        EvidenceClass.FISH_COUNT,
        EvidenceClass.FISH_WEIGHT,
        EvidenceClass.FISH_AGE,
    }:
        policy_deadline = item.observed_at + _BIOLOGICAL_FRESHNESS
    elif item.evidence_class is EvidenceClass.CLIMATE:
        policy_deadline = item.observed_at + _CLIMATE_FRESHNESS
    elif item.evidence_class is EvidenceClass.INSPECTION:
        policy_deadline = item.observed_at + _INSPECTION_FRESHNESS
    else:
        policy_deadline = item.observed_at + _DEFAULT_FRESHNESS
    return min(item.fresh_until, policy_deadline) if item.fresh_until else policy_deadline


class Phase4AiFeedingMixin:
    """Advice, feeding-plan, ledger and safety-lock operations."""

    def _init_phase4_ai_feeding(
        self,
        *,
        evidence_registry: tuple[Phase4EvidenceRecord, ...] | list[Phase4EvidenceRecord] = (),
        feeding_policies: tuple[FeedingPolicy, ...] | list[FeedingPolicy] = (),
        advices: tuple[DecisionAdviceRecord, ...] | list[DecisionAdviceRecord] = (),
        feeding_plans: tuple[FeedingPlanRecord, ...] | list[FeedingPlanRecord] = (),
        feeding_ledgers: tuple[FeedingDailyLedgerRecord, ...] | list[FeedingDailyLedgerRecord] = (),
        feeding_reservations: tuple[FeedingReservationRecord, ...] | list[FeedingReservationRecord] = (),
        feeding_safety_locks: tuple[FeedingSafetyLockRecord, ...] | list[FeedingSafetyLockRecord] = (),
        feeding_commands: tuple[FeedingCommandDraftRecord, ...] | list[FeedingCommandDraftRecord] = (),
    ) -> None:
        self._evidence_registry = {item.evidence_id: deepcopy(item) for item in evidence_registry}
        if len(self._evidence_registry) != len(evidence_registry):
            raise ValueError("trusted evidence registry identifiers must be unique")
        for item in evidence_registry:
            self._assert_seed_scope(item.station_id, item.batch_id)
        self._feeding_policy_registry = {
            (item.species, item.growth_stage, item.version): deepcopy(item) for item in feeding_policies
        }
        if len(self._feeding_policy_registry) != len(feeding_policies):
            raise ValueError("trusted feeding policies must have unique species/stage/version keys")
        for item in feeding_policies:
            item.configured_rate()
        self._advices = {item.advice_id: deepcopy(item) for item in advices}
        self._feeding_plans = {item.plan_id: item for item in feeding_plans}
        self._feeding_ledgers = {item.ledger_id: item for item in feeding_ledgers}
        self._feeding_reservations = {item.reservation_id: item for item in feeding_reservations}
        self._feeding_safety_locks = {item.lock_id: item for item in feeding_safety_locks}
        self._feeding_commands = {item.command_id: item for item in feeding_commands}
        self._feeding_review_request_scope: dict[str, str] = {
            item.review_request_id: item.plan_id
            for item in feeding_plans
            if item.review_request_id is not None
        }
        self._feeding_review_requests_consumed = {
            item.review_request_id
            for item in feeding_plans
            if item.review_request_id is not None and item.review_request_consumed_at is not None
        }
        self._safety_release_request_scope: dict[str, str] = {
            item.release_request_id: item.lock_id
            for item in feeding_safety_locks
            if item.release_request_id is not None
        }
        self._safety_release_requests_consumed = {
            item.release_request_id
            for item in feeding_safety_locks
            if item.release_request_id is not None and item.release_request_consumed_at is not None
        }
        collections = (
            (self._advices, advices, "advice"),
            (self._feeding_plans, feeding_plans, "feeding plan"),
            (self._feeding_ledgers, feeding_ledgers, "feeding ledger"),
            (self._feeding_reservations, feeding_reservations, "feeding reservation"),
            (self._feeding_safety_locks, feeding_safety_locks, "feeding safety lock"),
            (self._feeding_commands, feeding_commands, "feeding command"),
        )
        if any(len(index) != len(values) for index, values, _name in collections):
            raise ValueError("Phase 4 record identifiers must be unique")
        for item in advices:
            self._assert_seed_scope(item.station_id, item.batch_id)
            self._assert_registry_snapshot_locked(item.evidence)
            if evidence_set_hash(item.evidence) != item.evidence_set_hash:
                raise ValueError("advice evidence hash does not match its snapshot")
        for item in feeding_plans:
            self._assert_seed_scope(item.station_id, item.batch_id)
            self._assert_registry_snapshot_locked(item.evidence)
            if evidence_set_hash(item.evidence) != item.evidence_set_hash:
                raise ValueError("feeding evidence hash does not match its snapshot")
        if len({(item.station_id, item.batch_id, item.ledger_date) for item in feeding_ledgers}) != len(
            feeding_ledgers
        ):
            raise ValueError("feeding ledgers must be unique per station, batch, and date")
        if len({item.plan_id for item in feeding_reservations}) != len(feeding_reservations):
            raise ValueError("a feeding plan may have only one reservation")
        if len({item.plan_id for item in feeding_commands}) != len(feeding_commands):
            raise ValueError("a feeding plan may have only one prepared command")

    def _assert_seed_scope(self, station_id: str, batch_id: str | None) -> None:
        station = self._station_locked(station_id)
        if station is None:
            raise ValueError("Phase 4 record references an unknown station")
        if batch_id is not None:
            batch = self._batch_locked(batch_id)
            if batch is None or batch.station_id != station.station_id:
                raise ValueError("Phase 4 record references an unknown or cross-station batch")

    def _assert_registry_snapshot_locked(self, evidence: tuple[Phase4EvidenceRecord, ...]) -> None:
        if len({item.evidence_id for item in evidence}) != len(evidence):
            raise ValueError("evidence snapshots must contain unique trusted identifiers")
        for item in evidence:
            trusted = self._evidence_registry.get(item.evidence_id)
            if trusted is None or trusted != item:
                raise ValueError("evidence snapshot is not identical to the trusted registry fact")

    def _resolve_evidence_ids_locked(self, evidence_ids: tuple[str, ...]) -> tuple[Phase4EvidenceRecord, ...]:
        if not evidence_ids or len(set(evidence_ids)) != len(evidence_ids):
            raise MetadataRepositoryError(
                422,
                "EVIDENCE_ID_SET_INVALID",
                "A non-empty set of unique evidence_ids is required.",
            )
        missing = [value for value in evidence_ids if value not in self._evidence_registry]
        if missing:
            raise MetadataRepositoryError(
                409,
                "EVIDENCE_REFERENCE_NOT_FOUND",
                "Every evidence_id must resolve to an existing trusted fact.",
            )
        return tuple(deepcopy(self._evidence_registry[value]) for value in evidence_ids)

    @staticmethod
    def _evidence_calibration_valid(item: Phase4EvidenceRecord, at: datetime) -> bool:
        return bool(
            item.calibration_id
            and item.calibration_valid_from is not None
            and item.calibration_valid_until is not None
            and item.calibration_valid_from <= (item.observed_at or at)
            and item.calibration_valid_until > at
            and item.calibration_revoked_at is None
            and item.calibration_quality == "VERIFIED"
        )

    def _validate_evidence_locked(
        self,
        evidence: tuple[Phase4EvidenceRecord, ...],
        *,
        station_id: str,
        batch_id: str | None,
        at: datetime,
        require_device_calibration: bool,
    ) -> None:
        if not evidence or len({item.evidence_id for item in evidence}) != len(evidence):
            raise MetadataRepositoryError(
                409, "EVIDENCE_TYPED_SET_REQUIRED", "A non-empty unique typed evidence set is required."
            )
        calibration_ids = {
            item.calibration_id
            for item in evidence
            if item.evidence_class in {EvidenceClass.CALIBRATION, EvidenceClass.FEEDER_CALIBRATION}
            and item.calibration_id
            and self._evidence_calibration_valid(item, at)
        }
        for item in evidence:
            trusted = self._evidence_registry.get(item.evidence_id)
            if trusted is None or trusted != item:
                raise MetadataRepositoryError(
                    409,
                    "EVIDENCE_REGISTRY_MISMATCH",
                    "Evidence must be an unchanged snapshot from the trusted registry.",
                )
            if item.station_id != station_id or (batch_id is not None and item.batch_id != batch_id):
                raise MetadataRepositoryError(
                    409, "EVIDENCE_SCOPE_MISMATCH", "Evidence must match the exact station and batch scope."
                )
            if item.source_type not in _REAL_SOURCES:
                raise MetadataRepositoryError(
                    409,
                    "EVIDENCE_PRODUCTION_SOURCE_REQUIRED",
                    "TEST_GENERATOR and AI_DERIVED evidence cannot authorize production decisions.",
                )
            if item.quality is not DataQuality.GOOD:
                raise MetadataRepositoryError(
                    409, "EVIDENCE_QUALITY_NOT_GOOD", "Only GOOD evidence may authorize approval."
                )
            if item.effective_correction_invalidates or (
                item.effective_correction_quality is not None
                and item.effective_correction_quality is not DataQuality.GOOD
            ):
                raise MetadataRepositoryError(
                    409,
                    "EVIDENCE_EFFECTIVE_BAD_CORRECTION",
                    "An effective invalidating or non-GOOD correction blocks approval.",
                )
            if (
                item.evidence_class in _OBSERVATION_CLASSES
                and hasattr(self, "_observation_has_blocking_correction_locked")
                and self._observation_has_blocking_correction_locked(item.source_id)
            ):
                raise MetadataRepositoryError(
                    409,
                    "EVIDENCE_EFFECTIVE_BAD_CORRECTION",
                    "The latest approved correction blocks this observation.",
                )
            if item.observed_at is not None and item.observed_at > at + _MAX_EVIDENCE_FUTURE_SKEW:
                raise MetadataRepositoryError(
                    409,
                    "EVIDENCE_FUTURE",
                    "Future-dated evidence cannot authorize a decision or control draft.",
                )
            expires_at = _fresh_until(item)
            if item.evidence_class in _FRESH_EVIDENCE_CLASSES and (expires_at is None or expires_at <= at):
                raise MetadataRepositoryError(
                    409, "EVIDENCE_STALE", "Evidence is outside its approved freshness window."
                )
            if item.evidence_class in {
                EvidenceClass.CALIBRATION,
                EvidenceClass.FEEDER_CALIBRATION,
            } and not self._evidence_calibration_valid(item, at):
                raise MetadataRepositoryError(
                    409, "EVIDENCE_CALIBRATION_INVALID", "A current verified calibration is required."
                )
            if (
                require_device_calibration
                and item.evidence_class in _OBSERVATION_CLASSES
                and item.source_type is EvidenceSourceType.DEVICE
                and not (
                    self._evidence_calibration_valid(item, at)
                    or (item.calibration_id and item.calibration_id in calibration_ids)
                )
            ):
                raise MetadataRepositoryError(
                    409,
                    "EVIDENCE_CALIBRATION_INVALID",
                    "Device observations require a current verified calibration binding.",
                )

    def _validate_advice_for_approval_locked(self, item: DecisionAdviceRecord, at: datetime) -> None:
        station = self._station_locked(item.station_id)
        if station is None:
            raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
        if station.source_type in {"TEST_GENERATOR", "AI_DERIVED"}:
            raise MetadataRepositoryError(
                409,
                "ADVICE_TEST_SOURCE_FORBIDDEN",
                "A test or AI-derived station cannot produce approved production advice.",
            )
        if item.valid_until is None or item.valid_until <= at:
            raise MetadataRepositoryError(
                409, "ADVICE_VALID_UNTIL_REQUIRED", "Approved advice requires a future valid_until."
            )
        if evidence_set_hash(item.evidence) != item.evidence_set_hash:
            raise MetadataRepositoryError(
                409, "EVIDENCE_SET_HASH_MISMATCH", "The frozen advice evidence set changed."
            )
        self._validate_evidence_locked(
            item.evidence,
            station_id=item.station_id,
            batch_id=item.batch_id,
            at=at,
            require_device_calibration=True,
        )
        self._validate_advice_evidence_shape_locked(item)

    @staticmethod
    def _validate_advice_evidence_shape_locked(item: DecisionAdviceRecord) -> None:
        observations = [value for value in item.evidence if value.evidence_class is EvidenceClass.OBSERVATION]
        inspections = [value for value in item.evidence if value.evidence_class is EvidenceClass.INSPECTION]
        evidence_classes = {value.evidence_class for value in item.evidence}
        valid = False
        if item.advice_type == "WATER_QUALITY":
            valid = any(
                value.metric_code is not None and 41200 <= value.metric_code <= 41299
                for value in observations
            )
        elif item.advice_type == "DISEASE":
            valid = any(
                value.inspection_type in {"VIRUS_BACTERIA", "ANTIBIOTIC_FREE", "DRUG_RESIDUE"}
                for value in inspections
            )
        elif item.advice_type == "CROP":
            valid = any(
                value.metric_code is not None
                and (41100 <= value.metric_code <= 41199 or 41300 <= value.metric_code <= 41399)
                for value in observations
            )
        elif item.advice_type == "FEEDING":
            codes = {value.metric_code for value in observations}
            valid = {42402, 42403, 42404} <= codes and any(
                code is not None and 41200 <= code <= 41299 for code in codes
            )
        elif item.advice_type == "RISK":
            valid = len(evidence_classes) >= 2
        elif item.advice_type == "CREDIT_EVIDENCE":
            valid = EvidenceClass.BATCH in evidence_classes and any(
                value.inspection_result_status == "PASS" for value in inspections
            )
        if not valid:
            raise MetadataRepositoryError(
                409,
                "ADVICE_REQUIRED_EVIDENCE_MISSING",
                "The advice type does not have its required trusted evidence combination.",
            )

    def list_advices(self) -> list[DecisionAdviceRecord]:
        with self._lock:
            return deepcopy(sorted(self._advices.values(), key=lambda item: item.advice_id))

    def get_advice(self, advice_id: str) -> DecisionAdviceRecord | None:
        with self._lock:
            return deepcopy(self._advices.get(advice_id))

    def review_advice(
        self,
        advice_id: str,
        *,
        expected_version: int,
        decision: AdviceStatus,
        reviewer_id: str,
        supplied_evidence_set_hash: str,
        comment: str | None,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> DecisionAdviceRecord:
            item = self._advices.get(advice_id)
            if item is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            self._version_guard(item.version, expected_version)
            if item.review_status is not AdviceStatus.PENDING_REVIEW:
                raise MetadataRepositoryError(
                    409, "ADVICE_STATE_CONFLICT", "The advice is no longer pending review."
                )
            if decision not in {AdviceStatus.APPROVED, AdviceStatus.REJECTED}:
                raise MetadataRepositoryError(
                    422, "ADVICE_DECISION_INVALID", "Review decision must be APPROVED or REJECTED."
                )
            if reviewer_id == item.generated_by and not self._admin_can_self_approve(reviewer_id):
                raise MetadataRepositoryError(
                    403, "ADVICE_SELF_REVIEW_FORBIDDEN", "The advice generator cannot review it."
                )
            if at < item.generated_at:
                raise MetadataRepositoryError(
                    409,
                    "ADVICE_REVIEW_TIME_INVALID",
                    "The review cannot precede advice generation.",
                )
            if item.valid_until is not None and item.valid_until <= at:
                raise MetadataRepositoryError(
                    409, "ADVICE_EXPIRED", "Expired advice must transition to EXPIRED."
                )
            if supplied_evidence_set_hash != item.evidence_set_hash:
                raise MetadataRepositoryError(
                    409, "EVIDENCE_SET_HASH_MISMATCH", "The reviewed evidence hash does not match."
                )
            if decision is AdviceStatus.APPROVED:
                self._validate_advice_for_approval_locked(item, at)
            updated = replace(
                item,
                review_status=decision,
                reviewed_by=reviewer_id,
                reviewed_at=at,
                review_comment=comment,
                version=item.version + 1,
            )
            self._advices[item.advice_id] = updated
            return updated

        return self._write(command, operation)

    def expire_advice(
        self,
        advice_id: str,
        *,
        expected_version: int,
        actor_id: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> DecisionAdviceRecord:
            item = self._advices.get(advice_id)
            if item is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            self._version_guard(item.version, expected_version)
            if item.review_status not in {AdviceStatus.PENDING_REVIEW, AdviceStatus.APPROVED}:
                raise MetadataRepositoryError(
                    409, "ADVICE_STATE_CONFLICT", "This advice cannot transition to EXPIRED."
                )
            if item.valid_until is not None and item.valid_until > at:
                raise MetadataRepositoryError(
                    409, "ADVICE_NOT_EXPIRED", "The advice remains within its validity window."
                )
            updated = replace(
                item,
                review_status=AdviceStatus.EXPIRED,
                reviewed_by=item.reviewed_by or actor_id,
                reviewed_at=item.reviewed_at or at,
                version=item.version + 1,
            )
            self._advices[item.advice_id] = updated
            return updated

        return self._write(command, operation)

    def _validate_feeding_evidence_locked(
        self,
        evidence: tuple[Phase4EvidenceRecord, ...],
        *,
        station_id: str,
        batch_id: str,
        at: datetime,
    ) -> dict[EvidenceClass, list[Phase4EvidenceRecord]]:
        self._validate_evidence_locked(
            evidence,
            station_id=station_id,
            batch_id=batch_id,
            at=at,
            require_device_calibration=True,
        )
        grouped: dict[EvidenceClass, list[Phase4EvidenceRecord]] = {}
        for item in evidence:
            grouped.setdefault(item.evidence_class, []).append(item)
        missing = _FEEDING_CLASSES - set(grouped)
        if missing:
            raise MetadataRepositoryError(
                409,
                "FEEDING_SIX_EVIDENCE_CLASSES_REQUIRED",
                "Feeding requires fish count, weight, age, water, climate, and feeder calibration evidence.",
            )
        unexpected = set(grouped) - _FEEDING_CLASSES
        if unexpected:
            raise MetadataRepositoryError(
                422, "FEEDING_EVIDENCE_CLASS_INVALID", "The feeding evidence set contains an invalid class."
            )
        expected_singletons = {
            EvidenceClass.FISH_COUNT: 42403,
            EvidenceClass.FISH_WEIGHT: 42404,
            EvidenceClass.FISH_AGE: 42402,
        }
        for evidence_class, code in expected_singletons.items():
            values = grouped[evidence_class]
            if len(values) != 1 or values[0].metric_code != code:
                raise MetadataRepositoryError(
                    409,
                    "FEEDING_TYPED_EVIDENCE_INVALID",
                    f"{evidence_class.value} must bind exactly one metric {code} fact.",
                )
        water_codes = {item.metric_code for item in grouped[EvidenceClass.WATER_QUALITY]}
        if water_codes != {41202, 41206, 41207, 41208}:
            raise MetadataRepositoryError(
                409,
                "FEEDING_WATER_EVIDENCE_INCOMPLETE",
                "Water evidence must contain exactly pH, DO, ammonia, and nitrite metrics.",
            )
        if any(
            item.source_type is not EvidenceSourceType.DEVICE for item in grouped[EvidenceClass.WATER_QUALITY]
        ):
            raise MetadataRepositoryError(
                409,
                "FEEDING_DEVICE_WATER_REQUIRED",
                "Automatic feeding water gates require real DEVICE observations.",
            )
        if any(
            item.source_type is not EvidenceSourceType.DEVICE
            for evidence_class in (EvidenceClass.FISH_COUNT, EvidenceClass.FISH_WEIGHT)
            for item in grouped[evidence_class]
        ):
            raise MetadataRepositoryError(
                409,
                "FEEDING_DEVICE_BIOLOGY_REQUIRED",
                "The existing production calculation requires DEVICE fish count and weight facts.",
            )
        if any(
            item.metric_code is None or item.metric_code // 100 != 411
            for item in grouped[EvidenceClass.CLIMATE]
        ):
            raise MetadataRepositoryError(
                409, "FEEDING_CLIMATE_EVIDENCE_INVALID", "Climate evidence must use a 411xx metric."
            )
        calibrations = grouped[EvidenceClass.FEEDER_CALIBRATION]
        if len(calibrations) != 1:
            raise MetadataRepositoryError(
                409,
                "FEEDING_CALIBRATION_SINGLE_REQUIRED",
                "Exactly one current feeder calibration is required.",
            )
        return grouped

    @staticmethod
    def _numeric_evidence(item: Phase4EvidenceRecord, name: str) -> float:
        value = item.value
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise MetadataRepositoryError(
                422, "FEEDING_EVIDENCE_VALUE_INVALID", f"{name} evidence must be numeric."
            )
        result = float(value)
        if result <= 0:
            raise MetadataRepositoryError(
                422, "FEEDING_EVIDENCE_VALUE_INVALID", f"{name} evidence must be positive."
            )
        return result

    @staticmethod
    def _telemetry(item: Phase4EvidenceRecord) -> TelemetryReading:
        assert item.metric_code is not None and item.observed_at is not None
        return TelemetryReading(
            telemetry_id=item.source_id,
            code=item.metric_code,
            value=item.value,
            observed_at=item.observed_at,
            quality=item.quality,
            unit=item.unit,
            source_type=item.source_type.value,
        )

    def _ledger_locked(self, station_id: str, batch_id: str, at: datetime) -> FeedingDailyLedgerRecord | None:
        day = at.astimezone(UTC).date()
        return next(
            (
                item
                for item in self._feeding_ledgers.values()
                if item.station_id == station_id and item.batch_id == batch_id and item.ledger_date == day
            ),
            None,
        )

    def list_feeding_plans(self) -> list[FeedingPlanRecord]:
        with self._lock:
            return deepcopy(sorted(self._feeding_plans.values(), key=lambda item: item.plan_id))

    def get_feeding_plan(self, plan_id: str) -> FeedingPlanRecord | None:
        with self._lock:
            return deepcopy(self._feeding_plans.get(plan_id))

    def create_feeding_plan(
        self,
        *,
        station_id: str,
        batch_id: str,
        gateway_code: str,
        species: str,
        growth_stage: str,
        policy_version: str,
        remaining_windows: int,
        machine_and_batch_limit_kg: float,
        evidence_ids: tuple[str, ...],
        valid_until: datetime,
        actor_id: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> FeedingPlanRecord:
            station = self._station_locked(station_id)
            batch = self._batch_locked(batch_id)
            if station is None or batch is None or batch.station_id != station.station_id:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            if (
                StationStatus(station.status) is not StationStatus.ACTIVE
                or BatchStatus(batch.status) is not BatchStatus.ACTIVE
            ):
                raise MetadataRepositoryError(
                    409, "FEEDING_ACTIVE_SCOPE_REQUIRED", "An active station and batch are required."
                )
            if station.source_type in {"TEST_GENERATOR", "AI_DERIVED"}:
                raise MetadataRepositoryError(
                    409,
                    "FEEDING_TEST_SOURCE_FORBIDDEN",
                    "Test-generator or AI-derived station data cannot authorize feeding.",
                )
            gateway = self._gateway_locked(gateway_code)
            if (
                gateway is None
                or gateway.station_id != station.station_id
                or GatewayStatus(gateway.auth_status) is not GatewayStatus.ACTIVE
            ):
                raise MetadataRepositoryError(
                    409,
                    "FEEDING_ACTIVE_GATEWAY_REQUIRED",
                    "The feeding target must be an active gateway in the exact station scope.",
                )
            policy = self._feeding_policy_registry.get((species, growth_stage, policy_version))
            if policy is None:
                raise MetadataRepositoryError(
                    409,
                    "FEEDING_POLICY_NOT_FOUND",
                    "The species/stage policy must exist in the trusted policy registry.",
                )
            evidence = self._resolve_evidence_ids_locked(evidence_ids)
            grouped = self._validate_feeding_evidence_locked(
                evidence, station_id=station.station_id, batch_id=batch.batch_id, at=at
            )
            count_item = grouped[EvidenceClass.FISH_COUNT][0]
            weight_item = grouped[EvidenceClass.FISH_WEIGHT][0]
            age_item = grouped[EvidenceClass.FISH_AGE][0]
            surviving_count = self._numeric_evidence(count_item, "fish count")
            average_weight = self._numeric_evidence(weight_item, "fish weight")
            average_age = self._numeric_evidence(age_item, "fish age")
            ledger = self._ledger_locked(station.station_id, batch.batch_id, at)
            already_committed = (ledger.executed_kg + ledger.reserved_kg) if ledger else 0.0
            try:
                domain = create_feeding_plan(
                    station_id=station.station_id,
                    node_id=gateway.node_id,
                    batch_id=batch.batch_id,
                    policy=policy,
                    surviving_count=surviving_count,
                    average_weight_kg=average_weight,
                    already_fed_today_kg=already_committed,
                    remaining_windows=remaining_windows,
                    machine_and_batch_limit_kg=machine_and_batch_limit_kg,
                    evidence_readings=(self._telemetry(count_item), self._telemetry(weight_item)),
                    water_readings=tuple(
                        self._telemetry(item) for item in grouped[EvidenceClass.WATER_QUALITY]
                    ),
                    valid_until=valid_until,
                    factors=FeedingFactors(),
                    created_at=at,
                )
            except ValueError as exc:
                raise MetadataRepositoryError(
                    409, "FEEDING_DOMAIN_GATE_BLOCKED", "The existing feeding safety rules blocked the plan."
                ) from exc
            item = FeedingPlanRecord(
                plan_id=domain.plan_id,
                station_id=domain.station_id,
                batch_id=domain.batch_id,
                gateway_code=gateway.gateway_code,
                node_id=domain.node_id,
                species=domain.species,
                growth_stage=domain.growth_stage,
                policy_version=domain.policy_version,
                policy_approved_by=str(policy.approved_by),
                base_feed_rate=policy.configured_rate(),
                surviving_count=domain.surviving_count,
                average_weight_kg=domain.average_weight_kg,
                average_age_days=average_age,
                biomass_kg=domain.biomass_kg,
                base_daily_feed_kg=domain.base_daily_feed_kg,
                target_daily_feed_kg=domain.target_daily_feed_kg,
                already_committed_today_kg=already_committed,
                remaining_daily_feed_kg=domain.remaining_daily_feed_kg,
                remaining_windows=domain.remaining_windows,
                machine_and_batch_limit_kg=domain.machine_and_batch_limit_kg,
                target_kg=domain.target_kg,
                factors=domain.factors,
                evidence=deepcopy(evidence),
                evidence_set_hash=evidence_set_hash(evidence),
                created_by=actor_id,
                created_at=at,
                valid_until=valid_until,
            )
            self._feeding_plans[item.plan_id] = item
            return item

        return self._write(command, operation)

    def submit_feeding_plan(
        self,
        plan_id: str,
        *,
        expected_version: int,
        actor_id: str,
        supplied_evidence_set_hash: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> FeedingPlanRecord:
            item = self._feeding_plans.get(plan_id)
            if item is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            self._version_guard(item.version, expected_version)
            if item.created_by != actor_id:
                raise MetadataRepositoryError(
                    403, "FEEDING_PLAN_MAKER_REQUIRED", "Only the plan maker can submit it."
                )
            if item.status is not FeedingPlanStatus.DRAFT:
                raise MetadataRepositoryError(
                    409, "FEEDING_PLAN_STATE_CONFLICT", "Only a DRAFT plan may be submitted."
                )
            if item.valid_until <= at:
                raise MetadataRepositoryError(409, "FEEDING_PLAN_EXPIRED", "The feeding plan has expired.")
            if (
                supplied_evidence_set_hash != item.evidence_set_hash
                or evidence_set_hash(item.evidence) != item.evidence_set_hash
            ):
                raise MetadataRepositoryError(
                    409, "EVIDENCE_SET_HASH_MISMATCH", "The frozen feeding evidence set changed."
                )
            self._validate_feeding_evidence_locked(
                item.evidence, station_id=item.station_id, batch_id=item.batch_id, at=at
            )
            request_id = uuid4().hex
            updated = replace(
                item,
                status=FeedingPlanStatus.PENDING_REVIEW,
                submitted_by=actor_id,
                submitted_at=at,
                review_request_id=request_id,
                version=item.version + 1,
            )
            self._feeding_review_request_scope[request_id] = item.plan_id
            self._feeding_plans[item.plan_id] = updated
            return updated

        return self._write(command, operation)

    def review_feeding_plan(
        self,
        plan_id: str,
        *,
        expected_version: int,
        review_request_id: str,
        decision: FeedingPlanStatus,
        reviewer_id: str,
        supplied_evidence_set_hash: str,
        comment: str | None,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> FeedingPlanRecord:
            item = self._feeding_plans.get(plan_id)
            if item is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            self._version_guard(item.version, expected_version)
            if self._feeding_review_request_scope.get(review_request_id) != item.plan_id:
                raise MetadataRepositoryError(
                    409,
                    "FEEDING_REVIEW_REQUEST_SCOPE_MISMATCH",
                    "The review request is not bound to this exact plan.",
                )
            if review_request_id in self._feeding_review_requests_consumed:
                raise MetadataRepositoryError(
                    409,
                    "FEEDING_REVIEW_REQUEST_ALREADY_CONSUMED",
                    "The review request was already consumed.",
                )
            if item.status is not FeedingPlanStatus.PENDING_REVIEW:
                raise MetadataRepositoryError(
                    409, "FEEDING_PLAN_STATE_CONFLICT", "The plan is not pending review."
                )
            if decision not in {FeedingPlanStatus.APPROVED, FeedingPlanStatus.REJECTED}:
                raise MetadataRepositoryError(
                    422, "FEEDING_REVIEW_DECISION_INVALID", "Decision must be APPROVED or REJECTED."
                )
            if reviewer_id in (item.created_by, item.submitted_by) and not self._admin_can_self_approve(
                reviewer_id
            ):
                raise MetadataRepositoryError(
                    403, "FEEDING_SELF_REVIEW_FORBIDDEN", "The maker cannot review the same plan."
                )
            if (
                supplied_evidence_set_hash != item.evidence_set_hash
                or evidence_set_hash(item.evidence) != item.evidence_set_hash
            ):
                raise MetadataRepositoryError(
                    409, "EVIDENCE_SET_HASH_MISMATCH", "The reviewed evidence hash does not match."
                )
            if decision is FeedingPlanStatus.APPROVED:
                if item.valid_until <= at:
                    raise MetadataRepositoryError(
                        409, "FEEDING_PLAN_EXPIRED", "An expired feeding plan cannot be approved."
                    )
                station = self._station_locked(item.station_id)
                batch = self._batch_locked(item.batch_id)
                if (
                    station is None
                    or batch is None
                    or StationStatus(station.status) is not StationStatus.ACTIVE
                    or BatchStatus(batch.status) is not BatchStatus.ACTIVE
                ):
                    raise MetadataRepositoryError(
                        409, "FEEDING_ACTIVE_SCOPE_REQUIRED", "An active station and batch are required."
                    )
                self._validate_feeding_evidence_locked(
                    item.evidence, station_id=item.station_id, batch_id=item.batch_id, at=at
                )
            updated = replace(
                item,
                status=decision,
                reviewed_by=reviewer_id,
                reviewed_at=at,
                review_comment=comment,
                review_request_consumed_at=at,
                version=item.version + 1,
            )
            self._feeding_review_requests_consumed.add(review_request_id)
            self._feeding_plans[item.plan_id] = updated
            return updated

        return self._write(command, operation)

    @staticmethod
    def _domain_plan(item: FeedingPlanRecord) -> FeedingPlan:
        references = tuple(
            EvidenceReference(
                telemetry_id=evidence.source_id,
                code=int(evidence.metric_code),
                observed_at=evidence.observed_at,
                value=evidence.value,
                quality=evidence.quality,
                unit=evidence.unit,
                source_type=evidence.source_type.value,
            )
            for evidence in item.evidence
            if evidence.evidence_class
            in {
                EvidenceClass.FISH_COUNT,
                EvidenceClass.FISH_WEIGHT,
                EvidenceClass.WATER_QUALITY,
            }
            and evidence.metric_code is not None
            and evidence.observed_at is not None
        )
        return FeedingPlan(
            plan_id=item.plan_id,
            station_id=item.station_id,
            node_id=item.node_id,
            batch_id=item.batch_id,
            species=item.species,
            growth_stage=item.growth_stage,
            policy_version=item.policy_version,
            surviving_count=item.surviving_count,
            average_weight_kg=item.average_weight_kg,
            biomass_kg=item.biomass_kg,
            base_daily_feed_kg=item.base_daily_feed_kg,
            target_daily_feed_kg=item.target_daily_feed_kg,
            already_fed_today_kg=item.already_committed_today_kg,
            remaining_daily_feed_kg=item.remaining_daily_feed_kg,
            remaining_windows=item.remaining_windows,
            machine_and_batch_limit_kg=item.machine_and_batch_limit_kg,
            target_kg=item.target_kg,
            factors=item.factors,
            evidence=references,
            evidence_snapshot_hash=item.evidence_set_hash,
            created_at=item.created_at,
            valid_until=item.valid_until,
            status=FeedingPlanStatus.APPROVED,
            status_actor=item.reviewed_by,
            status_at=item.reviewed_at,
            status_comment=item.review_comment,
        )

    def prepare_feeding_command(
        self,
        plan_id: str,
        *,
        expected_version: int,
        actor_id: str,
        supplied_evidence_set_hash: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> tuple[
            FeedingCommandDraftRecord, FeedingDailyLedgerRecord, FeedingReservationRecord
        ]:
            item = self._feeding_plans.get(plan_id)
            if item is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            self._version_guard(item.version, expected_version)
            if item.status is not FeedingPlanStatus.APPROVED:
                raise MetadataRepositoryError(
                    409, "FEEDING_PLAN_NOT_APPROVED", "Only an approved plan may prepare a command draft."
                )
            if item.review_request_id not in self._feeding_review_requests_consumed:
                raise MetadataRepositoryError(
                    409,
                    "FEEDING_REVIEW_REQUEST_NOT_CONSUMED",
                    "The approved review request was not atomically consumed.",
                )
            if (
                supplied_evidence_set_hash != item.evidence_set_hash
                or evidence_set_hash(item.evidence) != item.evidence_set_hash
            ):
                raise MetadataRepositoryError(
                    409, "EVIDENCE_SET_HASH_MISMATCH", "The frozen feeding evidence set changed."
                )
            if item.valid_until <= at:
                raise MetadataRepositoryError(409, "FEEDING_PLAN_EXPIRED", "The feeding plan has expired.")
            existing = next(
                (value for value in self._feeding_commands.values() if value.plan_id == plan_id), None
            )
            if existing is not None:
                raise MetadataRepositoryError(
                    409, "FEEDING_COMMAND_ALREADY_PREPARED", "This plan already has a command draft."
                )
            station = self._station_locked(item.station_id)
            batch = self._batch_locked(item.batch_id)
            if (
                station is None
                or batch is None
                or StationStatus(station.status) is not StationStatus.ACTIVE
                or BatchStatus(batch.status) is not BatchStatus.ACTIVE
            ):
                raise MetadataRepositoryError(
                    409, "FEEDING_ACTIVE_SCOPE_REQUIRED", "An active station and batch are required."
                )
            gateway = self._gateway_locked(item.gateway_code)
            if (
                gateway is None
                or gateway.station_id != item.station_id
                or GatewayStatus(gateway.auth_status) is not GatewayStatus.ACTIVE
                or gateway.node_id != item.node_id
            ):
                raise MetadataRepositoryError(
                    409,
                    "FEEDING_ACTIVE_GATEWAY_REQUIRED",
                    "The frozen target must still be the same active gateway and node in this station.",
                )
            grouped = self._validate_feeding_evidence_locked(
                item.evidence, station_id=item.station_id, batch_id=item.batch_id, at=at
            )
            if any(
                lock.status is FeedingSafetyLockStatus.ACTIVE
                and lock.station_id == item.station_id
                and (lock.batch_id is None or lock.batch_id == item.batch_id)
                for lock in self._feeding_safety_locks.values()
            ):
                raise MetadataRepositoryError(
                    409,
                    "FEEDING_LOCAL_SAFETY_LOCK_ACTIVE",
                    "A local safety lock blocks new command preparation.",
                )
            ledger = self._ledger_locked(item.station_id, item.batch_id, at)
            if ledger is None:
                ledger = FeedingDailyLedgerRecord(
                    ledger_id=uuid4().hex,
                    station_id=item.station_id,
                    batch_id=item.batch_id,
                    ledger_date=at.astimezone(UTC).date(),
                    daily_limit_kg=item.target_daily_feed_kg,
                )
            committed = ledger.executed_kg + ledger.reserved_kg
            if committed + item.target_kg > ledger.daily_limit_kg + 1e-9:
                raise MetadataRepositoryError(
                    409,
                    "FEEDING_DAILY_LIMIT_EXCEEDED",
                    "Preparing the command would exceed the locked daily ledger limit.",
                )
            calibration_item = grouped[EvidenceClass.FEEDER_CALIBRATION][0]
            water = tuple(self._telemetry(value) for value in grouped[EvidenceClass.WATER_QUALITY])
            try:
                domain_command = build_feeding_command(
                    self._domain_plan(item),
                    current_water_readings=water,
                    calibration=FeederCalibration(
                        machine_id=calibration_item.source_id,
                        version=str(calibration_item.calibration_id),
                        rate_kg_per_sec=float(calibration_item.rate_kg_per_sec),
                        calibrated_at=calibration_item.calibration_valid_from,
                    ),
                    control_context=FeedingControlContext(fed_or_reserved_today_kg=committed),
                    created_at=at,
                )
            except (TypeError, ValueError) as exc:
                raise MetadataRepositoryError(
                    409,
                    "FEEDING_DOMAIN_GATE_BLOCKED",
                    "The existing command-time feeding safety rules blocked preparation.",
                ) from exc
            reservation = FeedingReservationRecord(
                reservation_id=uuid4().hex,
                plan_id=item.plan_id,
                ledger_id=ledger.ledger_id,
                reserved_kg=item.target_kg,
                created_at=at,
            )
            updated_ledger = replace(
                ledger,
                reserved_kg=ledger.reserved_kg + item.target_kg,
                version=ledger.version + (1 if ledger.ledger_id in self._feeding_ledgers else 0),
            )
            draft = FeedingCommandDraftRecord(
                command_id=domain_command.command_id,
                plan_id=item.plan_id,
                node_id=item.node_id,
                duration_sec=domain_command.duration_sec,
                target_kg=item.target_kg,
                calibration_id=str(calibration_item.calibration_id),
                calibration_version=str(calibration_item.calibration_id),
                evidence_set_hash=item.evidence_set_hash,
                reservation_id=reservation.reservation_id,
                created_at=at,
                expires_at=item.valid_until,
                command_status=CommandPreparationStatus.PENDING_NOT_DISPATCHED,
            )
            # All three changes are committed under the repository lock and are
            # followed by the success audit in _write before the lock is released.
            self._feeding_ledgers[updated_ledger.ledger_id] = updated_ledger
            self._feeding_reservations[reservation.reservation_id] = reservation
            self._feeding_commands[draft.command_id] = draft
            return draft, updated_ledger, reservation

        return self._write(command, operation)

    def list_feeding_ledgers(self) -> list[FeedingDailyLedgerRecord]:
        with self._lock:
            return deepcopy(
                sorted(
                    self._feeding_ledgers.values(),
                    key=lambda item: (item.ledger_date, item.station_id, item.batch_id),
                )
            )

    def list_feeding_commands(self) -> list[FeedingCommandDraftRecord]:
        with self._lock:
            return deepcopy(sorted(self._feeding_commands.values(), key=lambda item: item.command_id))

    def list_feeding_safety_locks(self) -> list[FeedingSafetyLockRecord]:
        with self._lock:
            return deepcopy(sorted(self._feeding_safety_locks.values(), key=lambda item: item.lock_id))

    def get_feeding_safety_lock(self, lock_id: str) -> FeedingSafetyLockRecord | None:
        with self._lock:
            return deepcopy(self._feeding_safety_locks.get(lock_id))

    def create_feeding_safety_lock(
        self,
        *,
        station_id: str,
        batch_id: str | None,
        reason: str,
        actor_id: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> FeedingSafetyLockRecord:
            station = self._station_locked(station_id)
            batch = self._batch_locked(batch_id) if batch_id else None
            if station is None or (
                batch_id is not None and (batch is None or batch.station_id != station.station_id)
            ):
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            if any(
                item.status is FeedingSafetyLockStatus.ACTIVE
                and item.station_id == station.station_id
                and item.batch_id == batch_id
                for item in self._feeding_safety_locks.values()
            ):
                raise MetadataRepositoryError(
                    409, "FEEDING_SAFETY_LOCK_ALREADY_ACTIVE", "An equivalent safety lock is already active."
                )
            item = FeedingSafetyLockRecord(
                lock_id=uuid4().hex,
                station_id=station.station_id,
                batch_id=batch.batch_id if batch else None,
                reason=reason,
                created_by=actor_id,
                created_at=at,
            )
            self._feeding_safety_locks[item.lock_id] = item
            return item

        return self._write(command, operation)

    def request_feeding_safety_lock_release(
        self,
        lock_id: str,
        *,
        expected_version: int,
        actor_id: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> FeedingSafetyLockRecord:
            item = self._feeding_safety_locks.get(lock_id)
            if item is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            self._version_guard(item.version, expected_version)
            if item.status is not FeedingSafetyLockStatus.ACTIVE or item.release_request_id is not None:
                raise MetadataRepositoryError(
                    409, "FEEDING_SAFETY_RELEASE_STATE_CONFLICT", "A release cannot be requested now."
                )
            request_id = uuid4().hex
            request_hash = canonical_json_hash(
                {"lock_id": item.lock_id, "version": item.version, "action": "feeding.safety_lock.release"}
            )
            updated = replace(
                item,
                release_request_id=request_id,
                release_request_hash=request_hash,
                release_requested_by=actor_id,
                release_requested_at=at,
                version=item.version + 1,
            )
            self._safety_release_request_scope[request_id] = item.lock_id
            self._feeding_safety_locks[item.lock_id] = updated
            return updated

        return self._write(command, operation)

    def release_feeding_safety_lock(
        self,
        lock_id: str,
        *,
        expected_version: int,
        release_request_id: str,
        supplied_request_hash: str,
        reviewer_id: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> FeedingSafetyLockRecord:
            item = self._feeding_safety_locks.get(lock_id)
            if item is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            self._version_guard(item.version, expected_version)
            if self._safety_release_request_scope.get(release_request_id) != item.lock_id:
                raise MetadataRepositoryError(
                    409, "FEEDING_SAFETY_RELEASE_SCOPE_MISMATCH", "The release request scope is invalid."
                )
            if release_request_id in self._safety_release_requests_consumed:
                raise MetadataRepositoryError(
                    409,
                    "FEEDING_SAFETY_RELEASE_ALREADY_CONSUMED",
                    "The release request was already consumed.",
                )
            if reviewer_id == item.release_requested_by and not self._admin_can_self_approve(reviewer_id):
                raise MetadataRepositoryError(
                    403, "FEEDING_SAFETY_RELEASE_SELF_REVIEW_FORBIDDEN", "The maker cannot release the lock."
                )
            if supplied_request_hash != item.release_request_hash:
                raise MetadataRepositoryError(
                    409, "FEEDING_SAFETY_RELEASE_HASH_MISMATCH", "The release request hash does not match."
                )
            updated = replace(
                item,
                status=FeedingSafetyLockStatus.RELEASED,
                release_request_consumed_at=at,
                released_by=reviewer_id,
                released_at=at,
                version=item.version + 1,
            )
            self._safety_release_requests_consumed.add(release_request_id)
            self._feeding_safety_locks[item.lock_id] = updated
            return updated

        return self._write(command, operation)


__all__ = ["Phase4AiFeedingMixin", "evidence_set_hash"]
