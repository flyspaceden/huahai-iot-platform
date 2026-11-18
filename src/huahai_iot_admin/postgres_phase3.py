"""PostgreSQL RPC adapter mixin for the Phase 3 quality domain.

The mixin deliberately has no table-DML path and no memory fallback.  Every
operation authorizes the current hashed session and calls one allow-listed
``admin_rpc`` function in the same transaction.  Object-store upload and scan
are outside this adapter; attachment writes register quarantined metadata only.
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict, is_dataclass
from datetime import datetime
from enum import Enum

import psycopg
from psycopg.types.json import Jsonb

from .metadata_repository import MetadataRepositoryError, WriteCommand, WriteResult
from .models import (
    AlertRecord,
    AlertStatus,
    AttachmentStatus,
    BatchStatus,
    ChangeRequestRecord,
    InspectionAttachmentRecord,
    InspectionRecord,
    InspectionStatus,
    ProductionBatchRecord,
)

_PHASE3_CONTRACT_SOURCE = "006_admin_phase3_rpc:v2:2026-09-02-http-checker-alignment"
_EXPECTED_PHASE3_CHECKSUM = hashlib.sha256(_PHASE3_CONTRACT_SOURCE.encode()).hexdigest()


def _dt(value: object) -> datetime | None:
    if value is None or isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _json_value(value: object) -> object:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value):
        return _json_value(asdict(value))
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json_value(item) for item in value]
    return value


class PostgresPhase3Mixin:
    """Batch, inspection, attachment-metadata and alert PostgreSQL methods."""

    def validate_contract(self) -> dict[str, object]:
        base = super().validate_contract()
        try:
            with self._connect() as connection:
                phase3 = connection.execute("SELECT admin_rpc.phase3_contract_status()").fetchone()[0]
        except psycopg.Error as exc:
            raise RuntimeError("POSTGRES_ADMIN_PHASE3_RPC_CONTRACT_UNAVAILABLE") from exc
        if (
            not isinstance(phase3, dict)
            or phase3.get("phase3_status") != "APPLIED"
            or phase3.get("phase3_checksum") != _EXPECTED_PHASE3_CHECKSUM
            or phase3.get("phase3") is not True
            or phase3.get("force_rls_table_count") != 5
            or phase3.get("login_direct_table_access") is not False
            or phase3.get("public_phase3_execute") is not False
            or phase3.get("security_definer_search_path_fixed") is not True
        ):
            raise RuntimeError("POSTGRES_ADMIN_PHASE3_RPC_CONTRACT_INVALID")
        return {**base, **phase3}

    @staticmethod
    def _batch(value: dict[str, object]) -> ProductionBatchRecord:
        return ProductionBatchRecord(
            batch_id=str(value["batch_id"]),
            station_id=str(value["station_id"]),
            batch_code=str(value["batch_code"]),
            commodity=str(value["commodity"]),
            planned_started_at=_dt(value.get("planned_started_at")),
            status=BatchStatus(str(value["status"])),
            source_type=str(value.get("source_type") or "ADMIN_MANAGED"),
            version=int(value["version"]),
            farm_managed=value.get("farm_managed") is True,
        )

    @staticmethod
    def _inspection(value: dict[str, object]) -> InspectionRecord:
        return InspectionRecord(
            inspection_id=str(value["inspection_id"]),
            batch_id=str(value["batch_id"]),
            revision_no=int(value["revision_no"]),
            status=InspectionStatus(str(value["status"])),
            result_payload=dict(value.get("result_payload") or {}),
            payload_hash=str(value["payload_hash"]),
            created_by=str(value["created_by"]),
            source_type=str(value["source_type"]),
            created_at=_dt(value["created_at"]),
            finalized_at=_dt(value.get("finalized_at")),
            finalized_by=(str(value["finalized_by"]) if value.get("finalized_by") else None),
            version=int(value["version"]),
            original_inspection_id=(
                str(value["original_inspection_id"]) if value.get("original_inspection_id") else None
            ),
            supersedes_inspection_id=(
                str(value["supersedes_revision_id"]) if value.get("supersedes_revision_id") else None
            ),
            cancelled_at=_dt(value.get("cancelled_at")),
            cancelled_by=(str(value["cancelled_by"]) if value.get("cancelled_by") else None),
            cancellation_reason=(
                str(value["cancellation_reason"]) if value.get("cancellation_reason") is not None else None
            ),
        )

    @staticmethod
    def _attachment(value: dict[str, object]) -> InspectionAttachmentRecord:
        return InspectionAttachmentRecord(
            attachment_id=str(value["attachment_id"]),
            inspection_id=str(value["inspection_id"]),
            filename=str(value["filename"]),
            content_type=str(value["content_type"]),
            byte_size=int(value["byte_size"]),
            sha256=str(value["sha256"]),
            storage_status=AttachmentStatus(str(value["storage_status"])),
            created_by=str(value["created_by"]),
            created_at=_dt(value["created_at"]),
        )

    @staticmethod
    def _alert(value: dict[str, object]) -> AlertRecord:
        return AlertRecord(
            alert_id=str(value["alert_id"]),
            station_id=str(value["station_id"]),
            alert_code=str(value["alert_code"]),
            severity=str(value["severity"]),
            message=str(value["message"]),
            source_type=str(value["source_type"]),
            status=AlertStatus(str(value["status"])),
            acknowledged_by=(str(value["acknowledged_by"]) if value.get("acknowledged_by") else None),
            acknowledged_at=_dt(value.get("acknowledged_at")),
            resolved_by=str(value["resolved_by"]) if value.get("resolved_by") else None,
            resolved_at=_dt(value.get("resolved_at")),
            suppressed_by=(str(value["suppressed_by"]) if value.get("suppressed_by") else None),
            suppressed_at=_dt(value.get("suppressed_at")),
            disposition_conclusion=(
                str(value["disposition_conclusion"])
                if value.get("disposition_conclusion") is not None
                else None
            ),
            disposition_evidence_ref=(
                str(value["disposition_evidence_ref"])
                if value.get("disposition_evidence_ref") is not None
                else None
            ),
            version=int(value["version"]),
        )

    # Scoped reads -----------------------------------------------------

    def list_batches(self) -> list[ProductionBatchRecord]:
        values = self._protected_rpc("batch.read", "SELECT admin_rpc.list_batches()")
        return [self._batch(item) for item in values]

    def get_batch(self, identifier: str) -> ProductionBatchRecord | None:
        value = self._protected_rpc("batch.read", "SELECT admin_rpc.get_batch(%s)", (identifier,))
        return self._batch(value) if isinstance(value, dict) else None

    def get_batches(self, identifiers) -> dict[str, ProductionBatchRecord | None]:
        ids = sorted({str(identifier) for identifier in identifiers})
        if not ids:
            return {}
        values = self._protected_rpc(
            "batch.read",
            "SELECT COALESCE(jsonb_object_agg(identifier, "
            "admin_rpc.get_batch(identifier)),'{}'::jsonb) "
            "FROM unnest(%s::text[]) AS identifier",
            (ids,),
        )
        return {identifier: self._batch(value) if isinstance(value := values.get(identifier), dict) else None
                for identifier in ids}

    def list_inspections(self) -> list[InspectionRecord]:
        values = self._protected_rpc("inspection.read", "SELECT admin_rpc.list_inspections()")
        return [self._inspection(item) for item in values]

    @staticmethod
    def inspection_cursor_key(item: InspectionRecord) -> str:
        return f"{item.batch_id}\x00{item.revision_no:012d}\x00{item.inspection_id}"

    def get_inspection(self, inspection_id: str) -> InspectionRecord | None:
        value = self._protected_rpc(
            "inspection.read",
            "SELECT admin_rpc.get_inspection(%s)",
            (inspection_id,),
        )
        return self._inspection(value) if isinstance(value, dict) else None

    def list_inspection_attachments(self, inspection_id: str) -> list[InspectionAttachmentRecord]:
        values = self._protected_rpc(
            "inspection.read",
            "SELECT admin_rpc.list_inspection_attachments(%s)",
            (inspection_id,),
        )
        return [self._attachment(item) for item in values]

    def list_alerts(self) -> list[AlertRecord]:
        values = self._protected_rpc("alert.read", "SELECT admin_rpc.list_alerts()")
        return [self._alert(item) for item in values]

    def get_alert(self, alert_id: str) -> AlertRecord | None:
        value = self._protected_rpc("alert.read", "SELECT admin_rpc.get_alert(%s)", (alert_id,))
        return self._alert(value) if isinstance(value, dict) else None

    def get_change_request(self, request_id: str) -> ChangeRequestRecord | None:
        value = self._protected_rpc(
            "inspection.read",
            "SELECT admin_rpc.get_phase3_change_request(%s)",
            (request_id,),
        )
        if isinstance(value, dict):
            return self._change_request(value)
        return super().get_change_request(request_id)

    # Scoped writes ----------------------------------------------------

    def create_batch(
        self,
        *,
        station_id: str,
        batch_code: str,
        commodity: str,
        planned_started_at: datetime | None,
        command: WriteCommand,
    ) -> WriteResult:
        value = self._protected_rpc(
            "batch.create",
            "SELECT admin_rpc.create_batch(%s,%s,%s,%s,%s)",
            (station_id, batch_code, commodity, planned_started_at, self._command(command)),
            organization_id=command.audit_event.organization_id,
            station_id=station_id,
            write=True,
        )
        return self._write_result(value, self._batch)

    def update_batch(
        self,
        identifier: str,
        *,
        expected_version: int,
        changes: dict[str, object],
        command: WriteCommand,
    ) -> WriteResult:
        value = self._protected_rpc(
            "batch.update",
            "SELECT admin_rpc.update_batch(%s,%s,%s,%s)",
            (
                identifier,
                expected_version,
                Jsonb(_json_value(changes)),
                self._command(command),
            ),
            organization_id=command.audit_event.organization_id,
            station_id=command.audit_event.station_id,
            write=True,
        )
        return self._write_result(value, self._batch)

    def transition_batch(
        self,
        identifier: str,
        *,
        expected_version: int,
        target_status: BatchStatus,
        command: WriteCommand,
    ) -> WriteResult:
        value = self._protected_rpc(
            "batch.transition",
            "SELECT admin_rpc.transition_batch(%s,%s,%s,%s)",
            (identifier, expected_version, target_status.value, self._command(command)),
            organization_id=command.audit_event.organization_id,
            station_id=command.audit_event.station_id,
            write=True,
        )
        return self._write_result(value, self._batch)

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
        value = self._protected_rpc(
            "inspection.create",
            "SELECT admin_rpc.create_inspection(%s,%s,%s,%s,%s,%s)",
            (
                batch_id,
                Jsonb(result_payload),
                source_type,
                actor_id,
                at,
                self._command(command),
            ),
            organization_id=command.audit_event.organization_id,
            station_id=command.audit_event.station_id,
            write=True,
        )
        return self._write_result(value, self._inspection)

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
        value = self._protected_rpc(
            "inspection.revise",
            "SELECT admin_rpc.append_inspection_revision(%s,%s,%s,%s,%s,%s,%s)",
            (
                inspection_id,
                Jsonb(result_payload),
                source_type,
                expected_version,
                actor_id,
                at,
                self._command(command),
            ),
            organization_id=command.audit_event.organization_id,
            station_id=command.audit_event.station_id,
            write=True,
        )
        return self._write_result(value, self._inspection)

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
        value = self._protected_rpc(
            "inspection.cancel",
            "SELECT admin_rpc.cancel_pending_inspection(%s,%s,%s,%s,%s,%s)",
            (inspection_id, expected_version, reason, actor_id, at, self._command(command)),
            organization_id=command.audit_event.organization_id,
            station_id=command.audit_event.station_id,
            write=True,
        )
        return self._write_result(value, self._inspection)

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
        value = self._protected_rpc(
            "inspection.attachment.register",
            "SELECT admin_rpc.register_inspection_attachment(%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                inspection_id,
                filename,
                content_type,
                byte_size,
                sha256,
                actor_id,
                at,
                self._command(command),
            ),
            organization_id=command.audit_event.organization_id,
            station_id=command.audit_event.station_id,
            write=True,
        )
        return self._write_result(value, self._attachment)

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
        value = self._protected_rpc(
            action,
            "SELECT admin_rpc.create_phase3_change_request(%s,%s,%s,%s,%s,%s)",
            (
                action,
                object_id,
                base_version,
                Jsonb(payload),
                expires_at,
                self._command(command),
            ),
            organization_id=command.audit_event.organization_id,
            station_id=command.audit_event.station_id,
            write=True,
        )
        return self._write_result(value, self._change_request)

    def submit_change_request(
        self,
        request_id: str,
        *,
        actor_id: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        request_value = self.get_change_request(request_id)
        if request_value is None or request_value.action not in {
            "inspection.finalize",
            "batch.cancel",
        }:
            return super().submit_change_request(request_id, actor_id=actor_id, at=at, command=command)
        value = self._protected_rpc(
            request_value.action,
            "SELECT admin_rpc.submit_phase3_change_request(%s,%s,%s,%s)",
            (request_id, actor_id, at, self._command(command)),
            organization_id=request_value.organization_id,
            station_id=request_value.station_id,
            write=True,
        )
        return self._write_result(value, self._change_request)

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
        request_value = self.get_change_request(request_id)
        if request_value is None or request_value.action not in {
            "inspection.finalize",
            "batch.cancel",
        }:
            return super().review_change_request(
                request_id,
                reviewer_id=reviewer_id,
                decision=decision,
                supplied_payload_hash=supplied_payload_hash,
                at=at,
                command=command,
            )
        value = self._protected_rpc(
            request_value.action,
            "SELECT admin_rpc.review_phase3_change_request(%s,%s,%s,%s,%s,%s)",
            (
                request_id,
                reviewer_id,
                decision,
                supplied_payload_hash,
                at,
                self._command(command),
            ),
            organization_id=request_value.organization_id,
            station_id=request_value.station_id,
            write=True,
        )
        return self._write_result(value, self._change_request)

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
        value = self._protected_rpc(
            expected_action,
            "SELECT admin_rpc.apply_phase3_change_request(%s,%s,%s,%s,%s,%s,%s)",
            (
                request_id,
                actor_id,
                supplied_payload_hash,
                expected_action,
                expected_object_id,
                at,
                self._command(command),
            ),
            organization_id=command.audit_event.organization_id,
            station_id=command.audit_event.station_id,
            write=True,
        )
        if not isinstance(value, dict) or not isinstance(value.get("value"), dict):
            raise RuntimeError("POSTGRES_ADMIN_RPC_RESPONSE_INVALID")
        result = value["value"]
        target = (
            self._inspection(result["inspection"])
            if expected_action == "inspection.finalize"
            else self._batch(result["batch"])
        )
        return WriteResult(
            (self._change_request(result["change_request"]), target),
            replayed=bool(value.get("replayed")),
        )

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
        value = self._protected_rpc(
            f"alert.{action}",
            "SELECT admin_rpc.transition_alert(%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                alert_id,
                expected_version,
                action,
                actor_id,
                at,
                conclusion,
                evidence_ref,
                self._command(command),
            ),
            organization_id=command.audit_event.organization_id,
            station_id=command.audit_event.station_id,
            write=True,
        )
        return self._write_result(value, self._alert)

    def create_inspection_upload(self, *_args: object, **_kwargs: object) -> None:
        raise MetadataRepositoryError(
            503,
            "ADMIN_CAPABILITY_DISABLED",
            "Production object upload and malware scanning are not configured.",
        )


__all__ = ["PostgresPhase3Mixin"]
