"""Phase 5 governance memory adapter.

The adapter proves application invariants without claiming PostgreSQL,
TDengine, OSS, or external attestation integration.  Original observations and
approved governance records are never overwritten; all effective changes are
append-only records or registry pointer changes under the repository lock.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, replace
from datetime import UTC, datetime
from enum import Enum
from typing import Any
from uuid import uuid4

from huahai_iot.advice import DataQuality

from .metadata_repository import MetadataRepositoryError, WriteCommand, WriteResult
from .metric_governance import validate_metric_semantics
from .models import (
    AdminJobRecord,
    AdminJobStatus,
    AdminJobType,
    ChangeRequestStatus,
    DataTruth,
    ExportArtifactRecord,
    MetricChangeAction,
    MetricChangeRequestRecord,
    MetricChangeReviewRecord,
    MetricDefinitionRecord,
    MetricDirectionDomain,
    MetricVersionRecord,
    ObservationFactRecord,
    SystemRole,
    TdCleanupPlanRecord,
    TelemetryCorrectionOperation,
    TelemetryCorrectionRecord,
    TelemetryCorrectionStatus,
    TelemetryCorrectionType,
)
from .security import canonical_json_hash

_DIRECTION_PREFIXES = {
    MetricDirectionDomain.DISPLAY: 2,
    MetricDirectionDomain.CONTROL: 3,
    MetricDirectionDomain.STATION_REPORT: 4,
    MetricDirectionDomain.TERMINAL_REPORT: 6,
}
_METRIC_VALUE_TYPES = {"NUMBER", "INTEGER", "STRING", "BOOLEAN", "JSON"}
_METRIC_STATUSES = {"ACTIVE", "PENDING_CONFIRMATION", "TEST_ONLY", "DEPRECATED"}
_REAL_SOURCE_TYPES = {"DEVICE", "MANUAL", "LAB"}
_CLEANUP_SOURCE_TYPES = _REAL_SOURCE_TYPES | {"TEST_GENERATOR", "AI_DERIVED"}


def _primitive(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _primitive(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_primitive(item) for item in value]
    return value


def _direction_for(code: int) -> MetricDirectionDomain:
    if isinstance(code, bool) or not isinstance(code, int) or not 10_000 <= code <= 99_999:
        raise MetadataRepositoryError(422, "METRIC_CODE_INVALID", "Metric code must be five digits.")
    for direction, prefix in _DIRECTION_PREFIXES.items():
        if code // 10_000 == prefix:
            return direction
    raise MetadataRepositoryError(
        422,
        "METRIC_DIRECTION_DOMAIN_INVALID",
        "Only 2xxxx display, 3xxxx control, 4xxxx station report, and "
        "6xxxx terminal report codes are allowed.",
    )


def _debug_reserved(code: int) -> bool:
    return code % 100 >= 90


def _metric_snapshot_payload(item: MetricVersionRecord) -> dict[str, object]:
    payload = _primitive(asdict(item))
    payload.pop("snapshot_hash", None)
    payload.pop("effective", None)
    payload.pop("status", None)
    payload.pop("created_by", None)
    payload.pop("created_at", None)
    return payload


class Phase5GovernanceMixin:
    """Append-only corrections, registry governance, exports, and dry-runs."""

    def _init_phase5_governance(
        self,
        *,
        observations: tuple[ObservationFactRecord, ...] | list[ObservationFactRecord] = (),
        telemetry_corrections: tuple[TelemetryCorrectionRecord, ...] | list[TelemetryCorrectionRecord] = (),
        metric_versions: tuple[MetricVersionRecord, ...] | list[MetricVersionRecord] = (),
        metric_change_requests: tuple[MetricChangeRequestRecord, ...] | list[MetricChangeRequestRecord] = (),
        admin_jobs: tuple[AdminJobRecord, ...] | list[AdminJobRecord] = (),
    ) -> None:
        self._observations = {item.event_id: item for item in observations}
        self._telemetry_corrections = {item.correction_id: item for item in telemetry_corrections}
        self._metric_change_requests = {item.request_id: item for item in metric_change_requests}
        self._admin_jobs = {item.job_id: item for item in admin_jobs}
        if len(self._observations) != len(observations):
            raise ValueError("observation event ids must be unique")
        if len({item.ingest_message_id for item in observations}) != len(observations):
            raise ValueError("observation ingest message ids must be unique")
        if len(self._telemetry_corrections) != len(telemetry_corrections):
            raise ValueError("telemetry correction ids must be unique")
        if len(self._metric_change_requests) != len(metric_change_requests):
            raise ValueError("metric change request ids must be unique")
        if len(self._admin_jobs) != len(admin_jobs):
            raise ValueError("admin job ids must be unique")
        for item in observations:
            if item.station_id not in self._stations:
                raise ValueError("observations must reference a known station")

        versions = list(metric_versions) or [
            self._baseline_metric_version(item) for item in self._metrics.values()
        ]
        self._metric_versions: dict[int, list[MetricVersionRecord]] = {}
        self._metric_current_versions: dict[int, int] = {}
        for item in sorted(versions, key=lambda value: (value.code, value.version_no)):
            expected_direction = _direction_for(item.code)
            if item.direction_domain is not expected_direction:
                raise ValueError("metric version direction does not match its code")
            if canonical_json_hash(_metric_snapshot_payload(item)) != item.snapshot_hash:
                raise ValueError("metric version snapshot hash does not match")
            self._metric_versions.setdefault(item.code, []).append(item)
            if item.effective:
                if item.code in self._metric_current_versions:
                    raise ValueError("a metric code may have only one effective version")
                self._metric_current_versions[item.code] = item.version_no
        if any(
            len({item.version_no for item in values}) != len(values)
            for values in self._metric_versions.values()
        ):
            raise ValueError("metric versions must be unique per code")
        if any(sum(item.effective for item in values) != 1 for values in self._metric_versions.values()):
            raise ValueError("every metric code must have exactly one effective version")

    @staticmethod
    def _baseline_metric_version(item: MetricDefinitionRecord) -> MetricVersionRecord:
        direction = _direction_for(item.code)
        value_type = item.value_type.upper()
        draft = MetricVersionRecord(
            code=item.code,
            version_no=1,
            direction_domain=direction,
            name=item.name,
            unit=item.unit,
            value_type=value_type,
            recommended_interval_seconds=None,
            display_interval_seconds=None,
            valid_min=None,
            valid_max=None,
            allowed_station_types=(),
            registry_status=item.registry_status,
            protocol_version="UNRECONCILED",
            metadata={
                "source": "pre-004 runtime snapshot",
                "requires_source_reconciliation": True,
            },
            source_document_ref="pre-004 runtime snapshot; requires source reconciliation",
            compatibility_plan=("Reconcile runtime values against v2.1 sources before a semantic change."),
            snapshot_hash="",
            production_eligible=(item.registry_status == "ACTIVE" and not _debug_reserved(item.code)),
            effective=True,
            created_by=None,
            created_at=datetime(1970, 1, 1, tzinfo=UTC),
            status="EFFECTIVE",
        )
        return replace(draft, snapshot_hash=canonical_json_hash(_metric_snapshot_payload(draft)))

    @staticmethod
    def _observation_snapshot(item: ObservationFactRecord) -> dict[str, object]:
        return _primitive(asdict(item))

    def list_observations(self) -> list[ObservationFactRecord]:
        with self._lock:
            return deepcopy(sorted(self._observations.values(), key=lambda item: item.event_id))

    def get_observation(self, event_id: str) -> ObservationFactRecord | None:
        with self._lock:
            return deepcopy(self._observations.get(event_id))

    def _telemetry_view_locked(self, item: ObservationFactRecord) -> dict[str, object]:
        leaves = {
            correction_type: self._current_correction_leaf_locked(item.event_id, correction_type)
            for correction_type in TelemetryCorrectionType
        }
        effective = {
            correction_type: leaf
            for correction_type, leaf in leaves.items()
            if leaf is not None and leaf.operation is TelemetryCorrectionOperation.APPLY
        }
        invalidating = effective.get(TelemetryCorrectionType.INVALIDATE)
        reclassified = effective.get(TelemetryCorrectionType.RECLASSIFY_QUALITY)
        replacement = effective.get(TelemetryCorrectionType.REPLACE_DISPLAY_VALUE)
        effective_quality = (
            reclassified.replacement_quality
            if reclassified is not None and reclassified.replacement_quality is not None
            else item.quality
        )
        display_value = (
            replacement.corrected_value
            if replacement is not None and replacement.corrected_value is not None
            else item.value_text
        )
        return {
            "observation_event_id": item.event_id,
            "station_id": item.station_id,
            "gateway_id": item.gateway_id,
            "sensor_id": item.sensor_id,
            "metric_code": item.metric_code,
            "observed_at": item.observed_at.isoformat(),
            "original": {
                "value_text": item.value_text,
                "source_type": item.source_type,
                "quality": item.quality.value,
                "time_source": item.time_source,
                "ingest_message_id": item.ingest_message_id,
                "trace_id": item.trace_id,
                "import_batch": item.import_batch,
                "field_verified": item.field_verified,
                "version": item.version,
            },
            "effective_overlay": {
                "display_value": display_value,
                "display_value_replaced": replacement is not None,
                "quality": effective_quality.value,
                "quality_reclassified": reclassified is not None,
                "invalidated": invalidating is not None,
            },
            "effective_corrections": {
                correction_type.value: leaf.correction_id
                for correction_type, leaf in sorted(effective.items(), key=lambda pair: pair[0].value)
            },
            "storage_source": "MEMORY_TRUSTED_OBSERVATION_REGISTRY",
            "tdengine_queried": False,
        }

    def telemetry_view(self, event_id: str) -> dict[str, object] | None:
        with self._lock:
            item = self._observations.get(event_id)
            return deepcopy(self._telemetry_view_locked(item)) if item is not None else None

    def query_telemetry_series(
        self,
        *,
        station_ids: frozenset[str],
        metric_code: int | None,
        time_from: datetime,
        time_to: datetime,
    ) -> list[dict[str, object]]:
        with self._lock:
            values = [
                item
                for item in self._observations.values()
                if item.station_id in station_ids
                and (metric_code is None or item.metric_code == metric_code)
                and time_from <= item.observed_at < time_to
            ]
            values.sort(key=lambda item: (item.observed_at, item.event_id))
            return deepcopy([self._telemetry_view_locked(item) for item in values])

    def query_latest_telemetry(
        self,
        *,
        station_ids: frozenset[str],
        metric_code: int | None,
        observed_since: datetime | None,
    ) -> list[dict[str, object]]:
        with self._lock:
            latest: dict[tuple[str, str, int], ObservationFactRecord] = {}
            for item in self._observations.values():
                if item.station_id not in station_ids:
                    continue
                if metric_code is not None and item.metric_code != metric_code:
                    continue
                if observed_since is not None and item.observed_at < observed_since:
                    continue
                identity = (item.station_id, item.sensor_id, item.metric_code)
                current = latest.get(identity)
                if current is None or (item.observed_at, item.event_id) > (
                    current.observed_at,
                    current.event_id,
                ):
                    latest[identity] = item
            values = sorted(
                latest.values(),
                key=lambda item: (item.station_id, item.sensor_id, item.metric_code),
            )
            return deepcopy([self._telemetry_view_locked(item) for item in values])

    def list_telemetry_corrections(self) -> list[TelemetryCorrectionRecord]:
        with self._lock:
            return deepcopy(sorted(self._telemetry_corrections.values(), key=lambda item: item.correction_id))

    def get_telemetry_correction(self, correction_id: str) -> TelemetryCorrectionRecord | None:
        with self._lock:
            return deepcopy(self._telemetry_corrections.get(correction_id))

    def _current_correction_leaf_locked(
        self, event_id: str, correction_type: TelemetryCorrectionType
    ) -> TelemetryCorrectionRecord | None:
        approved = [
            item
            for item in self._telemetry_corrections.values()
            if item.observation_event_id == event_id
            and item.correction_type is correction_type
            and item.status is TelemetryCorrectionStatus.APPROVED
        ]
        parent_ids = {
            parent_id
            for item in approved
            for parent_id in (item.supersedes_correction_id, item.revokes_correction_id)
            if parent_id is not None
        }
        leaves = [item for item in approved if item.correction_id not in parent_ids]
        if len(leaves) > 1:
            raise MetadataRepositoryError(
                409, "CORRECTION_CHAIN_FORKED", "The correction chain has more than one approved leaf."
            )
        return leaves[0] if leaves else None

    @staticmethod
    def _leaf_hash(item: TelemetryCorrectionRecord | None) -> str:
        if item is None:
            return canonical_json_hash({"leaf": None})
        return canonical_json_hash(
            {
                "correction_id": item.correction_id,
                "payload_hash": item.payload_hash,
                "version": item.version,
                "status": item.status.value,
            }
        )

    def create_telemetry_correction(
        self,
        *,
        observation_event_id: str,
        correction_type: TelemetryCorrectionType,
        operation: TelemetryCorrectionOperation,
        replacement_quality: DataQuality | None,
        corrected_value: str | None,
        reason: str,
        evidence_hash: str,
        supersedes_correction_id: str | None,
        revokes_correction_id: str | None,
        base_version: int,
        actor_id: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        def operation_fn() -> TelemetryCorrectionRecord:
            fact = self._observations.get(observation_event_id)
            if fact is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The observation was not found.")
            self._version_guard(fact.version, base_version)
            if not reason.strip() or len(evidence_hash) != 64:
                raise MetadataRepositoryError(
                    422, "CORRECTION_EVIDENCE_REQUIRED", "A reason and SHA-256 evidence hash are required."
                )
            if correction_type is TelemetryCorrectionType.INVALIDATE:
                valid_payload = replacement_quality is None and corrected_value is None
            elif correction_type is TelemetryCorrectionType.RECLASSIFY_QUALITY:
                valid_payload = replacement_quality is not None and corrected_value is None
            else:
                valid_payload = replacement_quality is None and bool(
                    corrected_value is not None and corrected_value.strip()
                )
            if not valid_payload:
                raise MetadataRepositoryError(
                    422,
                    "CORRECTION_PAYLOAD_INVALID",
                    "Correction payload does not match its correction type.",
                )
            if operation is TelemetryCorrectionOperation.REVOKE:
                if revokes_correction_id is None or supersedes_correction_id is not None:
                    raise MetadataRepositoryError(
                        422, "CORRECTION_PARENT_INVALID", "A revoke must reference exactly one revoked leaf."
                    )
            elif revokes_correction_id is not None:
                raise MetadataRepositoryError(
                    422, "CORRECTION_PARENT_INVALID", "An apply correction cannot use revokes_correction_id."
                )

            leaf = self._current_correction_leaf_locked(observation_event_id, correction_type)
            parent_id = revokes_correction_id or supersedes_correction_id
            if leaf is None and parent_id is not None:
                raise MetadataRepositoryError(
                    409, "CORRECTION_PARENT_NOT_CURRENT_LEAF", "There is no current leaf to extend."
                )
            if leaf is not None and parent_id != leaf.correction_id:
                raise MetadataRepositoryError(
                    409,
                    "CORRECTION_CURRENT_LEAF_REQUIRED",
                    "The request must extend the exact current approved leaf.",
                )
            if (
                operation is TelemetryCorrectionOperation.REVOKE
                and leaf is not None
                and leaf.operation is not TelemetryCorrectionOperation.APPLY
            ):
                raise MetadataRepositoryError(
                    409,
                    "CORRECTION_REVOKE_APPLY_LEAF_REQUIRED",
                    "Only a current APPLY leaf may be revoked; restore with a new APPLY supersession.",
                )
            target_hash = canonical_json_hash(self._observation_snapshot(fact))
            scope_hash = canonical_json_hash(
                {
                    "station_id": fact.station_id,
                    "sensor_id": fact.sensor_id,
                    "metric_code": fact.metric_code,
                    "observation_event_id": fact.event_id,
                }
            )
            payload = {
                "correction_type": correction_type.value,
                "operation": operation.value,
                "replacement_quality": (
                    replacement_quality.value if replacement_quality is not None else None
                ),
                "corrected_value": corrected_value,
                "reason": reason,
                "evidence_hash": evidence_hash,
                "supersedes_correction_id": supersedes_correction_id,
                "revokes_correction_id": revokes_correction_id,
            }
            item = TelemetryCorrectionRecord(
                correction_id=uuid4().hex,
                observation_event_id=fact.event_id,
                ingest_message_id=fact.ingest_message_id,
                station_id=fact.station_id,
                sensor_id=fact.sensor_id,
                metric_code=fact.metric_code,
                observed_at=fact.observed_at,
                original_value=fact.value_text,
                original_source_type=fact.source_type,
                original_quality=fact.quality,
                original_trace_id=fact.trace_id,
                correction_type=correction_type,
                operation=operation,
                replacement_quality=replacement_quality,
                corrected_value=corrected_value,
                reason=reason,
                evidence_hash=evidence_hash,
                supersedes_correction_id=supersedes_correction_id,
                revokes_correction_id=revokes_correction_id,
                target_object_hash=target_hash,
                payload_hash=canonical_json_hash(payload),
                scope_hash=scope_hash,
                base_version=base_version,
                submitted_leaf_hash=self._leaf_hash(leaf),
                status=TelemetryCorrectionStatus.PENDING_REVIEW,
                submitted_by=actor_id,
                created_at=at,
            )
            self._telemetry_corrections[item.correction_id] = item
            return item

        return self._write(command, operation_fn)

    def review_telemetry_correction(
        self,
        correction_id: str,
        *,
        expected_version: int,
        decision: str,
        reviewer_id: str,
        supplied_payload_hash: str,
        supplied_object_hash: str,
        supplied_scope_hash: str,
        supplied_leaf_hash: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        def operation_fn() -> TelemetryCorrectionRecord:
            item = self._telemetry_corrections.get(correction_id)
            if item is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The correction was not found.")
            self._version_guard(item.version, expected_version)
            if item.status is not TelemetryCorrectionStatus.PENDING_REVIEW:
                raise MetadataRepositoryError(
                    409, "CORRECTION_REVIEW_ALREADY_CONSUMED", "This correction was already reviewed."
                )
            if reviewer_id == item.submitted_by:
                raise MetadataRepositoryError(
                    403, "CORRECTION_SELF_REVIEW_FORBIDDEN", "The maker cannot review the correction."
                )
            expected_hashes = (
                item.payload_hash,
                item.target_object_hash,
                item.scope_hash,
                item.submitted_leaf_hash,
            )
            if (
                supplied_payload_hash,
                supplied_object_hash,
                supplied_scope_hash,
                supplied_leaf_hash,
            ) != expected_hashes:
                raise MetadataRepositoryError(
                    409, "CORRECTION_REVIEW_BINDING_MISMATCH", "The review hashes do not match the request."
                )
            fact = self._observations.get(item.observation_event_id)
            if (
                fact is None
                or canonical_json_hash(self._observation_snapshot(fact)) != item.target_object_hash
            ):
                raise MetadataRepositoryError(
                    409, "CORRECTION_TARGET_CHANGED", "The exact original observation binding changed."
                )
            current_leaf = self._current_correction_leaf_locked(
                item.observation_event_id, item.correction_type
            )
            if self._leaf_hash(current_leaf) != item.submitted_leaf_hash:
                raise MetadataRepositoryError(
                    409, "CORRECTION_LEAF_CHANGED", "The approved correction leaf changed before review."
                )
            if decision not in {"APPROVED", "REJECTED"}:
                raise MetadataRepositoryError(
                    422, "CORRECTION_DECISION_INVALID", "Decision must be APPROVED or REJECTED."
                )
            status = (
                TelemetryCorrectionStatus.APPROVED
                if decision == "APPROVED"
                else TelemetryCorrectionStatus.REJECTED
            )
            updated = replace(
                item,
                status=status,
                approved_by=reviewer_id,
                reviewed_at=at,
                review_request_consumed_at=at,
                version=item.version + 1,
            )
            self._telemetry_corrections[item.correction_id] = updated
            return updated

        return self._write(command, operation_fn)

    def _observation_has_blocking_correction_locked(self, event_id: str) -> bool:
        for correction_type in (
            TelemetryCorrectionType.INVALIDATE,
            TelemetryCorrectionType.RECLASSIFY_QUALITY,
        ):
            leaf = self._current_correction_leaf_locked(event_id, correction_type)
            if leaf is None or leaf.operation is TelemetryCorrectionOperation.REVOKE:
                continue
            if correction_type is TelemetryCorrectionType.INVALIDATE:
                return True
            if leaf.replacement_quality is not DataQuality.GOOD:
                return True
        return False

    def observation_has_blocking_correction(self, event_id: str) -> bool:
        with self._lock:
            return self._observation_has_blocking_correction_locked(event_id)

    def list_metric_versions(self, code: int | None = None) -> list[MetricVersionRecord]:
        with self._lock:
            values = (
                self._metric_versions.get(code, [])
                if code is not None
                else [item for versions in self._metric_versions.values() for item in versions]
            )
            return deepcopy(sorted(values, key=lambda item: (item.code, item.version_no)))

    def get_current_metric_version(self, code: int) -> MetricVersionRecord | None:
        with self._lock:
            current = self._metric_current_versions.get(code)
            if current is None:
                return None
            return deepcopy(next(item for item in self._metric_versions[code] if item.version_no == current))

    def list_metric_change_requests(self) -> list[MetricChangeRequestRecord]:
        with self._lock:
            return deepcopy(sorted(self._metric_change_requests.values(), key=lambda item: item.request_id))

    def get_metric_change_request(self, request_id: str) -> MetricChangeRequestRecord | None:
        with self._lock:
            return deepcopy(self._metric_change_requests.get(request_id))

    def create_metric_change_request(
        self,
        *,
        action: MetricChangeAction,
        code: int,
        direction_domain: MetricDirectionDomain,
        name: str,
        unit: str | None,
        value_type: str,
        recommended_interval_seconds: int | None,
        display_interval_seconds: int | None,
        valid_min: float | None,
        valid_max: float | None,
        allowed_station_types: tuple[str, ...],
        registry_status: str,
        protocol_version: str,
        metadata: dict[str, object],
        source_document_ref: str,
        compatibility_plan: str | None,
        schema_change_required: bool,
        base_version: int,
        actor_id: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        def operation_fn() -> MetricChangeRequestRecord:
            expected_direction = _direction_for(code)
            if direction_domain is not expected_direction:
                raise MetadataRepositoryError(
                    422,
                    "METRIC_DIRECTION_DOMAIN_MISMATCH",
                    "The direction domain does not match the five-digit code prefix.",
                )
            if schema_change_required:
                raise MetadataRepositoryError(
                    422,
                    "METRIC_DDL_FORBIDDEN",
                    "The management API may apply registry data only; schema work needs a separate release.",
                )
            normalized_type = value_type.upper()
            normalized_status = registry_status.upper()
            if normalized_type not in _METRIC_VALUE_TYPES or normalized_status not in _METRIC_STATUSES:
                raise MetadataRepositoryError(
                    422, "METRIC_SNAPSHOT_INVALID", "Metric value type or registry status is invalid."
                )
            if not name.strip() or not protocol_version.strip() or not source_document_ref.strip():
                raise MetadataRepositoryError(
                    422, "METRIC_SOURCE_REQUIRED", "Metric name, protocol version, and source are required."
                )
            for interval in (recommended_interval_seconds, display_interval_seconds):
                if interval is not None and interval <= 0:
                    raise MetadataRepositoryError(
                        422, "METRIC_INTERVAL_INVALID", "Metric intervals must be positive."
                    )
            if valid_min is not None and valid_max is not None and valid_min > valid_max:
                raise MetadataRepositoryError(
                    422, "METRIC_RANGE_INVALID", "Metric valid_min cannot exceed valid_max."
                )
            current_version_no = self._metric_current_versions.get(code)
            current = None
            if current_version_no is not None:
                current = next(
                    item for item in self._metric_versions[code] if item.version_no == current_version_no
                )
            if action is MetricChangeAction.ADD:
                if current is not None or base_version != 0:
                    raise MetadataRepositoryError(
                        409, "METRIC_ALREADY_REGISTERED", "ADD requires an absent code and base_version zero."
                    )
            else:
                if current is None:
                    raise MetadataRepositoryError(
                        404, "RESOURCE_NOT_FOUND", "The metric is not in the frozen registry."
                    )
                self._version_guard(current.version_no, base_version)
            validate_metric_semantics(
                code=code, unit=unit, value_type=normalized_type, metadata=metadata, current=current
            )
            if action is MetricChangeAction.DEPRECATE:
                normalized_status = "DEPRECATED"
            if _debug_reserved(code) and normalized_status not in {"TEST_ONLY", "DEPRECATED"}:
                raise MetadataRepositoryError(
                    422,
                    "METRIC_DEBUG_DOMAIN_PRODUCTION_FORBIDDEN",
                    "xx90-xx99 codes are reserved for test/debug and cannot be production metrics.",
                )
            next_version = 1 if current is None else current.version_no + 1
            production_eligible = normalized_status == "ACTIVE" and not _debug_reserved(code)
            draft = MetricVersionRecord(
                code=code,
                version_no=next_version,
                direction_domain=direction_domain,
                name=name.strip(),
                unit=unit,
                value_type=normalized_type,
                recommended_interval_seconds=recommended_interval_seconds,
                display_interval_seconds=display_interval_seconds,
                valid_min=valid_min,
                valid_max=valid_max,
                allowed_station_types=tuple(sorted(set(allowed_station_types))),
                registry_status=normalized_status,
                protocol_version=protocol_version.strip(),
                metadata=deepcopy(metadata),
                source_document_ref=source_document_ref.strip(),
                compatibility_plan=(compatibility_plan.strip() if compatibility_plan else None),
                snapshot_hash="",
                production_eligible=production_eligible,
                effective=False,
                created_by=actor_id,
                created_at=at,
                status="DRAFT",
            )
            semantic_fields = (
                "name",
                "unit",
                "value_type",
                "recommended_interval_seconds",
                "display_interval_seconds",
                "valid_min",
                "valid_max",
                "allowed_station_types",
                "metadata",
            )
            if (
                action is MetricChangeAction.CHANGE
                and current is not None
                and any(getattr(current, field) != getattr(draft, field) for field in semantic_fields)
                and not draft.compatibility_plan
            ):
                raise MetadataRepositoryError(
                    422,
                    "METRIC_COMPATIBILITY_PLAN_REQUIRED",
                    "Semantic, unit, type, period, range, or metadata changes require a compatibility plan.",
                )
            draft = replace(draft, snapshot_hash=canonical_json_hash(_metric_snapshot_payload(draft)))
            object_hash = canonical_json_hash(
                _metric_snapshot_payload(current) if current is not None else {"code": code, "absent": True}
            )
            scope_hash = canonical_json_hash({"scope": "PROTOCOL_REGISTRY"})
            item = MetricChangeRequestRecord(
                request_id=uuid4().hex,
                action=action,
                code=code,
                direction_domain=direction_domain,
                proposed_version=draft,
                base_version=base_version,
                payload_hash=draft.snapshot_hash,
                object_hash=object_hash,
                scope_hash=scope_hash,
                status=ChangeRequestStatus.PENDING_REVIEW,
                submitted_by=actor_id,
                submitted_at=at,
            )
            self._metric_change_requests[item.request_id] = item
            return item

        return self._write(command, operation_fn)

    def review_metric_change_request(
        self,
        request_id: str,
        *,
        expected_version: int,
        decision: str,
        reviewer_id: str,
        supplied_payload_hash: str,
        supplied_object_hash: str,
        supplied_scope_hash: str,
        base_version: int,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        def operation_fn() -> MetricChangeRequestRecord:
            item = self._metric_change_requests.get(request_id)
            if item is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The request was not found.")
            self._version_guard(item.version, expected_version)
            if item.status is not ChangeRequestStatus.PENDING_REVIEW:
                raise MetadataRepositoryError(
                    409, "METRIC_REVIEW_ALREADY_CONSUMED", "The request was already reviewed."
                )
            if reviewer_id == item.submitted_by:
                raise MetadataRepositoryError(
                    403, "METRIC_SELF_REVIEW_FORBIDDEN", "The maker cannot review the metric request."
                )
            if (
                supplied_payload_hash != item.payload_hash
                or supplied_object_hash != item.object_hash
                or supplied_scope_hash != item.scope_hash
                or base_version != item.base_version
            ):
                raise MetadataRepositoryError(
                    409, "METRIC_REVIEW_BINDING_MISMATCH", "The review binding does not match the request."
                )
            if decision not in {"APPROVED", "REJECTED"}:
                raise MetadataRepositoryError(
                    422, "METRIC_DECISION_INVALID", "Decision must be APPROVED or REJECTED."
                )
            review = MetricChangeReviewRecord(
                reviewer_id=reviewer_id,
                decision=decision,
                payload_hash=supplied_payload_hash,
                object_hash=supplied_object_hash,
                scope_hash=supplied_scope_hash,
                base_version=base_version,
                reviewed_at=at,
            )
            updated = replace(
                item,
                status=(
                    ChangeRequestStatus.APPROVED if decision == "APPROVED" else ChangeRequestStatus.REJECTED
                ),
                review=review,
                version=item.version + 1,
            )
            self._metric_change_requests[item.request_id] = updated
            return updated

        return self._write(command, operation_fn)

    def apply_metric_change_request(
        self,
        request_id: str,
        *,
        expected_version: int,
        actor_id: str,
        supplied_payload_hash: str,
        supplied_object_hash: str,
        supplied_scope_hash: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        def operation_fn() -> tuple[MetricChangeRequestRecord, MetricVersionRecord]:
            item = self._metric_change_requests.get(request_id)
            if item is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The request was not found.")
            self._version_guard(item.version, expected_version)
            actor = self._users.get(actor_id)
            if actor is None or SystemRole.PLATFORM_SUPER_ADMIN not in actor.roles:
                raise MetadataRepositoryError(
                    403,
                    "METRIC_GLOBAL_APPLY_FORBIDDEN",
                    "Only a platform super administrator may apply the global protocol registry.",
                )
            if item.scope_hash != canonical_json_hash({"scope": "PROTOCOL_REGISTRY"}):
                raise MetadataRepositoryError(
                    409,
                    "METRIC_APPLICATION_SCOPE_MISMATCH",
                    "The request is not bound to the global protocol registry.",
                )
            if item.status is not ChangeRequestStatus.APPROVED or item.review is None:
                raise MetadataRepositoryError(
                    409, "METRIC_REQUEST_NOT_APPROVED", "Only an approved metric request may be applied."
                )
            if item.application_consumed_at is not None:
                raise MetadataRepositoryError(
                    409, "METRIC_APPLICATION_ALREADY_CONSUMED", "The request was already applied."
                )
            if actor_id == item.submitted_by:
                raise MetadataRepositoryError(
                    403, "METRIC_SELF_APPLY_FORBIDDEN", "The maker cannot apply the same request."
                )
            if (
                supplied_payload_hash != item.payload_hash
                or supplied_object_hash != item.object_hash
                or supplied_scope_hash != item.scope_hash
            ):
                raise MetadataRepositoryError(
                    409, "METRIC_APPLICATION_BINDING_MISMATCH", "Application hashes do not match."
                )
            current_no = self._metric_current_versions.get(item.code)
            if current_no != (item.base_version or None):
                raise MetadataRepositoryError(
                    409, "METRIC_BASE_VERSION_CHANGED", "The current registry version changed."
                )
            if _direction_for(item.code) is not item.direction_domain:
                raise MetadataRepositoryError(
                    422, "METRIC_DIRECTION_DOMAIN_MISMATCH", "The code direction changed."
                )
            proposed = item.proposed_version
            current = next((version for version in self._metric_versions.get(item.code, ())
                            if version.effective and version.version_no == current_no), None)
            validate_metric_semantics(
                code=item.code, unit=proposed.unit, value_type=proposed.value_type,
                metadata=proposed.metadata, current=current,
            )
            if _debug_reserved(item.code) and proposed.registry_status not in {
                "TEST_ONLY",
                "DEPRECATED",
            }:
                raise MetadataRepositoryError(
                    422,
                    "METRIC_DEBUG_DOMAIN_PRODUCTION_FORBIDDEN",
                    "A debug-reserved code cannot be applied for production.",
                )
            effective = replace(proposed, effective=True, status="EFFECTIVE")
            versions = self._metric_versions.setdefault(item.code, [])
            previous_indexes = [index for index, version in enumerate(versions) if version.effective]
            if item.base_version == 0:
                if previous_indexes:
                    raise MetadataRepositoryError(
                        409,
                        "METRIC_EFFECTIVE_VERSION_CONFLICT",
                        "A new code cannot already have an effective version.",
                    )
            elif len(previous_indexes) != 1:
                raise MetadataRepositoryError(
                    409,
                    "METRIC_EFFECTIVE_VERSION_CONFLICT",
                    "The metric must have exactly one current effective version.",
                )
            else:
                previous_index = previous_indexes[0]
                previous = versions[previous_index]
                if previous.version_no != item.base_version:
                    raise MetadataRepositoryError(
                        409,
                        "METRIC_BASE_VERSION_CHANGED",
                        "The current registry version changed.",
                    )
                versions[previous_index] = replace(previous, effective=False, status="SUPERSEDED")
            versions.append(effective)
            self._metric_current_versions[item.code] = effective.version_no
            self._metrics[item.code] = MetricDefinitionRecord(
                code=effective.code,
                name=effective.name,
                unit=effective.unit,
                value_type=effective.value_type,
                registry_status=effective.registry_status,
            )
            result_hash = canonical_json_hash(
                {
                    "request_id": item.request_id,
                    "metric_snapshot_hash": effective.snapshot_hash,
                    "registry_only": True,
                    "schema_statements_executed": 0,
                }
            )
            updated = replace(
                item,
                status=ChangeRequestStatus.APPLIED,
                applied_by=actor_id,
                applied_at=at,
                application_result_hash=result_hash,
                application_consumed_at=at,
                version=item.version + 1,
            )
            self._metric_change_requests[item.request_id] = updated
            return updated, effective

        return self._write(command, operation_fn)

    def _manifest_observations_locked(
        self,
        *,
        organization_id: str,
        station_id: str | None,
        time_from: datetime,
        time_to: datetime,
    ) -> list[ObservationFactRecord]:
        station_ids = {
            item.station_id
            for item in self._stations.values()
            if item.organization_id == organization_id
            and (station_id is None or item.station_id == station_id)
        }
        return sorted(
            (
                item
                for item in self._observations.values()
                if item.station_id in station_ids and time_from <= item.observed_at < time_to
            ),
            key=lambda item: (item.observed_at, item.event_id),
        )

    def create_export_job(
        self,
        *,
        export_kind: str,
        organization_id: str,
        station_id: str | None,
        time_from: datetime,
        time_to: datetime,
        production_claim: bool,
        actor_id: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        def operation_fn() -> AdminJobRecord:
            if export_kind not in {"AUDIT", "CREDIT_EVIDENCE"}:
                raise MetadataRepositoryError(
                    422, "EXPORT_KIND_INVALID", "Export kind must be AUDIT or CREDIT_EVIDENCE."
                )
            if production_claim and export_kind != "CREDIT_EVIDENCE":
                raise MetadataRepositoryError(
                    422,
                    "PRODUCTION_CLAIM_EXPORT_KIND_INVALID",
                    "Only a credit evidence export may request production eligibility.",
                )
            if time_from.tzinfo is None or time_to.tzinfo is None or time_from >= time_to:
                raise MetadataRepositoryError(
                    422, "EXPORT_TIME_RANGE_INVALID", "Export requires a bounded time range."
                )
            organization = self._organizations.get(organization_id)
            station = self._stations.get(station_id) if station_id else None
            if organization is None or (
                station_id is not None and (station is None or station.organization_id != organization_id)
            ):
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The export scope was not found.")
            observations = self._manifest_observations_locked(
                organization_id=organization_id,
                station_id=station_id,
                time_from=time_from,
                time_to=time_to,
            )
            observation_ids = {item.event_id for item in observations}
            corrections = sorted(
                (
                    item
                    for item in self._telemetry_corrections.values()
                    if item.observation_event_id in observation_ids
                ),
                key=lambda item: (item.observation_event_id, item.created_at, item.correction_id),
            )
            audits = sorted(
                (
                    item
                    for item in self._audit_events
                    if item.organization_id == organization_id
                    and (station_id is None or item.station_id == station_id)
                    and time_from <= item.occurred_at < time_to
                ),
                key=lambda item: (item.occurred_at, item.event_id),
            )
            scoped_stations = [
                value
                for value in self._stations.values()
                if value.organization_id == organization_id
                and (station_id is None or value.station_id == station_id)
            ]
            organization_verified = (
                organization.data_truth is DataTruth.FIELD_VERIFIED and organization.field_telemetry_verified
            )
            stations_verified = bool(scoped_stations) and all(
                value.data_truth is DataTruth.FIELD_VERIFIED and value.field_telemetry_verified
                for value in scoped_stations
            )
            facts_present = bool(observations)
            facts_real_source = all(item.source_type in _REAL_SOURCE_TYPES for item in observations)
            facts_verified = facts_present and all(item.field_verified for item in observations)
            evidence_production_eligible = (
                organization_verified
                and stations_verified
                and facts_present
                and facts_real_source
                and facts_verified
            )
            test_only = (
                organization.data_truth is DataTruth.TEST_ONLY
                or organization.source_type == "TEST_GENERATOR"
                or any(value.data_truth is DataTruth.TEST_ONLY for value in scoped_stations)
                or any(value.source_type == "TEST_GENERATOR" for value in scoped_stations)
                or any(item.source_type == "TEST_GENERATOR" for item in observations)
            )
            ai_derived = any(item.source_type == "AI_DERIVED" for item in observations)
            if test_only:
                classification = "TEST_ONLY"
                source_disclosure = (
                    "TEST_GENERATOR or TEST_ONLY scope; test evidence only; not production attestation"
                )
            elif ai_derived:
                classification = "AI_DERIVED_UNVERIFIED"
                source_disclosure = (
                    "AI_DERIVED facts are unverified and cannot support production attestation"
                )
            elif not evidence_production_eligible:
                classification = "FIELD_UNVERIFIED"
                source_disclosure = "FIELD_UNVERIFIED scope or fact; production attestation is not permitted"
            else:
                classification = "PRODUCTION_EVIDENCE_CANDIDATE"
                source_disclosure = (
                    "FIELD_VERIFIED scope and verified DEVICE/MANUAL/LAB facts; "
                    "external attestation not performed"
                )
            production_eligible = export_kind == "CREDIT_EVIDENCE" and evidence_production_eligible
            if production_claim and not production_eligible:
                if test_only:
                    reason_code = "TEST_DATA_PRODUCTION_ATTESTATION_FORBIDDEN"
                    message = "TEST_GENERATOR evidence cannot be labelled as production attestation."
                else:
                    reason_code = "EVIDENCE_PRODUCTION_ATTESTATION_FORBIDDEN"
                    message = (
                        "Production credit evidence requires FIELD_VERIFIED scope and verified "
                        "DEVICE/MANUAL/LAB facts."
                    )
                raise MetadataRepositoryError(409, reason_code, message)
            manifest = {
                "manifest_version": "huahai-governance-export/v1",
                "export_kind": export_kind,
                "scope": {
                    "organization_id": organization_id,
                    "station_id": station_id,
                    "time_from": time_from.isoformat(),
                    "time_to": time_to.isoformat(),
                },
                "classification": classification,
                "production_attestation_eligible": production_eligible,
                "source_disclosure": source_disclosure,
                "production_eligibility_checks": {
                    "organization_field_verified": organization_verified,
                    "all_scoped_stations_field_verified": stations_verified,
                    "facts_present": facts_present,
                    "all_fact_sources_allowed": facts_real_source,
                    "all_facts_field_verified": facts_verified,
                },
                "observations": [_primitive(asdict(item)) for item in observations],
                "telemetry_correction_chain": [_primitive(asdict(item)) for item in corrections],
                "audit_events": [_primitive(asdict(item)) for item in audits],
                "external_operations": {
                    "oss_upload_attempted": False,
                    "signature_created": False,
                    "attestation_submitted": False,
                },
            }
            manifest_hash = canonical_json_hash(manifest)
            artifact = ExportArtifactRecord(
                manifest=manifest,
                manifest_sha256=manifest_hash,
                classification=classification,
                production_attestation_eligible=production_eligible,
            )
            job = AdminJobRecord(
                job_id=uuid4().hex,
                job_type=AdminJobType.AUDIT_EXPORT,
                organization_id=organization_id,
                station_id=station_id,
                input_hash=canonical_json_hash(
                    {
                        "export_kind": export_kind,
                        "scope": manifest["scope"],
                        "production_claim": production_claim,
                    }
                ),
                plan_hash=manifest_hash,
                status=AdminJobStatus.PENDING,
                created_by=actor_id,
                created_at=at,
                artifact=artifact,
            )
            self._admin_jobs[job.job_id] = job
            return job

        return self._write(command, operation_fn)

    def run_pending_export_job(self, job_id: str, *, at: datetime) -> AdminJobRecord:
        """Memory worker transition; it performs no upload, signing, or attestation."""

        with self._lock:
            item = self._admin_jobs.get(job_id)
            if item is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The job was not found.")
            if item.job_type is not AdminJobType.AUDIT_EXPORT:
                raise MetadataRepositoryError(
                    409, "JOB_EXECUTION_NOT_REGISTERED", "This Phase 5 job has no execution adapter."
                )
            if item.status is not AdminJobStatus.PENDING or item.artifact is None:
                raise MetadataRepositoryError(
                    409, "JOB_STATE_CONFLICT", "Only a pending export job can be materialized."
                )
            running = replace(
                item,
                status=AdminJobStatus.RUNNING,
                started_at=at,
                attempts=item.attempts + 1,
                version=item.version + 1,
            )
            finished = replace(
                running,
                status=AdminJobStatus.SUCCEEDED,
                finished_at=at,
                version=running.version + 1,
            )
            self._admin_jobs[job_id] = finished
            return deepcopy(finished)

    def create_td_cleanup_dry_run(
        self,
        *,
        organization_id: str,
        station_id: str,
        gateway_id: str,
        sensor_id: str,
        metric_code: int,
        time_from: datetime | None,
        time_to: datetime | None,
        source_type: str,
        trace_id: str | None,
        import_batch: str | None,
        actor_id: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        def operation_fn() -> AdminJobRecord:
            if time_from is None or time_to is None:
                raise MetadataRepositoryError(
                    422, "CLEANUP_TIME_RANGE_REQUIRED", "A cleanup dry-run requires both time bounds."
                )
            if time_from.tzinfo is None or time_to.tzinfo is None or time_from >= time_to:
                raise MetadataRepositoryError(
                    422, "CLEANUP_TIME_RANGE_INVALID", "The cleanup time range is invalid."
                )
            station = self._stations.get(station_id)
            if station is None or station.organization_id != organization_id:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The cleanup scope was not found.")
            exact_identifiers = (organization_id, station_id, gateway_id, sensor_id)
            if any(not value.strip() or "*" in value for value in exact_identifiers):
                raise MetadataRepositoryError(
                    422, "CLEANUP_SCOPE_NOT_EXACT", "Cleanup requires exact non-wildcard identifiers."
                )
            _direction_for(metric_code)
            if source_type not in _CLEANUP_SOURCE_TYPES:
                raise MetadataRepositoryError(
                    422, "CLEANUP_SOURCE_INVALID", "Cleanup source_type is invalid."
                )
            if not (trace_id and trace_id.strip()) and not (import_batch and import_batch.strip()):
                raise MetadataRepositoryError(
                    422,
                    "CLEANUP_TRACE_OR_BATCH_REQUIRED",
                    "An exact trace_id or import_batch is required.",
                )
            candidates = [
                item
                for item in self._observations.values()
                if item.station_id == station_id
                and item.gateway_id == gateway_id
                and item.sensor_id == sensor_id
                and item.metric_code == metric_code
                and time_from <= item.observed_at < time_to
                and item.source_type == source_type
                and (trace_id is None or item.trace_id == trace_id)
                and (import_batch is None or item.import_batch == import_batch)
            ]
            event_ids = {item.event_id for item in candidates}
            ingest_ids = {item.ingest_message_id for item in candidates}
            correction_count = sum(
                item.observation_event_id in event_ids for item in self._telemetry_corrections.values()
            )
            advice_refs = sum(
                evidence.source_id in event_ids
                for advice in self._advices.values()
                for evidence in advice.evidence
            )
            feeding_refs = sum(
                evidence.source_id in event_ids
                for plan in self._feeding_plans.values()
                for evidence in plan.evidence
            )
            normalized = {
                "organization_id": organization_id,
                "station_id": station_id,
                "gateway_id": gateway_id,
                "sensor_id": sensor_id,
                "metric_code": metric_code,
                "time_from": time_from.isoformat(),
                "time_to": time_to.isoformat(),
                "source_type": source_type,
                "trace_id": trace_id,
                "import_batch": import_batch,
            }
            plan_hash = canonical_json_hash(normalized)
            plan = TdCleanupPlanRecord(
                organization_id=organization_id,
                station_id=station_id,
                gateway_id=gateway_id,
                sensor_id=sensor_id,
                metric_code=metric_code,
                time_from=time_from,
                time_to=time_to,
                source_type=source_type,
                trace_id=trace_id,
                import_batch=import_batch,
                plan_hash=plan_hash,
                dry_run_counts={
                    "tdengine_rows_estimated": len(candidates),
                    "postgres_observation_events": len(event_ids),
                    "postgres_ingest_messages": len(ingest_ids),
                    "telemetry_corrections": correction_count,
                    "decision_advice_evidence_refs": advice_refs,
                    "feeding_plan_evidence_refs": feeding_refs,
                    "audit_events_in_scope": sum(
                        event.organization_id == organization_id
                        and event.station_id == station_id
                        and time_from <= event.occurred_at < time_to
                        for event in self._audit_events
                    ),
                },
            )
            job = AdminJobRecord(
                job_id=uuid4().hex,
                job_type=AdminJobType.TEST_DATA_CLEANUP,
                organization_id=organization_id,
                station_id=station_id,
                input_hash=plan_hash,
                plan_hash=plan_hash,
                status=AdminJobStatus.PENDING,
                created_by=actor_id,
                created_at=at,
                cleanup_plan=plan,
            )
            self._admin_jobs[job.job_id] = job
            return job

        return self._write(command, operation_fn)

    def list_admin_jobs(self) -> list[AdminJobRecord]:
        with self._lock:
            return deepcopy(sorted(self._admin_jobs.values(), key=lambda item: item.job_id))

    def get_admin_job(self, job_id: str) -> AdminJobRecord | None:
        with self._lock:
            return deepcopy(self._admin_jobs.get(job_id))


__all__ = ["Phase5GovernanceMixin"]
