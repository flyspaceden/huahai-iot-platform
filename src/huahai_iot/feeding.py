"""Deterministic feeding calculations and a guarded 30212 command builder.

This module implements the design document's controlled-execution boundary:
an explicit, versioned feeding-rate configuration creates a draft plan; a
human reviewer must approve it; and fresh water telemetry must pass the 412
hard gates again immediately before a v2.1 command can be built.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from uuid import uuid4

from .advice import (
    DataQuality,
    EvidenceReference,
    TelemetryReading,
    WaterQualityGateResult,
    evaluate_water_quality,
    evidence_snapshot_hash,
)

MAX_CALIBRATION_AGE = timedelta(days=30)
MAX_COMMAND_DURATION_SECONDS = 3600.0
MAX_CALIBRATION_FUTURE_SKEW = timedelta(seconds=30)


class FeedingError(ValueError):
    """Base error for feeding calculations and lifecycle operations."""


class FeedingConfigurationError(FeedingError):
    """Raised when a required approved parameter or calibration is absent."""


class UnsafeFeedingError(FeedingError):
    """Raised when an automatic feeding action fails a safety control."""


class InvalidFeedingTransition(FeedingError):
    """Raised when a feeding-plan state transition is not allowed."""


class FeedingPlanStatus(StrEnum):
    DRAFT = "DRAFT"
    PENDING_REVIEW = "PENDING_REVIEW"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    DISPATCHED = "DISPATCHED"
    EXECUTING = "EXECUTING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"


@dataclass(frozen=True, slots=True)
class FeedingPolicy:
    """A versioned species/stage rate approved outside the rule engine.

    ``base_feed_rate`` intentionally has no production default.  The 424
    document's 3-5% statement is ambiguous (daily versus per-feeding and no
    species/stage table), so an approved value must be supplied explicitly.
    """

    species: str
    growth_stage: str
    version: str
    base_feed_rate: float | None
    approved_by: str | None = None
    source_ref: str = "species-stage feeding parameter table (pending approval)"

    def __post_init__(self) -> None:
        if not self.species.strip() or not self.growth_stage.strip():
            raise FeedingConfigurationError("species and growth_stage are required")
        if not self.version.strip():
            raise FeedingConfigurationError("feeding policy version is required")
        if self.base_feed_rate is not None and (
            isinstance(self.base_feed_rate, bool)
            or not isinstance(self.base_feed_rate, (int, float))
            or not math.isfinite(float(self.base_feed_rate))
            or not 0.0 < float(self.base_feed_rate) <= 1.0
        ):
            raise FeedingConfigurationError("base_feed_rate must be a finite fraction in (0, 1]")

    def configured_rate(self) -> float:
        if self.base_feed_rate is None:
            raise FeedingConfigurationError(
                "base_feed_rate is not configured; the 424 document's 3-5% "
                "statement cannot be used as an automatic production default"
            )
        if not self.approved_by or not self.approved_by.strip():
            raise FeedingConfigurationError("base_feed_rate requires an approved_by identity")
        return float(self.base_feed_rate)


@dataclass(frozen=True, slots=True)
class FeedingFactors:
    water_temperature: float = 1.0
    dissolved_oxygen: float = 1.0
    water_quality: float = 1.0
    climate: float = 1.0
    feeding_activity: float = 1.0

    def __post_init__(self) -> None:
        for name in (
            "water_temperature",
            "dissolved_oxygen",
            "water_quality",
            "climate",
            "feeding_activity",
        ):
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
                or float(value) < 0.0
            ):
                raise FeedingConfigurationError(f"feeding factor {name} must be a finite non-negative number")

    @property
    def combined(self) -> float:
        return math.prod(
            (
                float(self.water_temperature),
                float(self.dissolved_oxygen),
                float(self.water_quality),
                float(self.climate),
                float(self.feeding_activity),
            )
        )


@dataclass(frozen=True, slots=True)
class FeedingPlan:
    plan_id: str
    station_id: str
    node_id: str
    batch_id: str
    species: str
    growth_stage: str
    policy_version: str
    surviving_count: float
    average_weight_kg: float
    biomass_kg: float
    base_daily_feed_kg: float
    target_daily_feed_kg: float
    already_fed_today_kg: float
    remaining_daily_feed_kg: float
    remaining_windows: int
    machine_and_batch_limit_kg: float
    target_kg: float
    factors: FeedingFactors
    evidence: tuple[EvidenceReference, ...]
    evidence_snapshot_hash: str
    created_at: datetime
    valid_until: datetime
    status: FeedingPlanStatus = FeedingPlanStatus.DRAFT
    status_actor: str | None = None
    status_at: datetime | None = None
    status_comment: str | None = None

    def __post_init__(self) -> None:
        if not all(value.strip() for value in (self.plan_id, self.station_id, self.node_id, self.batch_id)):
            raise FeedingError("plan, station, node, and batch identifiers are required")
        if self.created_at.tzinfo is None or self.valid_until.tzinfo is None:
            raise FeedingError("plan timestamps must be timezone-aware")
        if self.valid_until <= self.created_at:
            raise FeedingError("valid_until must be later than created_at")
        positive_values = {
            "surviving_count": self.surviving_count,
            "average_weight_kg": self.average_weight_kg,
            "biomass_kg": self.biomass_kg,
            "base_daily_feed_kg": self.base_daily_feed_kg,
            "target_daily_feed_kg": self.target_daily_feed_kg,
            "remaining_daily_feed_kg": self.remaining_daily_feed_kg,
            "machine_and_batch_limit_kg": self.machine_and_batch_limit_kg,
            "target_kg": self.target_kg,
        }
        for name, value in positive_values.items():
            if not math.isfinite(float(value)) or float(value) <= 0.0:
                raise FeedingError(f"{name} must be a finite positive number")
        if not math.isfinite(float(self.already_fed_today_kg)) or self.already_fed_today_kg < 0:
            raise FeedingError("already_fed_today_kg must be finite and non-negative")
        if self.remaining_windows <= 0:
            raise FeedingError("remaining_windows must be positive")
        if not math.isclose(
            self.biomass_kg,
            self.surviving_count * self.average_weight_kg,
            rel_tol=1e-9,
            abs_tol=1e-9,
        ):
            raise FeedingError("biomass_kg is inconsistent with count and average weight")
        if self.target_kg > self.remaining_daily_feed_kg + 1e-9:
            raise FeedingError("target_kg exceeds remaining daily feed")
        if self.target_kg > self.machine_and_batch_limit_kg + 1e-9:
            raise FeedingError("target_kg exceeds machine and batch limit")
        if not self.evidence or len(self.evidence_snapshot_hash) != 64:
            raise FeedingError("plan requires evidence and a SHA-256 snapshot hash")
        if self.status is not FeedingPlanStatus.DRAFT and (not self.status_actor or self.status_at is None):
            raise FeedingError("non-DRAFT plans require a status actor and timestamp")


@dataclass(frozen=True, slots=True)
class FeederCalibration:
    machine_id: str
    version: str
    rate_kg_per_sec: float
    calibrated_at: datetime

    def __post_init__(self) -> None:
        if not self.machine_id.strip() or not self.version.strip():
            raise FeedingConfigurationError("machine_id and calibration version are required")
        if self.calibrated_at.tzinfo is None:
            raise FeedingConfigurationError("calibrated_at must be timezone-aware")
        rate = self.rate_kg_per_sec
        if (
            isinstance(rate, bool)
            or not isinstance(rate, (int, float))
            or not math.isfinite(float(rate))
            or float(rate) <= 0.0
        ):
            raise FeedingConfigurationError("rate_kg_per_sec must be a finite positive calibrated value")


@dataclass(frozen=True, slots=True)
class FeedingControlContext:
    """Current daily commitments used for limit and duplicate checks."""

    fed_or_reserved_today_kg: float
    dispatched_plan_ids: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        value = self.fed_or_reserved_today_kg
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
            or float(value) < 0.0
        ):
            raise FeedingError("fed_or_reserved_today_kg must be non-negative")


@dataclass(frozen=True, slots=True)
class FeedingCommand:
    """Internal command record whose wire representation follows v2.1 exactly."""

    command_id: str
    plan_id: str
    node_id: str
    duration_sec: float
    target_kg: float
    calibration_machine_id: str
    calibration_version: str
    water_gate: WaterQualityGateResult
    created_at: datetime
    expires_at: datetime
    code: int = 30212

    def __post_init__(self) -> None:
        if self.code != 30212:
            raise FeedingError("feeding command code must be 30212")
        if not all(
            value.strip()
            for value in (
                self.command_id,
                self.plan_id,
                self.node_id,
                self.calibration_machine_id,
                self.calibration_version,
            )
        ):
            raise FeedingError("command and calibration identifiers are required")
        if (
            not math.isfinite(float(self.duration_sec))
            or self.duration_sec <= 0.0
            or not math.isfinite(float(self.target_kg))
            or self.target_kg <= 0.0
        ):
            raise FeedingError("command duration and target amount must be positive")
        if not self.water_gate.passed:
            raise UnsafeFeedingError("a failed water gate cannot be attached to a command")
        if self.created_at.tzinfo is None or self.expires_at.tzinfo is None:
            raise FeedingError("command timestamps must be timezone-aware")
        if self.expires_at <= self.created_at:
            raise FeedingError("command must expire after it is created")

    def to_protocol_message(self) -> dict[str, object]:
        """Return a new JSON-ready message without unapproved wire fields.

        In particular, ``target_kg``, command IDs, plan IDs, and calibration
        metadata remain in the internal PostgreSQL record; v2.1 currently only
        permits ``node_id`` and ``duration_sec`` in the command data.
        """

        duration: int | float = (
            int(self.duration_sec) if self.duration_sec.is_integer() else self.duration_sec
        )
        return {
            "code": self.code,
            "type": "json",
            "data": {"node_id": self.node_id, "duration_sec": duration},
        }


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise FeedingError("datetime values must be timezone-aware")
    return value.astimezone(UTC)


def _require_finite_non_negative(name: str, value: float) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
        or float(value) < 0.0
    ):
        raise FeedingError(f"{name} must be a finite non-negative number")
    return float(value)


def calculate_biomass_kg(surviving_count: float, average_weight_kg: float) -> float:
    """Calculate standing biomass from 42403 and 42404 facts."""

    count = _require_finite_non_negative("surviving_count", surviving_count)
    weight = _require_finite_non_negative("average_weight_kg", average_weight_kg)
    if count <= 0.0 or weight <= 0.0:
        raise UnsafeFeedingError("surviving_count and average_weight_kg must be positive")
    return count * weight


def _evidence_from_readings(
    readings: Iterable[TelemetryReading],
) -> tuple[EvidenceReference, ...]:
    refs: list[EvidenceReference] = []
    for reading in tuple(readings):
        if reading.quality is not DataQuality.GOOD:
            raise UnsafeFeedingError(f"telemetry {reading.telemetry_id} has {reading.quality.value} quality")
        if reading.source_type != "DEVICE":
            raise UnsafeFeedingError(
                f"telemetry {reading.telemetry_id} has non-device source "
                f"{reading.source_type}; it cannot authorize automatic feeding"
            )
        refs.append(
            EvidenceReference(
                telemetry_id=reading.telemetry_id,
                code=reading.code,
                observed_at=reading.observed_at,
                value=reading.value,
                quality=reading.quality,
                unit=reading.unit,
                source_type=reading.source_type,
            )
        )
    if not refs:
        raise UnsafeFeedingError("at least one evidence reading is required")
    return tuple(refs)


def _validate_biological_values_match_evidence(
    readings: tuple[TelemetryReading, ...],
    *,
    surviving_count: float,
    average_weight_kg: float,
) -> None:
    """Prevent caller-provided calculation values from diverging from evidence."""

    expected = {42403: float(surviving_count), 42404: float(average_weight_kg)}
    latest: dict[int, TelemetryReading] = {}
    for reading in readings:
        if reading.code not in expected:
            continue
        current = latest.get(reading.code)
        if current is None or reading.observed_at > current.observed_at:
            latest[reading.code] = reading

    for code, calculated_value in expected.items():
        reading = latest.get(code)
        if reading is None:
            raise UnsafeFeedingError(f"missing biological evidence for code {code}")
        value = reading.value
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            raise UnsafeFeedingError(f"biological evidence {code} is not numeric")
        if not math.isclose(float(value), calculated_value, rel_tol=1e-9, abs_tol=1e-9):
            raise UnsafeFeedingError(f"calculation value for {code} does not match its telemetry evidence")


def create_feeding_plan(
    *,
    station_id: str,
    node_id: str,
    batch_id: str,
    policy: FeedingPolicy,
    surviving_count: float,
    average_weight_kg: float,
    already_fed_today_kg: float,
    remaining_windows: int,
    machine_and_batch_limit_kg: float,
    evidence_readings: Iterable[TelemetryReading],
    water_readings: Iterable[TelemetryReading],
    valid_until: datetime,
    factors: FeedingFactors | None = None,
    created_at: datetime | None = None,
    plan_id: str | None = None,
) -> FeedingPlan:
    """Create a DRAFT plan using an explicit approved rate configuration."""

    now = _as_utc(created_at or datetime.now(UTC))
    rate = policy.configured_rate()
    if isinstance(remaining_windows, bool) or not isinstance(remaining_windows, int):
        raise FeedingError("remaining_windows must be an integer")
    if remaining_windows <= 0:
        raise UnsafeFeedingError("remaining_windows must be positive")

    already_fed = _require_finite_non_negative("already_fed_today_kg", already_fed_today_kg)
    machine_limit = _require_finite_non_negative("machine_and_batch_limit_kg", machine_and_batch_limit_kg)
    if machine_limit <= 0.0:
        raise UnsafeFeedingError("machine_and_batch_limit_kg must be positive")

    evidence_tuple = tuple(evidence_readings)
    evidence = _evidence_from_readings(evidence_tuple)
    required_biological_codes = {42403, 42404}
    evidence_codes = {item.code for item in evidence}
    missing_codes = required_biological_codes - evidence_codes
    if missing_codes:
        raise UnsafeFeedingError(
            "missing biological evidence for codes " + ", ".join(str(code) for code in sorted(missing_codes))
        )
    _validate_biological_values_match_evidence(
        evidence_tuple,
        surviving_count=surviving_count,
        average_weight_kg=average_weight_kg,
    )

    water_tuple = tuple(water_readings)
    proposal_gate = evaluate_water_quality(water_tuple, evaluated_at=now)
    if not proposal_gate.passed:
        reasons = ", ".join(item.reason_code for item in proposal_gate.violations)
        raise UnsafeFeedingError(f"water-quality gate blocked plan creation: {reasons}")
    if any(item.source_type != "DEVICE" for item in proposal_gate.evidence):
        raise UnsafeFeedingError(
            "water-quality evidence must come from DEVICE observations before "
            "a feeding plan can be created"
        )

    biomass = calculate_biomass_kg(surviving_count, average_weight_kg)
    factors_value = factors or FeedingFactors()
    base_daily = biomass * rate
    target_daily = base_daily * factors_value.combined
    remaining_daily = max(target_daily - already_fed, 0.0)
    if remaining_daily <= 0.0:
        raise UnsafeFeedingError("the configured daily feeding target is exhausted")
    target_kg = min(remaining_daily / remaining_windows, machine_limit)
    if target_kg <= 0.0:
        raise UnsafeFeedingError("calculated single-plan amount must be positive")

    combined_evidence = evidence + proposal_gate.evidence
    return FeedingPlan(
        plan_id=plan_id or f"feed-plan-{uuid4().hex}",
        station_id=station_id,
        node_id=node_id,
        batch_id=batch_id,
        species=policy.species,
        growth_stage=policy.growth_stage,
        policy_version=policy.version,
        surviving_count=float(surviving_count),
        average_weight_kg=float(average_weight_kg),
        biomass_kg=biomass,
        base_daily_feed_kg=base_daily,
        target_daily_feed_kg=target_daily,
        already_fed_today_kg=already_fed,
        remaining_daily_feed_kg=remaining_daily,
        remaining_windows=remaining_windows,
        machine_and_batch_limit_kg=machine_limit,
        target_kg=target_kg,
        factors=factors_value,
        evidence=combined_evidence,
        evidence_snapshot_hash=evidence_snapshot_hash(combined_evidence),
        created_at=now,
        valid_until=_as_utc(valid_until),
    )


_ALLOWED_TRANSITIONS: dict[FeedingPlanStatus, frozenset[FeedingPlanStatus]] = {
    FeedingPlanStatus.DRAFT: frozenset({FeedingPlanStatus.PENDING_REVIEW, FeedingPlanStatus.CANCELLED}),
    FeedingPlanStatus.PENDING_REVIEW: frozenset(
        {
            FeedingPlanStatus.APPROVED,
            FeedingPlanStatus.REJECTED,
            FeedingPlanStatus.CANCELLED,
            FeedingPlanStatus.EXPIRED,
        }
    ),
    FeedingPlanStatus.APPROVED: frozenset(
        {
            FeedingPlanStatus.DISPATCHED,
            FeedingPlanStatus.CANCELLED,
            FeedingPlanStatus.EXPIRED,
        }
    ),
    FeedingPlanStatus.DISPATCHED: frozenset(
        {
            FeedingPlanStatus.EXECUTING,
            FeedingPlanStatus.FAILED,
            FeedingPlanStatus.CANCELLED,
            FeedingPlanStatus.EXPIRED,
        }
    ),
    FeedingPlanStatus.EXECUTING: frozenset(
        {
            FeedingPlanStatus.SUCCEEDED,
            FeedingPlanStatus.FAILED,
            FeedingPlanStatus.CANCELLED,
        }
    ),
}


def transition_feeding_plan(
    plan: FeedingPlan,
    *,
    target: FeedingPlanStatus,
    actor: str,
    at: datetime | None = None,
    comment: str | None = None,
) -> FeedingPlan:
    """Return a new plan record after validating its lifecycle transition."""

    allowed = _ALLOWED_TRANSITIONS.get(plan.status, frozenset())
    if target not in allowed:
        raise InvalidFeedingTransition(
            f"cannot transition feeding plan from {plan.status.value} to {target.value}"
        )
    if not actor.strip():
        raise FeedingError("transition actor is required")
    when = _as_utc(at or datetime.now(UTC))
    if (
        target is FeedingPlanStatus.APPROVED
        and plan.status_actor is not None
        and actor == plan.status_actor
    ):
        raise InvalidFeedingTransition(
            "feeding plan approver must differ from the submitting actor"
        )
    if target is FeedingPlanStatus.APPROVED and when > _as_utc(plan.valid_until):
        raise InvalidFeedingTransition("an expired plan cannot be approved")
    return replace(
        plan,
        status=target,
        status_actor=actor,
        status_at=when,
        status_comment=comment,
    )


def build_feeding_command(
    plan: FeedingPlan,
    *,
    current_water_readings: Iterable[TelemetryReading],
    calibration: FeederCalibration,
    control_context: FeedingControlContext,
    created_at: datetime | None = None,
    command_id: str | None = None,
) -> FeedingCommand:
    """Convert an approved plan to a guarded v2.1 30212 command record.

    This function intentionally does not dispatch the message or transition the
    plan to DISPATCHED.  Persisting the command and successfully sending it are
    separate auditable operations owned by the control service.
    """

    now = _as_utc(created_at or datetime.now(UTC))
    if plan.status is not FeedingPlanStatus.APPROVED:
        raise UnsafeFeedingError("only an APPROVED plan can produce a command")
    if now >= _as_utc(plan.valid_until):
        raise UnsafeFeedingError("approved feeding plan has expired")
    if plan.plan_id in control_context.dispatched_plan_ids:
        raise UnsafeFeedingError("feeding plan has already produced a dispatched command")

    calibrated_at = _as_utc(calibration.calibrated_at)
    if calibrated_at - now > MAX_CALIBRATION_FUTURE_SKEW:
        raise FeedingConfigurationError("feeder calibration is future-dated")
    if now - calibrated_at > MAX_CALIBRATION_AGE:
        raise FeedingConfigurationError("feeder calibration is older than 30 days")

    if float(control_context.fed_or_reserved_today_kg) + 1e-9 < plan.already_fed_today_kg:
        raise UnsafeFeedingError("control context is older than the plan's already-fed snapshot")

    committed_after_command = float(control_context.fed_or_reserved_today_kg) + plan.target_kg
    if committed_after_command > plan.target_daily_feed_kg + 1e-9:
        raise UnsafeFeedingError("command would exceed the configured daily target")

    gate = evaluate_water_quality(current_water_readings, evaluated_at=now)
    if not gate.passed:
        reasons = ", ".join(item.reason_code for item in gate.violations)
        raise UnsafeFeedingError(f"command-time water-quality re-check failed: {reasons}")
    if any(item.source_type != "DEVICE" for item in gate.evidence):
        raise UnsafeFeedingError(
            "command-time water-quality evidence must come from DEVICE observations"
        )

    duration_sec = round(plan.target_kg / float(calibration.rate_kg_per_sec), 6)
    if duration_sec <= 0.0 or not math.isfinite(duration_sec):
        raise FeedingConfigurationError("calibration produced an invalid duration")
    if duration_sec > MAX_COMMAND_DURATION_SECONDS:
        raise UnsafeFeedingError(
            "calibrated command duration exceeds the 3600-second safety limit"
        )

    return FeedingCommand(
        command_id=command_id or f"feed-cmd-{uuid4().hex}",
        plan_id=plan.plan_id,
        node_id=plan.node_id,
        duration_sec=duration_sec,
        target_kg=plan.target_kg,
        calibration_machine_id=calibration.machine_id,
        calibration_version=calibration.version,
        water_gate=gate,
        created_at=now,
        expires_at=_as_utc(plan.valid_until),
    )
