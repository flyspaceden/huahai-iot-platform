"""Phase 3 quality-domain persistence for the explicit memory-demo adapter.

The lock provides atomic mutation plus success audit in this one-process demo.
It is deliberately not an object-store implementation: attachments are metadata
only and remain quarantined until a future isolated scan service clears them.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from datetime import datetime
from typing import Any
from uuid import uuid4

from .metadata_repository import MetadataRepositoryError, WriteCommand, WriteResult
from .models import (
    AlertRecord,
    AlertStatus,
    AttachmentStatus,
    BatchStatus,
    ChangeRequestRecord,
    ChangeRequestReview,
    ChangeRequestStatus,
    InspectionAttachmentRecord,
    InspectionRecord,
    InspectionStatus,
    ProductionBatchRecord,
    StationStatus,
)
from .security import canonical_json_hash


class Phase3QualityMixin:
    """Batch, inspection and alert methods mixed into the in-memory repository."""

    def _init_phase3_quality(
        self,
        *,
        batches: tuple[ProductionBatchRecord, ...] | list[ProductionBatchRecord] = (),
        inspections: tuple[InspectionRecord, ...] | list[InspectionRecord] = (),
        attachments: tuple[InspectionAttachmentRecord, ...] | list[InspectionAttachmentRecord] = (),
        alerts: tuple[AlertRecord, ...] | list[AlertRecord] = (),
    ) -> None:
        self._batches = {item.batch_id: item for item in batches}
        self._inspections = {item.inspection_id: item for item in inspections}
        self._attachments = {item.attachment_id: item for item in attachments}
        self._alerts = {item.alert_id: item for item in alerts}
        if len(self._batches) != len(batches) or len({item.batch_code for item in batches}) != len(batches):
            raise ValueError("batches must have unique ids and codes")
        if len(self._inspections) != len(inspections) or len(self._attachments) != len(attachments):
            raise ValueError("inspection ids and attachment ids must be unique")
        if len(self._alerts) != len(alerts):
            raise ValueError("alert ids must be unique")
        if any(item.station_id not in self._stations for item in batches):
            raise ValueError("every batch must reference a known station")
        if any(item.batch_id not in self._batches for item in inspections):
            raise ValueError("every inspection must reference a known batch")
        if any(item.inspection_id not in self._inspections for item in attachments):
            raise ValueError("every attachment must reference a known inspection")
        if any(item.station_id not in self._stations for item in alerts):
            raise ValueError("every alert must reference a known station")

    def _batch_locked(self, identifier: str) -> ProductionBatchRecord | None:
        return self._batches.get(identifier) or next(
            (item for item in self._batches.values() if item.batch_code == identifier), None
        )

    def list_batches(self) -> list[ProductionBatchRecord]:
        with self._lock:
            return deepcopy(sorted(self._batches.values(), key=lambda item: item.batch_code))

    def get_batch(self, identifier: str) -> ProductionBatchRecord | None:
        with self._lock:
            return deepcopy(self._batch_locked(identifier))

    def create_batch(
        self,
        *,
        station_id: str,
        batch_code: str,
        commodity: str,
        planned_started_at: datetime | None,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> ProductionBatchRecord:
            if station_id not in self._stations:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            if self._batch_locked(batch_code) is not None:
                raise MetadataRepositoryError(409, "BATCH_CODE_CONFLICT", "The batch code already exists.")
            item = ProductionBatchRecord(
                batch_id=uuid4().hex,
                station_id=station_id,
                batch_code=batch_code,
                commodity=commodity,
                planned_started_at=planned_started_at,
            )
            self._batches[item.batch_id] = item
            return item

        return self._write(command, operation)

    def update_batch(
        self, identifier: str, *, expected_version: int, changes: dict[str, object], command: WriteCommand
    ) -> WriteResult:
        def operation() -> ProductionBatchRecord:
            item = self._batch_locked(identifier)
            if item is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            self._version_guard(item.version, expected_version)
            if item.status is not BatchStatus.PLANNED:
                raise MetadataRepositoryError(
                    409, "BATCH_PATCH_PLANNED_ONLY", "Only a planned batch may be changed."
                )
            updated = replace(item, **changes, version=item.version + 1)
            self._batches[item.batch_id] = updated
            return updated

        return self._write(command, operation)

    def transition_batch(
        self, identifier: str, *, expected_version: int, target_status: BatchStatus, command: WriteCommand
    ) -> WriteResult:
        allowed = {
            BatchStatus.PLANNED: {BatchStatus.ACTIVE, BatchStatus.CANCELLED},
            BatchStatus.ACTIVE: {BatchStatus.COMPLETED, BatchStatus.CANCELLED},
            BatchStatus.COMPLETED: set(),
            BatchStatus.CANCELLED: set(),
        }

        def operation() -> ProductionBatchRecord:
            item = self._batch_locked(identifier)
            if item is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            self._version_guard(item.version, expected_version)
            if target_status not in allowed[item.status]:
                raise MetadataRepositoryError(
                    409, "STATE_TRANSITION_INVALID", "The requested state transition is not allowed."
                )
            if item.status is BatchStatus.ACTIVE and target_status is BatchStatus.CANCELLED:
                raise MetadataRepositoryError(
                    409,
                    "BATCH_CANCEL_CHANGE_REQUEST_REQUIRED",
                    "Cancelling an active batch requires an approved change request.",
                )
            if target_status is BatchStatus.ACTIVE:
                station = self._stations[item.station_id]
                if StationStatus(station.status) is not StationStatus.ACTIVE:
                    raise MetadataRepositoryError(
                        409, "BATCH_ACTIVE_STATION_REQUIRED", "An active station is required."
                    )
                if any(
                    b.station_id == item.station_id
                    and b.status is BatchStatus.ACTIVE
                    and b.batch_id != item.batch_id
                    for b in self._batches.values()
                ) and any(
                    str(sensor.status) == "ACTIVE"
                    and sensor.metric_code // 100 in {422, 423, 424}
                    and self._gateways[sensor.gateway_id].station_id == item.station_id
                    for sensor in self._sensors.values()
                ):
                    raise MetadataRepositoryError(
                        409,
                        "BATCH_SCOPED_DEVICE_BINDING_REQUIRED",
                        "Existing stock-scoped probes need an explicit batch binding "
                        "before activating another batch.",
                    )
            updated = replace(item, status=target_status, version=item.version + 1)
            self._batches[item.batch_id] = updated
            return updated

        return self._write(command, operation)

    def list_inspections(self) -> list[InspectionRecord]:
        with self._lock:
            return deepcopy(sorted(self._inspections.values(), key=self.inspection_cursor_key))

    @staticmethod
    def inspection_cursor_key(item: InspectionRecord) -> str:
        """The list ordering and cursor identity are deliberately identical."""
        return f"{item.batch_id}\x00{item.revision_no:012d}\x00{item.inspection_id}"

    def get_inspection(self, inspection_id: str) -> InspectionRecord | None:
        with self._lock:
            return deepcopy(self._inspections.get(inspection_id))

    def list_inspection_attachments(self, inspection_id: str) -> list[InspectionAttachmentRecord]:
        with self._lock:
            return deepcopy(
                sorted(
                    (item for item in self._attachments.values() if item.inspection_id == inspection_id),
                    key=lambda item: item.attachment_id,
                )
            )

    def create_inspection(
        self,
        *,
        batch_id: str,
        result_payload: dict[str, object],
        source_type: str,
        actor_id: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> InspectionRecord:
            batch = self._batch_locked(batch_id)
            if batch is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            station = self._stations[batch.station_id]
            if station.source_type == "TEST_GENERATOR" and source_type in {"LAB", "DEVICE"}:
                raise MetadataRepositoryError(
                    409,
                    "TEST_GENERATOR_SOURCE_FORBIDDEN",
                    "Test-generator data cannot be recorded as laboratory or device evidence.",
                )
            next_revision = 1 + max(
                (
                    candidate.revision_no
                    for candidate in self._inspections.values()
                    if candidate.batch_id == batch.batch_id
                ),
                default=0,
            )
            item = InspectionRecord(
                uuid4().hex,
                batch.batch_id,
                next_revision,
                InspectionStatus.PENDING,
                deepcopy(result_payload),
                canonical_json_hash(result_payload),
                actor_id,
                source_type,
                at,
            )
            self._inspections[item.inspection_id] = item
            return item

        return self._write(command, operation)

    def append_inspection_revision(
        self,
        inspection_id: str,
        *,
        result_payload: dict[str, object],
        source_type: str,
        expected_version: int,
        actor_id: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> InspectionRecord:
            prior = self._inspections.get(inspection_id)
            if prior is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            self._version_guard(prior.version, expected_version)
            if prior.status not in {
                InspectionStatus.PASS,
                InspectionStatus.FAIL,
                InspectionStatus.INCONCLUSIVE,
            }:
                raise MetadataRepositoryError(
                    409,
                    "INSPECTION_REVISION_FINALIZED_PARENT_REQUIRED",
                    "A revision may only follow a finalized inspection.",
                )
            if any(
                candidate.supersedes_inspection_id == prior.inspection_id
                and candidate.status is not InspectionStatus.CANCELLED
                for candidate in self._inspections.values()
            ):
                raise MetadataRepositoryError(
                    409,
                    "INSPECTION_REVISION_LEAF_REQUIRED",
                    "A revision may only supersede the current effective leaf.",
                )
            batch = self._batches[prior.batch_id]
            station = self._stations[batch.station_id]
            if station.source_type == "TEST_GENERATOR" and source_type in {"LAB", "DEVICE"}:
                raise MetadataRepositoryError(
                    409,
                    "TEST_GENERATOR_SOURCE_FORBIDDEN",
                    "Test-generator data cannot be recorded as laboratory or device evidence.",
                )
            root_id = prior.original_inspection_id or prior.inspection_id
            next_revision = 1 + max(
                candidate.revision_no
                for candidate in self._inspections.values()
                if (candidate.original_inspection_id or candidate.inspection_id) == root_id
            )
            item = InspectionRecord(
                uuid4().hex,
                prior.batch_id,
                next_revision,
                InspectionStatus.PENDING,
                deepcopy(result_payload),
                canonical_json_hash(result_payload),
                actor_id,
                source_type,
                at,
                original_inspection_id=root_id,
                supersedes_inspection_id=prior.inspection_id,
            )
            self._inspections[item.inspection_id] = item
            return item

        return self._write(command, operation)

    def cancel_pending_inspection(
        self,
        inspection_id: str,
        *,
        expected_version: int,
        reason: str,
        actor_id: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> InspectionRecord:
            item = self._inspections.get(inspection_id)
            if item is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            self._version_guard(item.version, expected_version)
            if item.status is not InspectionStatus.PENDING:
                raise MetadataRepositoryError(
                    409,
                    "INSPECTION_CANCEL_PENDING_REQUIRED",
                    "Only a pending inspection revision may be cancelled.",
                )
            if not reason.strip():
                raise MetadataRepositoryError(
                    422, "INSPECTION_CANCELLATION_REASON_REQUIRED", "A cancellation reason is required."
                )
            updated = replace(
                item,
                status=InspectionStatus.CANCELLED,
                cancelled_at=at,
                cancelled_by=actor_id,
                cancellation_reason=reason,
                version=item.version + 1,
            )
            self._inspections[item.inspection_id] = updated
            return updated

        return self._write(command, operation)

    def register_inspection_attachment(
        self,
        inspection_id: str,
        *,
        filename: str,
        content_type: str,
        byte_size: int,
        sha256: str,
        actor_id: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> InspectionAttachmentRecord:
            inspection = self._inspections.get(inspection_id)
            if inspection is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            if inspection.status is not InspectionStatus.PENDING:
                raise MetadataRepositoryError(
                    409, "INSPECTION_FINALIZED_IMMUTABLE", "A finalized inspection cannot be changed."
                )
            if any(
                item.inspection_id == inspection_id and item.sha256 == sha256
                for item in self._attachments.values()
            ):
                raise MetadataRepositoryError(
                    409,
                    "ATTACHMENT_SHA256_DUPLICATE",
                    "This attachment is already registered for the inspection.",
                )
            item = InspectionAttachmentRecord(
                uuid4().hex,
                inspection_id,
                filename,
                content_type,
                byte_size,
                sha256,
                AttachmentStatus.QUARANTINED,
                actor_id,
                at,
            )
            self._attachments[item.attachment_id] = item
            return item

        return self._write(command, operation)

    def create_change_request(
        self,
        *,
        action: str,
        object_type: str,
        object_id: str,
        base_version: int,
        payload: dict[str, object],
        expires_at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        if action not in {"inspection.finalize", "batch.cancel"}:
            return super().create_change_request(
                action=action,
                object_type=object_type,
                object_id=object_id,
                base_version=base_version,
                payload=payload,
                expires_at=expires_at,
                command=command,
            )

        def operation() -> ChangeRequestRecord:
            if expires_at <= command.audit_event.occurred_at:
                raise MetadataRepositoryError(
                    422, "CHANGE_REQUEST_EXPIRY_INVALID", "The change request expiry must be in the future."
                )
            target, station = self._phase3_change_target_locked(action, object_type, object_id)
            self._version_guard(target.version, base_version)
            self._validate_phase3_change_payload(action, target, payload)
            item = ChangeRequestRecord(
                request_id=uuid4().hex,
                action=action,
                object_type=object_type,
                object_id=object_id,
                organization_id=station.organization_id,
                station_id=station.station_id,
                payload=deepcopy(payload),
                payload_hash=canonical_json_hash(payload),
                scope_hash=canonical_json_hash(
                    {"organization_id": station.organization_id, "station_id": station.station_id}
                ),
                object_hash=canonical_json_hash(self._phase3_target_snapshot(target)),
                base_version=base_version,
                status=ChangeRequestStatus.DRAFT,
                created_by=command.actor_id,
                expires_at=expires_at,
            )
            self._change_requests[item.request_id] = item
            return item

        return self._write(command, operation)

    def submit_change_request(
        self, request_id: str, *, actor_id: str, at: datetime, command: WriteCommand
    ) -> WriteResult:
        item = self._change_requests.get(request_id)
        if item is None or item.action not in {"inspection.finalize", "batch.cancel"}:
            return super().submit_change_request(request_id, actor_id=actor_id, at=at, command=command)

        def operation() -> ChangeRequestRecord:
            current = self._change_requests[request_id]
            if current.created_by != actor_id:
                raise MetadataRepositoryError(
                    403, "CHANGE_REQUEST_MAKER_REQUIRED", "Only the maker can submit this request."
                )
            if current.expires_at <= at:
                raise MetadataRepositoryError(
                    409, "CHANGE_REQUEST_EXPIRED", "The change request has expired."
                )
            if current.status is not ChangeRequestStatus.DRAFT:
                raise MetadataRepositoryError(
                    409,
                    "CHANGE_REQUEST_STATE_CONFLICT",
                    "The change request cannot be submitted in its current state.",
                )
            self._assert_phase3_change_binding_locked(current)
            updated = replace(
                current,
                status=ChangeRequestStatus.PENDING_REVIEW,
                submitted_at=at,
                version=current.version + 1,
            )
            self._change_requests[request_id] = updated
            return updated

        return self._write(command, operation)

    def review_change_request(
        self,
        request_id: str,
        *,
        reviewer_id: str,
        decision: str,
        supplied_payload_hash: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        item = self._change_requests.get(request_id)
        if item is None or item.action not in {"inspection.finalize", "batch.cancel"}:
            return super().review_change_request(
                request_id,
                reviewer_id=reviewer_id,
                decision=decision,
                supplied_payload_hash=supplied_payload_hash,
                at=at,
                command=command,
            )

        def operation() -> ChangeRequestRecord:
            current = self._change_requests[request_id]
            if current.status is not ChangeRequestStatus.PENDING_REVIEW:
                raise MetadataRepositoryError(
                    409, "CHANGE_REQUEST_STATE_CONFLICT", "The change request is not pending review."
                )
            if current.expires_at <= at:
                raise MetadataRepositoryError(
                    409, "CHANGE_REQUEST_EXPIRED", "The change request has expired."
                )
            if reviewer_id == current.created_by:
                raise MetadataRepositoryError(
                    403, "CHANGE_REQUEST_SELF_REVIEW_FORBIDDEN", "The maker cannot review the same request."
                )
            if current.action == "inspection.finalize":
                target, _station = self._phase3_change_target_locked(
                    current.action, current.object_type, current.object_id
                )
                assert isinstance(target, InspectionRecord)
                if reviewer_id == target.created_by:
                    raise MetadataRepositoryError(
                        403,
                        "INSPECTION_MAKER_CHECKER_FORBIDDEN",
                        "The original inspection maker cannot approve its finalization.",
                    )
            if supplied_payload_hash != current.payload_hash:
                raise MetadataRepositoryError(
                    409,
                    "CHANGE_REQUEST_HASH_MISMATCH",
                    "The reviewed payload hash does not match the frozen request.",
                )
            self._assert_phase3_change_binding_locked(current)
            review = ChangeRequestReview(
                review_id=uuid4().hex,
                reviewer_id=reviewer_id,
                decision=decision,
                action=current.action,
                object_type=current.object_type,
                object_id=current.object_id,
                base_version=current.base_version,
                payload_hash=current.payload_hash,
                scope_hash=current.scope_hash,
                object_hash=current.object_hash,
                reviewed_at=at,
            )
            updated = replace(
                current,
                reviews=(*current.reviews, review),
                status=ChangeRequestStatus.APPROVED
                if decision == "APPROVE"
                else ChangeRequestStatus.REJECTED,
                version=current.version + 1,
            )
            self._change_requests[request_id] = updated
            return updated

        return self._write(command, operation)

    def apply_phase3_change_request(
        self,
        request_id: str,
        *,
        actor_id: str,
        supplied_payload_hash: str,
        expected_action: str,
        expected_object_id: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> tuple[ChangeRequestRecord, InspectionRecord | ProductionBatchRecord]:
            item = self._change_requests.get(request_id)
            if item is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            if item.action != expected_action or item.object_id != expected_object_id:
                raise MetadataRepositoryError(
                    409, "CHANGE_REQUEST_BINDING_INVALID", "The approval is bound to a different target."
                )
            if item.status is ChangeRequestStatus.APPLIED:
                raise MetadataRepositoryError(
                    409, "CHANGE_REQUEST_ALREADY_APPLIED", "An applied approval cannot be reused."
                )
            if item.status is not ChangeRequestStatus.APPROVED:
                raise MetadataRepositoryError(
                    409, "CHANGE_REQUEST_STATE_CONFLICT", "The change request is not approved."
                )
            if item.expires_at <= at:
                raise MetadataRepositoryError(
                    409, "CHANGE_REQUEST_EXPIRED", "The change request has expired."
                )
            target = self._assert_phase3_change_binding_locked(item)
            if item.action == "inspection.finalize":
                assert isinstance(target, InspectionRecord)
                if actor_id == target.created_by:
                    raise MetadataRepositoryError(
                        403,
                        "INSPECTION_MAKER_CHECKER_FORBIDDEN",
                        "The original inspection maker cannot apply its finalization.",
                    )
            if actor_id == item.created_by or not any(
                review.reviewer_id == actor_id and review.decision == "APPROVE" for review in item.reviews
            ):
                raise MetadataRepositoryError(
                    403,
                    "CHANGE_REQUEST_APPROVING_CHECKER_REQUIRED",
                    "The approving checker must apply the frozen request.",
                )
            if supplied_payload_hash != item.payload_hash:
                raise MetadataRepositoryError(
                    409,
                    "CHANGE_REQUEST_HASH_MISMATCH",
                    "The applied payload hash does not match the frozen request.",
                )
            if item.action == "inspection.finalize":
                assert isinstance(target, InspectionRecord)
                result_status = InspectionStatus(str(item.payload["target_status"]))
                if not target.result_payload:
                    raise MetadataRepositoryError(
                        422,
                        "INSPECTION_RESULT_REQUIRED",
                        "A final inspection requires a non-empty conclusion.",
                    )
                if any(
                    attachment.inspection_id == target.inspection_id
                    and attachment.storage_status is not AttachmentStatus.CLEARED
                    for attachment in self._attachments.values()
                ):
                    raise MetadataRepositoryError(
                        409,
                        "INSPECTION_ATTACHMENT_QUARANTINED",
                        "Quarantined attachments cannot be finalized.",
                    )
                updated_target = replace(
                    target,
                    status=result_status,
                    finalized_at=at,
                    finalized_by=actor_id,
                    version=target.version + 1,
                )
                self._inspections[target.inspection_id] = updated_target
            else:
                assert isinstance(target, ProductionBatchRecord)
                updated_target = replace(target, status=BatchStatus.CANCELLED, version=target.version + 1)
                self._batches[target.batch_id] = updated_target
            updated_request = replace(
                item,
                status=ChangeRequestStatus.APPLIED,
                applied_at=at,
                applied_by=actor_id,
                version=item.version + 1,
            )
            self._change_requests[item.request_id] = updated_request
            return updated_request, updated_target

        return self._write(command, operation)

    def _phase3_change_target_locked(
        self, action: str, object_type: str, object_id: str
    ) -> tuple[InspectionRecord | ProductionBatchRecord, Any]:
        if action == "inspection.finalize" and object_type == "inspection":
            target = self._inspections.get(object_id)
            if target is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            batch = self._batches[target.batch_id]
        elif action == "batch.cancel" and object_type == "batch":
            target = self._batch_locked(object_id)
            if target is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            batch = target
        else:
            raise MetadataRepositoryError(
                422, "CHANGE_REQUEST_ACTION_UNSUPPORTED", "This action does not match the target type."
            )
        return target, self._stations[batch.station_id]

    @staticmethod
    def _phase3_target_snapshot(target: InspectionRecord | ProductionBatchRecord) -> dict[str, object]:
        if isinstance(target, InspectionRecord):
            return {
                "inspection_id": target.inspection_id,
                "batch_id": target.batch_id,
                "status": target.status.value,
                "payload_hash": target.payload_hash,
                "version": target.version,
            }
        return {
            "batch_id": target.batch_id,
            "station_id": target.station_id,
            "batch_code": target.batch_code,
            "status": target.status.value,
            "version": target.version,
        }

    def _validate_phase3_change_payload(
        self, action: str, target: InspectionRecord | ProductionBatchRecord, payload: dict[str, object]
    ) -> None:
        if action == "inspection.finalize":
            if not isinstance(target, InspectionRecord) or target.status is not InspectionStatus.PENDING:
                raise MetadataRepositoryError(
                    409,
                    "INSPECTION_FINALIZATION_STATE_INVALID",
                    "Only a pending inspection may be finalized.",
                )
            if (
                set(payload) != {"payload_hash", "target_status"}
                or payload.get("payload_hash") != target.payload_hash
                or payload.get("target_status") not in {"PASS", "FAIL", "INCONCLUSIVE"}
            ):
                raise MetadataRepositoryError(
                    422,
                    "INSPECTION_FINALIZATION_PAYLOAD_INVALID",
                    "The final result and exact pending payload hash are required.",
                )
        else:
            if not isinstance(target, ProductionBatchRecord) or target.status is not BatchStatus.ACTIVE:
                raise MetadataRepositoryError(
                    409,
                    "BATCH_CANCEL_ACTIVE_REQUIRED",
                    "Only an active batch requires this cancellation approval.",
                )
            if (
                set(payload) != {"target_status", "reason"}
                or payload.get("target_status") != "CANCELLED"
                or not isinstance(payload.get("reason"), str)
                or not str(payload["reason"]).strip()
            ):
                raise MetadataRepositoryError(
                    422, "BATCH_CANCEL_REASON_REQUIRED", "An active batch cancellation requires a reason."
                )

    def _assert_phase3_change_binding_locked(
        self, item: ChangeRequestRecord
    ) -> InspectionRecord | ProductionBatchRecord:
        target, station = self._phase3_change_target_locked(item.action, item.object_type, item.object_id)
        expected_scope = canonical_json_hash(
            {"organization_id": station.organization_id, "station_id": station.station_id}
        )
        if (
            target.version != item.base_version
            or canonical_json_hash(self._phase3_target_snapshot(target)) != item.object_hash
        ):
            raise MetadataRepositoryError(
                409,
                "CHANGE_REQUEST_OBJECT_CHANGED",
                "The target object changed after the request was created.",
            )
        if expected_scope != item.scope_hash or canonical_json_hash(item.payload) != item.payload_hash:
            raise MetadataRepositoryError(
                409, "CHANGE_REQUEST_BINDING_INVALID", "The frozen request binding is no longer valid."
            )
        self._validate_phase3_change_payload(item.action, target, item.payload)
        return target

    def list_alerts(self) -> list[AlertRecord]:
        with self._lock:
            return deepcopy(sorted(self._alerts.values(), key=lambda item: item.alert_id))

    def get_alert(self, alert_id: str) -> AlertRecord | None:
        with self._lock:
            return deepcopy(self._alerts.get(alert_id))

    def transition_alert(
        self,
        alert_id: str,
        *,
        expected_version: int,
        action: str,
        actor_id: str,
        at: datetime,
        conclusion: str | None,
        evidence_ref: str | None,
        command: WriteCommand,
    ) -> WriteResult:
        target = {
            "ack": AlertStatus.ACKNOWLEDGED,
            "resolve": AlertStatus.RESOLVED,
            "suppress": AlertStatus.SUPPRESSED,
        }[action]
        allowed = {
            AlertStatus.OPEN: {AlertStatus.ACKNOWLEDGED, AlertStatus.RESOLVED, AlertStatus.SUPPRESSED},
            AlertStatus.ACKNOWLEDGED: {AlertStatus.RESOLVED, AlertStatus.SUPPRESSED},
            AlertStatus.RESOLVED: set(),
            AlertStatus.SUPPRESSED: set(),
        }

        def operation() -> AlertRecord:
            item = self._alerts.get(alert_id)
            if item is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            self._version_guard(item.version, expected_version)
            if target not in allowed[item.status]:
                raise MetadataRepositoryError(
                    409, "ALERT_STATE_TRANSITION_INVALID", "The requested alert transition is not allowed."
                )
            if target in {AlertStatus.RESOLVED, AlertStatus.SUPPRESSED} and (
                not conclusion or not conclusion.strip() or not evidence_ref or not evidence_ref.strip()
            ):
                raise MetadataRepositoryError(
                    422,
                    "ALERT_DISPOSITION_EVIDENCE_REQUIRED",
                    "Resolving or suppressing an alert requires a conclusion and evidence reference.",
                )
            fields: dict[str, Any] = {"status": target, "version": item.version + 1}
            if target is AlertStatus.ACKNOWLEDGED:
                fields.update(acknowledged_by=actor_id, acknowledged_at=at)
            elif target is AlertStatus.RESOLVED:
                fields.update(
                    resolved_by=actor_id,
                    resolved_at=at,
                    disposition_conclusion=conclusion,
                    disposition_evidence_ref=evidence_ref,
                )
            else:
                fields.update(
                    suppressed_by=actor_id,
                    suppressed_at=at,
                    disposition_conclusion=conclusion,
                    disposition_evidence_ref=evidence_ref,
                )
            updated = replace(item, **fields)
            self._alerts[item.alert_id] = updated
            return updated

        return self._write(command, operation)


__all__ = ["Phase3QualityMixin"]
