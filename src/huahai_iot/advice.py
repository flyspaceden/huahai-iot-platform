"""Evidence-backed water-quality rules and reviewable decision advice.

The rules in this module are deliberately small and deterministic.  They are
the non-bypassable safety layer in front of any statistical or AI model.  The
thresholds are taken from the user-provided ``412.md`` water-quality document;
the module never rewrites the supplied telemetry readings.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from uuid import uuid4


class AdviceError(ValueError):
    """Base error for invalid advice data or lifecycle operations."""


class InvalidAdviceTransition(AdviceError):
    """Raised when a review status transition is not permitted."""


class DataQuality(StrEnum):
    GOOD = "GOOD"
    SUSPECT = "SUSPECT"
    BAD = "BAD"
    MISSING = "MISSING"


class AdviceStatus(StrEnum):
    PENDING_REVIEW = "PENDING_REVIEW"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"


class AdviceSeverity(StrEnum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


@dataclass(frozen=True, slots=True)
class TelemetryReading:
    """An immutable view of one already-persisted telemetry fact."""

    telemetry_id: str
    code: int
    value: float | int | str | None
    observed_at: datetime
    quality: DataQuality = DataQuality.GOOD
    unit: str | None = None
    source_type: str = "DEVICE"

    def __post_init__(self) -> None:
        if not self.telemetry_id.strip():
            raise AdviceError("telemetry_id is required")
        if not isinstance(self.code, int) or isinstance(self.code, bool):
            raise AdviceError("telemetry code must be an integer")
        if self.observed_at.tzinfo is None:
            raise AdviceError("observed_at must be timezone-aware")
        if not isinstance(self.quality, DataQuality):
            try:
                object.__setattr__(self, "quality", DataQuality(self.quality))
            except ValueError as exc:
                raise AdviceError(f"unknown data quality: {self.quality!r}") from exc


@dataclass(frozen=True, slots=True)
class EvidenceReference:
    """Stable reference to telemetry used by one rule evaluation."""

    telemetry_id: str
    code: int
    observed_at: datetime
    value: float | int | str | None
    quality: DataQuality
    unit: str | None
    source_type: str


@dataclass(frozen=True, slots=True)
class WaterQualityRule:
    code: int
    metric_name: str
    unit: str
    minimum: float | None = None
    maximum: float | None = None
    source_ref: str = "HaaS506ED1/TCP_Test/412.md"


@dataclass(frozen=True, slots=True)
class GateViolation:
    metric_code: int
    metric_name: str
    reason_code: str
    message: str
    source_ref: str
    telemetry_id: str | None = None


@dataclass(frozen=True, slots=True)
class WaterQualityGateResult:
    passed: bool
    evaluated_at: datetime
    violations: tuple[GateViolation, ...]
    evidence: tuple[EvidenceReference, ...]


# Directly sourced from the user-provided 412 indicator document.  Boundary
# values are allowed: the document says DO >= 5, pH 6.5-8.5, ammonia <= 0.5,
# and nitrite <= 0.1.
WATER_QUALITY_RULES: tuple[WaterQualityRule, ...] = (
    WaterQualityRule(41206, "溶解氧(DO)", "mg/L", minimum=5.0),
    WaterQualityRule(41202, "pH值", "-", minimum=6.5, maximum=8.5),
    WaterQualityRule(41207, "氨氮(NH₃-N)", "mg/L", maximum=0.5),
    WaterQualityRule(41208, "亚硝酸盐(NO₂⁻)", "mg/L", maximum=0.1),
)


# The design document treats data older than 1.5 times its documented sampling
# period as delayed.  These limits make the command-time re-check explicit.
DEFAULT_WATER_FRESHNESS: Mapping[int, timedelta] = {
    41206: timedelta(minutes=7, seconds=30),  # 5 min x 1.5
    41202: timedelta(minutes=22, seconds=30),  # 15 min x 1.5
    41207: timedelta(minutes=22, seconds=30),
    41208: timedelta(minutes=22, seconds=30),
}


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise AdviceError("datetime values must be timezone-aware")
    return value.astimezone(UTC)


def _numeric_value(reading: TelemetryReading) -> float | None:
    value = reading.value
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if math.isfinite(result) else None


def _to_evidence(reading: TelemetryReading) -> EvidenceReference:
    return EvidenceReference(
        telemetry_id=reading.telemetry_id,
        code=reading.code,
        observed_at=reading.observed_at,
        value=reading.value,
        quality=reading.quality,
        unit=reading.unit,
        source_type=reading.source_type,
    )


def evaluate_water_quality(
    readings: Iterable[TelemetryReading],
    *,
    evaluated_at: datetime | None = None,
    freshness_limits: Mapping[int, timedelta] | None = DEFAULT_WATER_FRESHNESS,
    max_future_skew: timedelta = timedelta(seconds=30),
) -> WaterQualityGateResult:
    """Evaluate the four mandatory aquaculture water-quality gates.

    If more than one reading for a metric is supplied, only the latest reading
    is used.  Missing, stale, future-dated, non-numeric, or non-GOOD readings
    block the gate.  Input objects and their values are never modified.
    """

    now = _as_utc(evaluated_at or datetime.now(UTC))
    if max_future_skew < timedelta(0):
        raise AdviceError("max_future_skew must be non-negative")
    if freshness_limits is not None and any(limit < timedelta(0) for limit in freshness_limits.values()):
        raise AdviceError("freshness limits must be non-negative")
    latest: dict[int, TelemetryReading] = {}
    for reading in tuple(readings):
        current = latest.get(reading.code)
        if current is None or _as_utc(reading.observed_at) > _as_utc(current.observed_at):
            latest[reading.code] = reading

    violations: list[GateViolation] = []
    evidence: list[EvidenceReference] = []

    for rule in WATER_QUALITY_RULES:
        reading = latest.get(rule.code)
        if reading is None:
            violations.append(
                GateViolation(
                    rule.code,
                    rule.metric_name,
                    "MISSING_READING",
                    f"缺少{rule.metric_name}数据，禁止自动控制",
                    rule.source_ref,
                )
            )
            continue

        evidence.append(_to_evidence(reading))
        if reading.quality is not DataQuality.GOOD:
            violations.append(
                GateViolation(
                    rule.code,
                    rule.metric_name,
                    "QUALITY_NOT_GOOD",
                    f"{rule.metric_name}数据质量为{reading.quality.value}，禁止自动控制",
                    rule.source_ref,
                    reading.telemetry_id,
                )
            )
            continue

        observed_at = _as_utc(reading.observed_at)
        if observed_at - now > max_future_skew:
            violations.append(
                GateViolation(
                    rule.code,
                    rule.metric_name,
                    "FUTURE_READING",
                    f"{rule.metric_name}采集时间显著晚于当前时间",
                    rule.source_ref,
                    reading.telemetry_id,
                )
            )
            continue

        if freshness_limits is not None:
            limit = freshness_limits.get(rule.code)
            if limit is None:
                violations.append(
                    GateViolation(
                        rule.code,
                        rule.metric_name,
                        "MISSING_FRESHNESS_POLICY",
                        f"{rule.metric_name}未配置新鲜度上限",
                        rule.source_ref,
                        reading.telemetry_id,
                    )
                )
                continue
            if now - observed_at > limit:
                violations.append(
                    GateViolation(
                        rule.code,
                        rule.metric_name,
                        "STALE_READING",
                        f"{rule.metric_name}数据已超过新鲜度上限",
                        rule.source_ref,
                        reading.telemetry_id,
                    )
                )
                continue

        numeric = _numeric_value(reading)
        if numeric is None:
            violations.append(
                GateViolation(
                    rule.code,
                    rule.metric_name,
                    "INVALID_NUMERIC_VALUE",
                    f"{rule.metric_name}不是有限数值",
                    rule.source_ref,
                    reading.telemetry_id,
                )
            )
            continue

        if rule.minimum is not None and numeric < rule.minimum:
            violations.append(
                GateViolation(
                    rule.code,
                    rule.metric_name,
                    "BELOW_MINIMUM",
                    f"{rule.metric_name}={numeric:g}{rule.unit}低于下限{rule.minimum:g}{rule.unit}",
                    rule.source_ref,
                    reading.telemetry_id,
                )
            )
        if rule.maximum is not None and numeric > rule.maximum:
            violations.append(
                GateViolation(
                    rule.code,
                    rule.metric_name,
                    "ABOVE_MAXIMUM",
                    f"{rule.metric_name}={numeric:g}{rule.unit}高于上限{rule.maximum:g}{rule.unit}",
                    rule.source_ref,
                    reading.telemetry_id,
                )
            )

    return WaterQualityGateResult(
        passed=not violations,
        evaluated_at=now,
        violations=tuple(violations),
        evidence=tuple(evidence),
    )


def evidence_snapshot_hash(
    evidence: Sequence[EvidenceReference],
    violations: Sequence[GateViolation] = (),
) -> str:
    """Create a reproducible digest without copying or changing source rows."""

    body = {
        "evidence": [
            {
                "telemetry_id": item.telemetry_id,
                "code": item.code,
                "observed_at": _as_utc(item.observed_at).isoformat(),
                "value": item.value,
                "quality": item.quality.value,
                "unit": item.unit,
                "source_type": item.source_type,
            }
            for item in evidence
        ],
        "violations": [
            {
                "metric_code": item.metric_code,
                "reason_code": item.reason_code,
                "telemetry_id": item.telemetry_id,
                "source_ref": item.source_ref,
            }
            for item in violations
        ],
    }
    encoded = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True, slots=True)
class DecisionAdvice:
    advice_id: str
    station_id: str
    batch_id: str | None
    advice_type: str
    severity: AdviceSeverity
    title: str
    content: str
    confidence: float
    rule_version: str
    generated_at: datetime
    valid_from: datetime
    valid_until: datetime
    evidence: tuple[EvidenceReference, ...]
    snapshot_hash: str
    review_status: AdviceStatus = AdviceStatus.PENDING_REVIEW
    reviewer: str | None = None
    reviewed_at: datetime | None = None
    review_comment: str | None = None

    def __post_init__(self) -> None:
        if not self.advice_id.strip() or not self.station_id.strip():
            raise AdviceError("advice_id and station_id are required")
        _as_utc(self.generated_at)
        _as_utc(self.valid_from)
        _as_utc(self.valid_until)
        if not 0.0 <= self.confidence <= 1.0:
            raise AdviceError("confidence must be between 0 and 1")
        if _as_utc(self.valid_until) <= _as_utc(self.valid_from):
            raise AdviceError("valid_until must be later than valid_from")
        if self.review_status in {AdviceStatus.APPROVED, AdviceStatus.REJECTED} and (
            not self.reviewer or self.reviewed_at is None
        ):
            raise AdviceError("reviewed advice requires reviewer and reviewed_at")
        if self.reviewed_at is not None:
            _as_utc(self.reviewed_at)


def create_water_quality_advice(
    *,
    station_id: str,
    batch_id: str | None,
    readings: Iterable[TelemetryReading],
    valid_until: datetime,
    generated_at: datetime | None = None,
    advice_id: str | None = None,
    rule_version: str = "water-gates-412-v1",
) -> DecisionAdvice:
    """Build a reviewable advice record from an immutable evidence snapshot."""

    now = _as_utc(generated_at or datetime.now(UTC))
    gate = evaluate_water_quality(readings, evaluated_at=now)
    if gate.passed:
        severity = AdviceSeverity.INFO
        title = "水质安全闸门通过"
        content = "DO、pH、氨氮和亚硝酸盐当前均通过资料阈值校验。"
        confidence = 1.0
    else:
        threshold_failure = any(
            item.reason_code in {"BELOW_MINIMUM", "ABOVE_MAXIMUM"} for item in gate.violations
        )
        severity = AdviceSeverity.CRITICAL if threshold_failure else AdviceSeverity.WARNING
        title = "暂停自动投喂并复核水质"
        content = "；".join(item.message for item in gate.violations)
        confidence = 1.0 if threshold_failure else 0.8

    return DecisionAdvice(
        advice_id=advice_id or f"adv-{uuid4().hex}",
        station_id=station_id,
        batch_id=batch_id,
        advice_type="WATER_QUALITY",
        severity=severity,
        title=title,
        content=content,
        confidence=confidence,
        rule_version=rule_version,
        generated_at=now,
        valid_from=now,
        valid_until=_as_utc(valid_until),
        evidence=gate.evidence,
        snapshot_hash=evidence_snapshot_hash(gate.evidence, gate.violations),
    )


def review_advice(
    advice: DecisionAdvice,
    *,
    decision: AdviceStatus,
    reviewer: str,
    reviewed_at: datetime | None = None,
    comment: str | None = None,
) -> DecisionAdvice:
    """Return a new reviewed record; the original advice remains unchanged."""

    if advice.review_status is not AdviceStatus.PENDING_REVIEW:
        raise InvalidAdviceTransition(f"cannot review advice in {advice.review_status.value}")
    if decision not in {AdviceStatus.APPROVED, AdviceStatus.REJECTED}:
        raise InvalidAdviceTransition("review decision must be APPROVED or REJECTED")
    if not reviewer.strip():
        raise AdviceError("reviewer is required")
    if (
        decision is AdviceStatus.APPROVED
        and advice.advice_type == "WATER_QUALITY"
        and any(item.source_type != "DEVICE" for item in advice.evidence)
    ):
        raise InvalidAdviceTransition(
            "water-quality advice with non-device evidence cannot be approved"
        )
    when = _as_utc(reviewed_at or datetime.now(UTC))
    if when < _as_utc(advice.generated_at):
        raise InvalidAdviceTransition("review time cannot precede advice generation")
    if when > _as_utc(advice.valid_until):
        raise InvalidAdviceTransition("expired advice cannot be approved or rejected")
    return replace(
        advice,
        review_status=decision,
        reviewer=reviewer,
        reviewed_at=when,
        review_comment=comment,
    )


def expire_advice(advice: DecisionAdvice, *, expired_at: datetime | None = None) -> DecisionAdvice:
    """Return an EXPIRED record once its validity window has elapsed."""

    when = _as_utc(expired_at or datetime.now(UTC))
    if when <= _as_utc(advice.valid_until):
        raise InvalidAdviceTransition("advice is still within its validity window")
    if advice.review_status in {AdviceStatus.REJECTED, AdviceStatus.EXPIRED}:
        raise InvalidAdviceTransition(f"cannot expire advice in {advice.review_status.value}")
    return replace(advice, review_status=AdviceStatus.EXPIRED)


def is_dashboard_visible(advice: DecisionAdvice, *, at: datetime | None = None) -> bool:
    """Only approved, currently valid advice is user-facing."""

    now = _as_utc(at or datetime.now(UTC))
    return advice.review_status is AdviceStatus.APPROVED and _as_utc(advice.valid_from) <= now <= _as_utc(
        advice.valid_until
    )
