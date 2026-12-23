"""Domain records for the isolated administration service.

The records deliberately contain no persistence details.  PostgreSQL can
replace the in-memory repository without changing the API or authorization
service contracts.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from zoneinfo import ZoneInfo

from huahai_iot.advice import AdviceSeverity, AdviceStatus, DataQuality
from huahai_iot.feeding import FeedingFactors, FeedingPlanStatus

CHINA = ZoneInfo("Asia/Shanghai")


class SystemRole(StrEnum):
    PLATFORM_SUPER_ADMIN = "PLATFORM_SUPER_ADMIN"
    ORG_ADMIN = "ORG_ADMIN"
    STATION_OPERATOR = "STATION_OPERATOR"
    INSPECTOR = "INSPECTOR"
    AI_ANALYST = "AI_ANALYST"
    REVIEWER = "REVIEWER"
    CONTROL_OPERATOR = "CONTROL_OPERATOR"
    AUDITOR = "AUDITOR"
    VIEWER = "VIEWER"


SYSTEM_ROLES = tuple(SystemRole)
GLOBAL_READ_ROLES = frozenset({SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.AUDITOR})
MFA_REQUIRED_ROLES = frozenset(
    {
        SystemRole.PLATFORM_SUPER_ADMIN,
        SystemRole.ORG_ADMIN,
        SystemRole.REVIEWER,
        SystemRole.CONTROL_OPERATOR,
    }
)


class UserStatus(StrEnum):
    PENDING = "PENDING"
    ACTIVE = "ACTIVE"
    LOCKED = "LOCKED"
    DISABLED = "DISABLED"


class DataTruth(StrEnum):
    TEST_ONLY = "TEST_ONLY"
    FIELD_UNVERIFIED = "FIELD_UNVERIFIED"
    FIELD_VERIFIED = "FIELD_VERIFIED"


class OrganizationStatus(StrEnum):
    INACTIVE = "INACTIVE"
    ACTIVE = "ACTIVE"
    SUSPENDED = "SUSPENDED"


class StationStatus(StrEnum):
    INACTIVE = "INACTIVE"
    ACTIVE = "ACTIVE"
    MAINTENANCE = "MAINTENANCE"


class GatewayStatus(StrEnum):
    PENDING = "PENDING"
    ACTIVE = "ACTIVE"
    QUARANTINED = "QUARANTINED"
    REVOKED = "REVOKED"


class SensorStatus(StrEnum):
    INACTIVE = "INACTIVE"
    ACTIVE = "ACTIVE"
    CALIBRATION_DUE = "CALIBRATION_DUE"
    FAULT = "FAULT"


class BatchStatus(StrEnum):
    PLANNED = "PLANNED"
    ACTIVE = "ACTIVE"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"


class InspectionStatus(StrEnum):
    PENDING = "PENDING"
    PASS = "PASS"
    FAIL = "FAIL"
    INCONCLUSIVE = "INCONCLUSIVE"
    CANCELLED = "CANCELLED"


class AttachmentStatus(StrEnum):
    QUARANTINED = "QUARANTINED"
    CLEARED = "CLEARED"
    REJECTED = "REJECTED"


class AlertStatus(StrEnum):
    OPEN = "OPEN"
    ACKNOWLEDGED = "ACKNOWLEDGED"
    RESOLVED = "RESOLVED"
    SUPPRESSED = "SUPPRESSED"


class ChangeRequestStatus(StrEnum):
    DRAFT = "DRAFT"
    PENDING_REVIEW = "PENDING_REVIEW"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"
    APPLIED = "APPLIED"


class EvidenceClass(StrEnum):
    """Closed evidence vocabulary used by the Phase 4 memory slice."""

    OBSERVATION = "OBSERVATION"
    INSPECTION = "INSPECTION"
    CALIBRATION = "CALIBRATION"
    BATCH = "BATCH"
    FISH_COUNT = "FISH_COUNT"
    FISH_WEIGHT = "FISH_WEIGHT"
    FISH_AGE = "FISH_AGE"
    WATER_QUALITY = "WATER_QUALITY"
    CLIMATE = "CLIMATE"
    FEEDER_CALIBRATION = "FEEDER_CALIBRATION"


class EvidenceSourceType(StrEnum):
    DEVICE = "DEVICE"
    LAB = "LAB"
    MANUAL = "MANUAL"
    TEST_GENERATOR = "TEST_GENERATOR"
    AI_DERIVED = "AI_DERIVED"


class CommandPreparationStatus(StrEnum):
    PENDING_NOT_DISPATCHED = "PENDING_NOT_DISPATCHED"


class FeedingSafetyLockStatus(StrEnum):
    ACTIVE = "ACTIVE"
    RELEASED = "RELEASED"


class TelemetryCorrectionType(StrEnum):
    INVALIDATE = "INVALIDATE"
    RECLASSIFY_QUALITY = "RECLASSIFY_QUALITY"
    REPLACE_DISPLAY_VALUE = "REPLACE_DISPLAY_VALUE"


class TelemetryCorrectionOperation(StrEnum):
    APPLY = "APPLY"
    REVOKE = "REVOKE"


class TelemetryCorrectionStatus(StrEnum):
    PENDING_REVIEW = "PENDING_REVIEW"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"


class MetricDirectionDomain(StrEnum):
    DISPLAY = "DISPLAY"
    CONTROL = "CONTROL"
    STATION_REPORT = "STATION_REPORT"
    TERMINAL_REPORT = "TERMINAL_REPORT"


class MetricChangeAction(StrEnum):
    ADD = "ADD"
    CHANGE = "CHANGE"
    DEPRECATE = "DEPRECATE"


class AdminJobType(StrEnum):
    AUDIT_EXPORT = "AUDIT_EXPORT"
    TEST_DATA_CLEANUP = "TEST_DATA_CLEANUP"


class AdminJobStatus(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"


@dataclass(frozen=True, slots=True)
class AdminUser:
    user_id: str
    login_name: str
    display_name: str
    password_hash: str
    roles: frozenset[SystemRole]
    organization_scopes: frozenset[str] = frozenset()
    station_scopes: frozenset[str] = frozenset()
    status: UserStatus = UserStatus.ACTIVE
    totp_secret: str | None = None
    mfa_enabled: bool = False
    last_accepted_totp_counter: int = -1
    version: int = 1
    role_valid_until: tuple[tuple[SystemRole, datetime], ...] = ()
    organization_scope_valid_until: tuple[tuple[str, datetime], ...] = ()
    station_scope_valid_until: tuple[tuple[str, datetime], ...] = ()
    station_scope_restricted: bool = False

    @property
    def has_station_scope_limit(self) -> bool:
        # 授权全部到期后仍保留“受基地限制”，不能退化为组织内无限制。
        return self.station_scope_restricted or bool(self.station_scopes or self.station_scope_valid_until)

    @property
    def requires_mfa(self) -> bool:
        return self.mfa_enabled or bool(self.roles & MFA_REQUIRED_ROLES)

    @property
    def has_global_read_scope(self) -> bool:
        return bool(self.roles & GLOBAL_READ_ROLES)


@dataclass(frozen=True, slots=True)
class ManagedUserRecord:
    """Safe management projection; authentication secrets never enter API responses."""

    user_id: str
    login_name: str
    display_name: str
    status: UserStatus
    mfa_status: str
    roles: frozenset[SystemRole] = frozenset()
    organization_scopes: frozenset[str] = frozenset()
    station_scopes: frozenset[str] = frozenset()
    version: int = 1


@dataclass(frozen=True, slots=True)
class OrganizationRecord:
    organization_id: str
    name: str
    status: str
    data_truth: DataTruth
    source_type: str
    truth_label: str
    field_telemetry_verified: bool
    credit_subject_ref: str | None = None
    version: int = 1
    business_type: str = "AQUACULTURE"


@dataclass(frozen=True, slots=True)
class StationRecord:
    station_id: str
    organization_id: str
    station_code: str
    name: str
    status: str
    source_type: str
    data_truth: DataTruth
    truth_label: str
    field_telemetry_verified: bool
    gateway_count: int = 0
    sensor_count: int = 0
    batch_count: int = 0
    station_type: str = "MIXED"
    subtype: str | None = None
    province: str | None = None
    city: str | None = None
    district: str | None = None
    address_detail: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    version: int = 1
    demo_capabilities: list[dict[str, object]] = field(default_factory=list)
    remote_monitoring: dict[str, object] | None = None
    selection_only: bool = False


@dataclass(frozen=True, slots=True)
class GatewayRecord:
    gateway_id: str
    station_id: str
    gateway_code: str
    node_id: str
    serial_no: str | None = None
    firmware_version: str | None = None
    auth_status: GatewayStatus = GatewayStatus.PENDING
    version: int = 1
    display_name: str | None = None
    install_position: str | None = None


@dataclass(frozen=True, slots=True)
class GatewayCredentialRecord:
    credential_id: str
    gateway_id: str
    version_no: int
    credential_hash: str
    hash_key_version: str
    valid_from: datetime
    valid_until: datetime | None
    created_by: str
    revoked_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class SensorRecord:
    sensor_id: str
    gateway_id: str
    sensor_code: str
    metric_code: int
    modbus_address: int | None = None
    install_position: str | None = None
    status: SensorStatus = SensorStatus.INACTIVE
    version: int = 1


@dataclass(frozen=True, slots=True)
class SensorCalibrationRecord:
    calibration_id: str
    sensor_id: str
    version_no: int
    version_label: str
    parameters: dict[str, object]
    calibrated_by: str
    calibrated_at: datetime
    valid_from: datetime
    due_at: datetime | None
    source_type: str
    calibration_purpose: str
    quality_status: str
    evidence_hash: str
    created_by: str
    revoked_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ProductionBatchRecord:
    batch_id: str
    station_id: str
    batch_code: str
    commodity: str
    planned_started_at: datetime | None
    status: BatchStatus = BatchStatus.PLANNED
    source_type: str = "ADMIN_MANAGED"
    version: int = 1
    farm_managed: bool = False


@dataclass(frozen=True, slots=True)
class InspectionRecord:
    inspection_id: str
    batch_id: str
    revision_no: int
    status: InspectionStatus
    result_payload: dict[str, object]
    payload_hash: str
    created_by: str
    source_type: str
    created_at: datetime
    finalized_at: datetime | None = None
    finalized_by: str | None = None
    version: int = 1
    original_inspection_id: str | None = None
    supersedes_inspection_id: str | None = None
    cancelled_at: datetime | None = None
    cancelled_by: str | None = None
    cancellation_reason: str | None = None


@dataclass(frozen=True, slots=True)
class InspectionAttachmentRecord:
    attachment_id: str
    inspection_id: str
    filename: str
    content_type: str
    byte_size: int
    sha256: str
    storage_status: AttachmentStatus
    created_by: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class AlertRecord:
    alert_id: str
    station_id: str
    alert_code: str
    severity: str
    message: str
    source_type: str
    status: AlertStatus = AlertStatus.OPEN
    acknowledged_by: str | None = None
    acknowledged_at: datetime | None = None
    resolved_by: str | None = None
    resolved_at: datetime | None = None
    suppressed_by: str | None = None
    suppressed_at: datetime | None = None
    disposition_conclusion: str | None = None
    disposition_evidence_ref: str | None = None
    version: int = 1


@dataclass(frozen=True, slots=True)
class MetricDefinitionRecord:
    code: int
    name: str
    unit: str | None
    value_type: str = "NUMBER"
    registry_status: str = "ACTIVE"


@dataclass(frozen=True, slots=True)
class ObservationFactRecord:
    """Immutable management-side reference to an already persisted observation.

    This memory record is a test adapter snapshot.  It does not write either
    PostgreSQL ``observation_events`` or TDengine telemetry.
    """

    event_id: str
    ingest_message_id: str
    station_id: str
    gateway_id: str | None
    sensor_id: str | None
    metric_code: int
    observed_at: datetime
    value_text: str
    source_type: str
    quality: DataQuality
    time_source: str
    trace_id: str
    import_batch: str | None = None
    metadata: dict[str, object] | None = None
    version: int = 1
    field_verified: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.quality, DataQuality):
            object.__setattr__(self, "quality", DataQuality(self.quality))
        if self.observed_at.tzinfo is None or self.observed_at.utcoffset() is None:
            raise ValueError("observation time must be timezone-aware")
        identifiers = (
            self.event_id,
            self.ingest_message_id,
            self.station_id,
            self.trace_id,
        )
        if not all(value.strip() for value in identifiers):
            raise ValueError("observation identifiers must not be empty")
        if not 10_000 <= self.metric_code <= 99_999:
            raise ValueError("observation metric code must be five digits")
        if self.version < 1:
            raise ValueError("observation version must be positive")


@dataclass(frozen=True, slots=True)
class TelemetryCorrectionRecord:
    correction_id: str
    observation_event_id: str
    ingest_message_id: str
    station_id: str
    sensor_id: str | None
    metric_code: int
    observed_at: datetime
    original_value: str
    original_source_type: str
    original_quality: DataQuality
    original_trace_id: str
    correction_type: TelemetryCorrectionType
    operation: TelemetryCorrectionOperation
    replacement_quality: DataQuality | None
    corrected_value: str | None
    reason: str
    evidence_hash: str
    supersedes_correction_id: str | None
    revokes_correction_id: str | None
    target_object_hash: str
    payload_hash: str
    scope_hash: str
    base_version: int
    submitted_leaf_hash: str
    status: TelemetryCorrectionStatus
    submitted_by: str
    created_at: datetime
    approved_by: str | None = None
    reviewed_at: datetime | None = None
    review_request_consumed_at: datetime | None = None
    version: int = 1


@dataclass(frozen=True, slots=True)
class MetricVersionRecord:
    code: int
    version_no: int
    direction_domain: MetricDirectionDomain
    name: str
    unit: str | None
    value_type: str
    recommended_interval_seconds: int | None
    display_interval_seconds: int | None
    valid_min: float | None
    valid_max: float | None
    allowed_station_types: tuple[str, ...]
    registry_status: str
    protocol_version: str
    metadata: dict[str, object]
    source_document_ref: str
    compatibility_plan: str | None
    snapshot_hash: str
    production_eligible: bool
    effective: bool
    created_by: str | None
    created_at: datetime
    status: str = "EFFECTIVE"


@dataclass(frozen=True, slots=True)
class MetricChangeReviewRecord:
    reviewer_id: str
    decision: str
    payload_hash: str
    object_hash: str
    scope_hash: str
    base_version: int
    reviewed_at: datetime


@dataclass(frozen=True, slots=True)
class MetricChangeRequestRecord:
    request_id: str
    action: MetricChangeAction
    code: int
    direction_domain: MetricDirectionDomain
    proposed_version: MetricVersionRecord
    base_version: int
    payload_hash: str
    object_hash: str
    scope_hash: str
    status: ChangeRequestStatus
    submitted_by: str
    submitted_at: datetime
    review: MetricChangeReviewRecord | None = None
    applied_by: str | None = None
    applied_at: datetime | None = None
    application_result_hash: str | None = None
    application_consumed_at: datetime | None = None
    version: int = 1


@dataclass(frozen=True, slots=True)
class ExportArtifactRecord:
    manifest: dict[str, object]
    manifest_sha256: str
    classification: str
    production_attestation_eligible: bool
    oss_upload_status: str = "NOT_ATTEMPTED"
    signature_status: str = "NOT_CONFIGURED"
    oss_object_ref: str | None = None
    signature: str | None = None


@dataclass(frozen=True, slots=True)
class TdCleanupPlanRecord:
    organization_id: str
    station_id: str
    gateway_id: str
    sensor_id: str
    metric_code: int
    time_from: datetime
    time_to: datetime
    source_type: str
    trace_id: str | None
    import_batch: str | None
    plan_hash: str
    dry_run_counts: dict[str, int]
    execution_registered: bool = False
    destructive_statement_generated: bool = False


@dataclass(frozen=True, slots=True)
class AdminJobRecord:
    job_id: str
    job_type: AdminJobType
    organization_id: str | None
    station_id: str | None
    input_hash: str
    plan_hash: str | None
    status: AdminJobStatus
    created_by: str
    created_at: datetime
    artifact: ExportArtifactRecord | None = None
    cleanup_plan: TdCleanupPlanRecord | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error_code: str | None = None
    attempts: int = 0
    version: int = 1


@dataclass(frozen=True, slots=True)
class ChangeRequestReview:
    review_id: str
    reviewer_id: str
    decision: str
    action: str
    object_type: str
    object_id: str
    base_version: int | None
    payload_hash: str
    scope_hash: str
    object_hash: str
    reviewed_at: datetime


@dataclass(frozen=True, slots=True)
class ChangeRequestRecord:
    request_id: str
    action: str
    object_type: str
    object_id: str
    organization_id: str | None
    station_id: str | None
    payload: dict[str, object]
    payload_hash: str
    scope_hash: str
    object_hash: str
    base_version: int | None
    status: ChangeRequestStatus
    created_by: str
    expires_at: datetime
    version: int = 1
    submitted_at: datetime | None = None
    applied_at: datetime | None = None
    applied_by: str | None = None
    reviews: tuple[ChangeRequestReview, ...] = ()
    intended_applier_id: str | None = None
    plan_hash: str | None = None


@dataclass(frozen=True, slots=True)
class Phase4EvidenceRecord:
    """A typed, immutable reference to one already persisted fact.

    The memory adapter stores only a snapshot/reference.  It does not claim to
    be the PostgreSQL observation, inspection, correction, or calibration row.
    """

    evidence_id: str
    evidence_class: EvidenceClass
    source_id: str
    station_id: str
    batch_id: str | None
    source_type: EvidenceSourceType
    quality: DataQuality
    observed_at: datetime | None = None
    metric_code: int | None = None
    value: float | int | str | None = None
    unit: str | None = None
    fresh_until: datetime | None = None
    calibration_id: str | None = None
    calibration_valid_from: datetime | None = None
    calibration_valid_until: datetime | None = None
    calibration_revoked_at: datetime | None = None
    calibration_quality: str | None = None
    calibration_purpose: str | None = None
    rate_kg_per_sec: float | None = None
    inspection_type: str | None = None
    inspection_result_status: str | None = None
    effective_correction_quality: DataQuality | None = None
    effective_correction_invalidates: bool = False

    def __post_init__(self) -> None:
        for name, enum_type in (
            ("evidence_class", EvidenceClass),
            ("source_type", EvidenceSourceType),
            ("quality", DataQuality),
        ):
            value = getattr(self, name)
            if not isinstance(value, enum_type):
                object.__setattr__(self, name, enum_type(value))
        if self.effective_correction_quality is not None and not isinstance(
            self.effective_correction_quality, DataQuality
        ):
            object.__setattr__(
                self,
                "effective_correction_quality",
                DataQuality(self.effective_correction_quality),
            )
        if not all(value.strip() for value in (self.evidence_id, self.source_id, self.station_id)):
            raise ValueError("evidence, source, and station identifiers are required")
        for name in (
            "observed_at",
            "fresh_until",
            "calibration_valid_from",
            "calibration_valid_until",
            "calibration_revoked_at",
        ):
            value = getattr(self, name)
            if value is not None and value.tzinfo is None:
                raise ValueError(f"{name} must be timezone-aware")
        observation_classes = {
            EvidenceClass.OBSERVATION,
            EvidenceClass.FISH_COUNT,
            EvidenceClass.FISH_WEIGHT,
            EvidenceClass.FISH_AGE,
            EvidenceClass.WATER_QUALITY,
            EvidenceClass.CLIMATE,
        }
        if self.evidence_class in observation_classes and (
            self.observed_at is None or self.metric_code is None
        ):
            raise ValueError("observation evidence requires observed_at and metric_code")
        if self.evidence_class is EvidenceClass.INSPECTION and self.observed_at is None:
            raise ValueError("inspection evidence requires observed_at")
        if self.evidence_class in {EvidenceClass.CALIBRATION, EvidenceClass.FEEDER_CALIBRATION}:
            if (
                self.calibration_valid_from is None
                or self.calibration_valid_until is None
                or not self.calibration_id
            ):
                raise ValueError("calibration evidence requires an identity and validity window")
            if self.calibration_valid_until <= self.calibration_valid_from:
                raise ValueError("calibration validity window is invalid")
        if self.evidence_class is EvidenceClass.FEEDER_CALIBRATION:
            if self.calibration_purpose != "FEEDER_DURATION_TO_KG":
                raise ValueError("feeder calibration purpose must be FEEDER_DURATION_TO_KG")
            if self.rate_kg_per_sec is None or self.rate_kg_per_sec <= 0:
                raise ValueError("feeder calibration requires a positive rate_kg_per_sec")


@dataclass(frozen=True, slots=True)
class DecisionAdviceRecord:
    advice_id: str
    station_id: str
    batch_id: str | None
    advice_type: str
    severity: AdviceSeverity
    title: str
    content: str
    confidence: float
    rule_version: str
    generated_by: str
    generated_at: datetime
    valid_from: datetime
    valid_until: datetime | None
    evidence: tuple[Phase4EvidenceRecord, ...]
    evidence_set_hash: str
    review_status: AdviceStatus = AdviceStatus.PENDING_REVIEW
    reviewed_by: str | None = None
    reviewed_at: datetime | None = None
    review_comment: str | None = None
    version: int = 1

    def __post_init__(self) -> None:
        for name, enum_type in (("severity", AdviceSeverity), ("review_status", AdviceStatus)):
            value = getattr(self, name)
            if not isinstance(value, enum_type):
                object.__setattr__(self, name, enum_type(value))
        if not all(
            value.strip()
            for value in (
                self.advice_id,
                self.station_id,
                self.advice_type,
                self.title,
                self.content,
                self.rule_version,
                self.generated_by,
            )
        ):
            raise ValueError("advice identity and content fields are required")
        if self.generated_at.tzinfo is None or self.valid_from.tzinfo is None:
            raise ValueError("advice timestamps must be timezone-aware")
        if self.valid_until is not None and (
            self.valid_until.tzinfo is None or self.valid_until <= self.valid_from
        ):
            raise ValueError("valid_until must be timezone-aware and later than valid_from")
        if not 0 <= self.confidence <= 1:
            raise ValueError("advice confidence must be in [0, 1]")
        if len(self.evidence_set_hash) != 64:
            raise ValueError("advice requires a SHA-256 evidence_set_hash")
        if not self.evidence:
            raise ValueError("advice requires typed evidence")
        if self.review_status in {AdviceStatus.APPROVED, AdviceStatus.REJECTED} and (
            not self.reviewed_by or self.reviewed_at is None
        ):
            raise ValueError("reviewed advice requires reviewer and reviewed_at")
        if self.review_status is AdviceStatus.APPROVED and (
            self.valid_until is None or self.reviewed_at is None or self.valid_until <= self.reviewed_at
        ):
            raise ValueError("approved advice requires a validity window beyond its review")


@dataclass(frozen=True, slots=True)
class FeedingPlanRecord:
    plan_id: str
    station_id: str
    batch_id: str
    gateway_code: str
    node_id: str
    species: str
    growth_stage: str
    policy_version: str
    policy_approved_by: str
    base_feed_rate: float
    surviving_count: float
    average_weight_kg: float
    average_age_days: float
    biomass_kg: float
    base_daily_feed_kg: float
    target_daily_feed_kg: float
    already_committed_today_kg: float
    remaining_daily_feed_kg: float
    remaining_windows: int
    machine_and_batch_limit_kg: float
    target_kg: float
    factors: FeedingFactors
    evidence: tuple[Phase4EvidenceRecord, ...]
    evidence_set_hash: str
    created_by: str
    created_at: datetime
    valid_until: datetime
    status: FeedingPlanStatus = FeedingPlanStatus.DRAFT
    submitted_by: str | None = None
    submitted_at: datetime | None = None
    reviewed_by: str | None = None
    reviewed_at: datetime | None = None
    review_comment: str | None = None
    review_request_id: str | None = None
    review_request_consumed_at: datetime | None = None
    version: int = 1

    def __post_init__(self) -> None:
        if not isinstance(self.status, FeedingPlanStatus):
            object.__setattr__(self, "status", FeedingPlanStatus(self.status))
        if self.created_at.tzinfo is None or self.valid_until.tzinfo is None:
            raise ValueError("feeding plan timestamps must be timezone-aware")
        if self.valid_until <= self.created_at:
            raise ValueError("feeding plan expiry must follow creation")
        if len(self.evidence_set_hash) != 64:
            raise ValueError("feeding plan requires a SHA-256 evidence_set_hash")
        forbidden = {
            FeedingPlanStatus.DISPATCHED,
            FeedingPlanStatus.EXECUTING,
            FeedingPlanStatus.SUCCEEDED,
            FeedingPlanStatus.FAILED,
        }
        if self.status in forbidden:
            raise ValueError("v1 administration cannot represent dispatched or execution states")


@dataclass(frozen=True, slots=True)
class FeedingDailyLedgerRecord:
    ledger_id: str
    station_id: str
    batch_id: str
    ledger_date: date
    daily_limit_kg: float
    executed_kg: float = 0.0
    reserved_kg: float = 0.0
    version: int = 1


@dataclass(frozen=True, slots=True)
class FeedingReservationRecord:
    reservation_id: str
    plan_id: str
    ledger_id: str
    reserved_kg: float
    created_at: datetime


@dataclass(frozen=True, slots=True)
class FeedingSafetyLockRecord:
    lock_id: str
    station_id: str
    batch_id: str | None
    reason: str
    created_by: str
    created_at: datetime
    status: FeedingSafetyLockStatus = FeedingSafetyLockStatus.ACTIVE
    release_request_id: str | None = None
    release_request_hash: str | None = None
    release_requested_by: str | None = None
    release_requested_at: datetime | None = None
    release_request_consumed_at: datetime | None = None
    released_by: str | None = None
    released_at: datetime | None = None
    version: int = 1


@dataclass(frozen=True, slots=True)
class FeedingCommandDraftRecord:
    command_id: str
    plan_id: str
    node_id: str
    duration_sec: float
    target_kg: float
    calibration_id: str
    calibration_version: str
    evidence_set_hash: str
    reservation_id: str
    created_at: datetime
    expires_at: datetime
    command_status: CommandPreparationStatus = CommandPreparationStatus.PENDING_NOT_DISPATCHED
    version: int = 1


@dataclass(frozen=True, slots=True)
class MfaChallenge:
    challenge_hash: str
    user_id: str
    created_at: datetime
    expires_at: datetime
    consumed_at: datetime | None = None
    failed_attempts: int = 0


@dataclass(frozen=True, slots=True)
class AdminSession:
    session_id: str
    family_id: str
    user_id: str
    user_version: int
    token_hash: str
    csrf_hash: str
    issued_at: datetime
    last_seen_at: datetime
    idle_expires_at: datetime
    absolute_expires_at: datetime
    auth_time: datetime
    mfa_assurance: bool
    rotated_from_hash: str | None = None
    revoked_at: datetime | None = None
    reuse_detected_at: datetime | None = None


class SessionState(StrEnum):
    ACTIVE = "ACTIVE"
    UNKNOWN = "UNKNOWN"
    EXPIRED = "EXPIRED"
    REVOKED = "REVOKED"
    REUSED = "REUSED"


@dataclass(frozen=True, slots=True)
class SessionResolution:
    state: SessionState
    session: AdminSession | None = None
    user: AdminUser | None = None


@dataclass(frozen=True, slots=True)
class SecurityAuditEvent:
    event_id: str
    trace_id: str
    actor_hint: str | None
    action: str
    target_hint: str | None
    result: str
    reason_code: str
    occurred_at: datetime
    organization_id: str | None = None
    station_id: str | None = None
    remote_address: str | None = None
    user_agent_hash: str | None = None

    @property
    def action_name(self) -> str:
        """有些写操作存成“动作|接口地址”：只认前面的动作名，中文名和筛选才对得上。"""
        return self.action.partition("|")[0]


@dataclass(frozen=True, slots=True)
class AuditEventFilter:
    """系统审计的可见范围和筛选。范围由接口按登录人判断，没给就什么都看不到。"""

    can_see_organization: Callable[[str], bool]
    platform: bool = False
    stations: frozenset[str] | None = frozenset()  # None 表示不受基地限制
    organization_id: str | None = None
    station_id: str | None = None
    action: str | None = None
    result: str | None = None
    actor: str | None = None
    q: str = ""
    date_from: date | None = None
    date_to: date | None = None
    oldest_first: bool = False

    def page(
        self, events: list[SecurityAuditEvent], limit: int, offset: int
    ) -> tuple[list[SecurityAuditEvent], int]:
        """在读出来的全部记录（最近的在前）里筛选、切页；和库里的 admin_rpc.page_audit_events 是同一套条件。"""
        wanted = self.q.casefold()
        found = [
            event
            for event in events
            if (self.organization_id is None or event.organization_id == self.organization_id)
            and (self.station_id is None or event.station_id == self.station_id)
            and (self.action is None or event.action_name == self.action)
            and (self.result is None or event.result == self.result)
            and (self.actor is None or event.actor_hint == self.actor)
            and (self.date_from is None or event.occurred_at.astimezone(CHINA).date() >= self.date_from)
            and (self.date_to is None or event.occurred_at.astimezone(CHINA).date() <= self.date_to)
            and (not wanted or any(wanted in (text or "").casefold() for text in (
                event.actor_hint, event.action, event.target_hint, event.reason_code, event.trace_id)))
            and (
                self.platform
                if event.organization_id is None
                else self.can_see_organization(event.organization_id)
                and (self.stations is None or event.station_id in self.stations)
            )
        ]
        if self.oldest_first:
            found.reverse()
        return found[offset : offset + limit], len(found)


ROLE_DESCRIPTIONS: dict[SystemRole, tuple[str, tuple[str, ...]]] = {
    SystemRole.PLATFORM_SUPER_ADMIN: (
        "平台超级管理员",
        (
            "platform:read",
            "organization:read",
            "organization:update",
            "station:read",
            "station:update",
            "gateway:read",
            "gateway:update",
            "gateway:activate",
            "gateway:revoke",
            "sensor:read",
            "sensor:update",
            "sensor:calibrate",
            "batch:read",
            "batch:write",
            "inspection:read",
            "inspection:write",
            "inspection:finalize",
            "alert:read",
            "alert:ack",
            "alert:resolve",
            "alert:suppress",
            "metric:read",
            "advice:read",
            "advice:create",
            "advice:review",
            "feeding:read",
            "feeding:review",
            "feeding:prepare",
            "feeding:safety_lock",
            "feeding:safety_release",
            "audit:read",
        ),
    ),
    SystemRole.ORG_ADMIN: (
        "组织管理员",
        (
            "organization:read",
            "station:read",
            "station:update",
            "gateway:read",
            "gateway:update",
            "gateway:activate",
            "gateway:revoke",
            "sensor:read",
            "sensor:update",
            "sensor:calibrate",
            "batch:read",
            "batch:write",
            "inspection:read",
            "inspection:write",
            "inspection:finalize",
            "alert:read",
            "alert:ack",
            "alert:resolve",
            "alert:suppress",
            "metric:read",
            "advice:read",
            "feeding:read",
            "role:read",
        ),
    ),
    SystemRole.STATION_OPERATOR: (
        "基地运营员",
        (
            "organization:read",
            "station:read",
            "station:update",
            "gateway:read",
            "gateway:update",
            "sensor:read",
            "sensor:update",
            "batch:read",
            "batch:write",
            "inspection:read",
            "alert:read",
            "alert:ack",
            "metric:read",
            "advice:read",
            "feeding:read",
            "feeding:safety_lock",
            "role:read",
        ),
    ),
    SystemRole.INSPECTOR: (
        "检测员",
        (
            "organization:read",
            "station:read",
            "batch:read",
            "inspection:read",
            "inspection:write",
            "alert:read",
            "role:read",
        ),
    ),
    SystemRole.AI_ANALYST: (
        "AI分析员",
        (
            "organization:read",
            "station:read",
            "batch:read",
            "inspection:read",
            "alert:read",
            "advice:read",
            "advice:create",
            "role:read",
        ),
    ),
    SystemRole.REVIEWER: (
        "审核员",
        (
            "organization:read",
            "station:read",
            "gateway:read",
            "sensor:read",
            "metric:read",
            "change_request:review",
            "change_request:apply",
            "batch:read",
            "inspection:read",
            "inspection:finalize",
            "alert:read",
            "alert:resolve",
            "alert:suppress",
            "advice:read",
            "advice:review",
            "feeding:read",
            "feeding:review",
            "role:read",
        ),
    ),
    SystemRole.CONTROL_OPERATOR: (
        "控制操作员",
        (
            "organization:read",
            "station:read",
            "batch:read",
            "inspection:read",
            "alert:read",
            "alert:ack",
            "advice:read",
            "feeding:read",
            "feeding:prepare",
            "feeding:safety_lock",
            "feeding:safety_release",
            "role:read",
        ),
    ),
    SystemRole.AUDITOR: (
        "审计员",
        (
            "organization:read",
            "station:read",
            "batch:read",
            "inspection:read",
            "alert:read",
            "advice:read",
            "feeding:read",
            "role:read",
            "audit:read",
        ),
    ),
    SystemRole.VIEWER: (
        "只读用户",
        (
            "organization:read",
            "station:read",
            "batch:read",
            "inspection:read",
            "alert:read",
            "advice:read",
            "feeding:read",
            "role:read",
        ),
    ),
}


__all__ = [
    "AdminJobRecord",
    "AdminJobStatus",
    "AdminJobType",
    "AdminSession",
    "AdminUser",
    "AlertRecord",
    "AlertStatus",
    "AttachmentStatus",
    "BatchStatus",
    "CommandPreparationStatus",
    "ChangeRequestRecord",
    "ChangeRequestReview",
    "ChangeRequestStatus",
    "DataTruth",
    "DecisionAdviceRecord",
    "EvidenceClass",
    "EvidenceSourceType",
    "ExportArtifactRecord",
    "FeedingCommandDraftRecord",
    "FeedingDailyLedgerRecord",
    "FeedingPlanRecord",
    "FeedingReservationRecord",
    "FeedingSafetyLockRecord",
    "FeedingSafetyLockStatus",
    "GatewayCredentialRecord",
    "GatewayRecord",
    "GatewayStatus",
    "GLOBAL_READ_ROLES",
    "MFA_REQUIRED_ROLES",
    "MetricDefinitionRecord",
    "MetricChangeAction",
    "MetricChangeRequestRecord",
    "MetricChangeReviewRecord",
    "MetricDirectionDomain",
    "MetricVersionRecord",
    "MfaChallenge",
    "ManagedUserRecord",
    "ObservationFactRecord",
    "OrganizationStatus",
    "OrganizationRecord",
    "ROLE_DESCRIPTIONS",
    "SYSTEM_ROLES",
    "SecurityAuditEvent",
    "InspectionAttachmentRecord",
    "InspectionRecord",
    "InspectionStatus",
    "ProductionBatchRecord",
    "Phase4EvidenceRecord",
    "SensorCalibrationRecord",
    "SensorRecord",
    "SensorStatus",
    "SessionResolution",
    "SessionState",
    "StationStatus",
    "StationRecord",
    "SystemRole",
    "TdCleanupPlanRecord",
    "TelemetryCorrectionOperation",
    "TelemetryCorrectionRecord",
    "TelemetryCorrectionStatus",
    "TelemetryCorrectionType",
    "UserStatus",
]
