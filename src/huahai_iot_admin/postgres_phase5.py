"""PostgreSQL RPC adapter mixin for Phase 5 governance.

Only PostgreSQL-local governance is enabled here: append-only observation
corrections, versioned metric-registry requests and deterministic export
candidates. TDengine reads/cleanup, OSS, external attestation and feeder
execution have no method or fallback in this adapter.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from huahai_iot.advice import DataQuality

from .metadata_repository import WriteCommand, WriteResult
from .models import (
    AdminJobRecord,
    AdminJobStatus,
    AdminJobType,
    ChangeRequestStatus,
    ExportArtifactRecord,
    MetricChangeAction,
    MetricChangeRequestRecord,
    MetricChangeReviewRecord,
    MetricDirectionDomain,
    MetricVersionRecord,
    ObservationFactRecord,
    TelemetryCorrectionOperation,
    TelemetryCorrectionRecord,
    TelemetryCorrectionStatus,
    TelemetryCorrectionType,
)

_PHASE5_CONTRACT_SOURCE = "008_admin_phase5_rpc:v1:2026-09-02-corrections-registry-local-export"
_EXPECTED_PHASE5_CHECKSUM = hashlib.sha256(_PHASE5_CONTRACT_SOURCE.encode()).hexdigest()


def _dt(value: object) -> datetime | None:
    if value is None or isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


@dataclass(frozen=True, slots=True)
class PostgresPhase5Page:
    """One database-bounded keyset page."""

    items: tuple[Any, ...]
    next_key: str | None


class PostgresPhase5Mixin:
    """Phase 5 PostgreSQL methods; all operations call allow-listed RPCs."""

    supports_phase5_keyset_pagination = True

    def validate_contract(self) -> dict[str, object]:
        base = super().validate_contract()
        try:
            with self._connect() as connection:
                phase5 = connection.execute("SELECT admin_rpc.phase5_contract_status()").fetchone()[0]
        except psycopg.Error as exc:
            raise RuntimeError("POSTGRES_ADMIN_PHASE5_RPC_CONTRACT_UNAVAILABLE") from exc
        if (
            not isinstance(phase5, dict)
            or phase5.get("phase5_status") != "APPLIED"
            or phase5.get("phase5_checksum") != _EXPECTED_PHASE5_CHECKSUM
            or phase5.get("phase5") is not True
            or phase5.get("force_rls_table_count") != 6
            or phase5.get("login_direct_table_access") is not False
            or phase5.get("public_phase5_execute") is not False
            or phase5.get("capability_helper_public_execute") is not False
            or phase5.get("capability_helper_login_execute") is not False
            or phase5.get("phase5_action_mapping_complete") is not True
            or phase5.get("security_definer_search_path_fixed") is not True
            or phase5.get("keyset_pagination") is not True
            or phase5.get("maximum_page_size") != 200
            or phase5.get("unbounded_phase5_list_rpc_present") is not False
            or phase5.get("tdengine_rpc_present") is not False
            or phase5.get("oss_or_attestation_rpc_present") is not False
            or phase5.get("ddl_rpc_present") is not False
            or phase5.get("dispatch_rpc_present") is not False
            or phase5.get("receipt_rpc_present") is not False
            or phase5.get("emergency_rpc_present") is not False
            or phase5.get("external_writes_enabled") is not False
            or phase5.get("tdengine_delete_enabled") is not False
            or phase5.get("export_candidate_only") is not True
            or phase5.get("eligible_credit_candidate_supported") is not True
            or phase5.get("external_attestation_completed") is not False
        ):
            raise RuntimeError("POSTGRES_ADMIN_PHASE5_RPC_CONTRACT_INVALID")
        return {**base, **phase5}

    @staticmethod
    def _observation(value: dict[str, object]) -> ObservationFactRecord:
        return ObservationFactRecord(
            event_id=str(value["event_id"]),
            ingest_message_id=str(value["ingest_message_id"]),
            station_id=str(value["station_id"]),
            gateway_id=str(value["gateway_id"]) if value.get("gateway_id") else None,
            sensor_id=str(value["sensor_id"]) if value.get("sensor_id") else None,
            metric_code=int(value["metric_code"]),
            observed_at=_dt(value["observed_at"]),
            value_text=str(value["value_text"]),
            source_type=str(value["source_type"]),
            quality=DataQuality(str(value["quality"])),
            time_source=str(value["time_source"]),
            trace_id=str(value["trace_id"]),
            import_batch=(str(value["import_batch"]) if value.get("import_batch") else None),
            metadata=dict(value.get("metadata") or {}),
            version=int(value.get("version") or 1),
            field_verified=bool(value.get("field_verified", False)),
        )

    @staticmethod
    def _correction(value: dict[str, object]) -> TelemetryCorrectionRecord:
        return TelemetryCorrectionRecord(
            correction_id=str(value["correction_id"]),
            observation_event_id=str(value["observation_event_id"]),
            ingest_message_id=str(value["ingest_message_id"]),
            station_id=str(value["station_id"]),
            sensor_id=str(value["sensor_id"]) if value.get("sensor_id") else None,
            metric_code=int(value["metric_code"]),
            observed_at=_dt(value["observed_at"]),
            original_value=str(value["original_value"]),
            original_source_type=str(value["original_source_type"]),
            original_quality=DataQuality(str(value["original_quality"])),
            original_trace_id=str(value["original_trace_id"]),
            correction_type=TelemetryCorrectionType(str(value["correction_type"])),
            operation=TelemetryCorrectionOperation(str(value["operation"])),
            replacement_quality=(
                DataQuality(str(value["replacement_quality"]))
                if value.get("replacement_quality") is not None
                else None
            ),
            corrected_value=(
                str(value["corrected_value"]) if value.get("corrected_value") is not None else None
            ),
            reason=str(value["reason"]),
            evidence_hash=str(value["evidence_hash"]),
            supersedes_correction_id=(
                str(value["supersedes_correction_id"]) if value.get("supersedes_correction_id") else None
            ),
            revokes_correction_id=(
                str(value["revokes_correction_id"]) if value.get("revokes_correction_id") else None
            ),
            target_object_hash=str(value["target_object_hash"]),
            payload_hash=str(value["payload_hash"]),
            scope_hash=str(value["scope_hash"]),
            base_version=int(value["base_version"]),
            submitted_leaf_hash=str(value["submitted_leaf_hash"]),
            status=TelemetryCorrectionStatus(str(value["status"])),
            submitted_by=str(value["submitted_by"]),
            created_at=_dt(value["created_at"]),
            approved_by=str(value["approved_by"]) if value.get("approved_by") else None,
            reviewed_at=_dt(value.get("reviewed_at")),
            review_request_consumed_at=_dt(value.get("review_request_consumed_at")),
            version=int(value["version"]),
        )

    @staticmethod
    def _metric_version(value: dict[str, object]) -> MetricVersionRecord:
        return MetricVersionRecord(
            code=int(value["code"]),
            version_no=int(value["version_no"]),
            direction_domain=MetricDirectionDomain(str(value["direction_domain"])),
            name=str(value["name"]),
            unit=str(value["unit"]) if value.get("unit") is not None else None,
            value_type=str(value["value_type"]),
            recommended_interval_seconds=(
                int(value["recommended_interval_seconds"])
                if value.get("recommended_interval_seconds") is not None
                else None
            ),
            display_interval_seconds=(
                int(value["display_interval_seconds"])
                if value.get("display_interval_seconds") is not None
                else None
            ),
            valid_min=float(value["valid_min"]) if value.get("valid_min") is not None else None,
            valid_max=float(value["valid_max"]) if value.get("valid_max") is not None else None,
            allowed_station_types=tuple(str(item) for item in value.get("allowed_station_types", [])),
            registry_status=str(value["registry_status"]),
            protocol_version=str(value["protocol_version"]),
            metadata=dict(value.get("metadata") or {}),
            source_document_ref=str(value["source_document_ref"]),
            compatibility_plan=(
                str(value["compatibility_plan"]) if value.get("compatibility_plan") is not None else None
            ),
            snapshot_hash=str(value["snapshot_hash"]),
            production_eligible=bool(value["production_eligible"]),
            effective=bool(value["effective"]),
            created_by=str(value["created_by"]) if value.get("created_by") else None,
            created_at=_dt(value["created_at"]),
            status=str(value["status"]),
        )

    @classmethod
    def _metric_request(cls, value: dict[str, object]) -> MetricChangeRequestRecord:
        review_value = value.get("review")
        review = None
        if isinstance(review_value, dict):
            review = MetricChangeReviewRecord(
                reviewer_id=str(review_value["reviewer_id"]),
                decision=str(review_value["decision"]),
                payload_hash=str(review_value["payload_hash"]),
                object_hash=str(review_value["object_hash"]),
                scope_hash=str(review_value["scope_hash"]),
                base_version=int(review_value["base_version"]),
                reviewed_at=_dt(review_value["reviewed_at"]),
            )
        return MetricChangeRequestRecord(
            request_id=str(value["request_id"]),
            action=MetricChangeAction(str(value["action"])),
            code=int(value["code"]),
            direction_domain=MetricDirectionDomain(str(value["direction_domain"])),
            proposed_version=cls._metric_version(dict(value["proposed_version"])),
            base_version=int(value["base_version"]),
            payload_hash=str(value["payload_hash"]),
            object_hash=str(value["object_hash"]),
            scope_hash=str(value["scope_hash"]),
            status=ChangeRequestStatus(str(value["status"])),
            submitted_by=str(value["submitted_by"]),
            submitted_at=_dt(value["submitted_at"]),
            review=review,
            applied_by=str(value["applied_by"]) if value.get("applied_by") else None,
            applied_at=_dt(value.get("applied_at")),
            application_result_hash=(
                str(value["application_result_hash"]) if value.get("application_result_hash") else None
            ),
            application_consumed_at=_dt(value.get("application_consumed_at")),
            version=int(value["version"]),
        )

    @staticmethod
    def _job(value: dict[str, object]) -> AdminJobRecord:
        artifact_value = value.get("artifact")
        artifact = None
        if isinstance(artifact_value, dict):
            artifact = ExportArtifactRecord(
                manifest=dict(artifact_value.get("manifest") or {}),
                manifest_sha256=str(artifact_value["manifest_sha256"]),
                classification=str(artifact_value["classification"]),
                production_attestation_eligible=bool(artifact_value["production_attestation_eligible"]),
                oss_upload_status=str(artifact_value["oss_upload_status"]),
                signature_status=str(artifact_value["signature_status"]),
                oss_object_ref=None,
                signature=None,
            )
        return AdminJobRecord(
            job_id=str(value["job_id"]),
            job_type=AdminJobType(str(value["job_type"])),
            organization_id=(str(value["organization_id"]) if value.get("organization_id") else None),
            station_id=str(value["station_id"]) if value.get("station_id") else None,
            input_hash=str(value["input_hash"]),
            plan_hash=str(value["plan_hash"]) if value.get("plan_hash") else None,
            status=AdminJobStatus(str(value["status"])),
            created_by=str(value["created_by"]),
            created_at=_dt(value["created_at"]),
            artifact=artifact,
            cleanup_plan=None,
            started_at=_dt(value.get("started_at")),
            finished_at=_dt(value.get("finished_at")),
            error_code=str(value["error_code"]) if value.get("error_code") else None,
            attempts=int(value["attempts"]),
            version=int(value["version"]),
        )

    @staticmethod
    def _bounded_page(
        values: object,
        *,
        limit: int,
        mapper: Callable[[dict[str, object]], Any],
        key: Callable[[Any], str],
    ) -> PostgresPhase5Page:
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 200:
            raise ValueError("Phase 5 page limit must be between 1 and 200")
        if not isinstance(values, list) or len(values) > limit + 1:
            raise RuntimeError("POSTGRES_ADMIN_PHASE5_PAGE_RESPONSE_INVALID")
        mapped = [mapper(item) for item in values]
        has_more = len(mapped) > limit
        selected = mapped[:limit]
        return PostgresPhase5Page(tuple(selected), key(selected[-1]) if has_more and selected else None)

    # Scoped reads ---------------------------------------------------------

    def get_observation(self, event_id: str) -> ObservationFactRecord | None:
        value = self._protected_rpc(
            "telemetry.read", "SELECT admin_rpc.get_phase5_observation(%s)", (event_id,)
        )
        return self._observation(value) if isinstance(value, dict) else None

    def page_telemetry_corrections(
        self,
        *,
        after: str,
        limit: int,
        station_id: str | None,
        observation_event_id: str | None,
    ) -> PostgresPhase5Page:
        values = self._protected_rpc(
            "telemetry.read",
            "SELECT admin_rpc.page_phase5_corrections(%s,%s,%s,%s)",
            (after, limit, station_id, observation_event_id),
        )
        return self._bounded_page(
            values, limit=limit, mapper=self._correction, key=lambda item: item.correction_id
        )

    def list_telemetry_corrections(self) -> list[TelemetryCorrectionRecord]:
        return list(
            self.page_telemetry_corrections(
                after="", limit=200, station_id=None, observation_event_id=None
            ).items
        )

    def get_telemetry_correction(self, correction_id: str) -> TelemetryCorrectionRecord | None:
        value = self._protected_rpc(
            "telemetry.read",
            "SELECT admin_rpc.get_phase5_correction(%s)",
            (correction_id,),
        )
        return self._correction(value) if isinstance(value, dict) else None

    def page_metric_versions(self, *, code: int, after: str, limit: int) -> PostgresPhase5Page:
        values = self._protected_rpc(
            "metric.read",
            "SELECT admin_rpc.page_phase5_metric_versions(%s,%s,%s)",
            (code, after, limit),
        )
        return self._bounded_page(
            values,
            limit=limit,
            mapper=self._metric_version,
            key=lambda item: f"{item.version_no:020d}",
        )

    def list_metric_versions(self, code: int | None = None) -> list[MetricVersionRecord]:
        if code is None:
            raise ValueError("PostgreSQL Phase 5 metric versions require an exact code")
        return list(self.page_metric_versions(code=code, after="", limit=200).items)

    def page_metric_change_requests(
        self, *, after: str, limit: int, status: ChangeRequestStatus | None
    ) -> PostgresPhase5Page:
        values = self._protected_rpc(
            "metric.read",
            "SELECT admin_rpc.page_phase5_metric_requests(%s,%s,%s)",
            (after, limit, status.value if status else None),
        )
        return self._bounded_page(
            values,
            limit=limit,
            mapper=self._metric_request,
            key=lambda item: item.request_id,
        )

    def list_metric_change_requests(self) -> list[MetricChangeRequestRecord]:
        return list(self.page_metric_change_requests(after="", limit=200, status=None).items)

    def get_metric_change_request(self, request_id: str) -> MetricChangeRequestRecord | None:
        value = self._protected_rpc(
            "metric.read",
            "SELECT admin_rpc.get_phase5_metric_request(%s)",
            (request_id,),
        )
        return self._metric_request(value) if isinstance(value, dict) else None

    def page_admin_jobs(self, *, after: str, limit: int, status: AdminJobStatus | None) -> PostgresPhase5Page:
        values = self._protected_rpc(
            "admin_job.read",
            "SELECT admin_rpc.page_phase5_jobs(%s,%s,%s)",
            (after, limit, status.value if status else None),
        )
        return self._bounded_page(values, limit=limit, mapper=self._job, key=lambda item: item.job_id)

    def list_admin_jobs(self) -> list[AdminJobRecord]:
        return list(self.page_admin_jobs(after="", limit=200, status=None).items)

    def get_admin_job(self, job_id: str) -> AdminJobRecord | None:
        value = self._protected_rpc("admin_job.read", "SELECT admin_rpc.get_phase5_job(%s)", (job_id,))
        return self._job(value) if isinstance(value, dict) else None

    # Scoped writes --------------------------------------------------------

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
        value = self._protected_rpc(
            "telemetry.correct",
            "SELECT admin_rpc.create_phase5_correction(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                observation_event_id,
                correction_type.value,
                operation.value,
                replacement_quality.value if replacement_quality else None,
                corrected_value,
                reason,
                evidence_hash,
                supersedes_correction_id,
                revokes_correction_id,
                base_version,
                actor_id,
                at,
                self._command(command),
            ),
            organization_id=command.audit_event.organization_id,
            station_id=command.audit_event.station_id,
            write=True,
        )
        return self._write_result(value, self._correction)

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
        value = self._protected_rpc(
            "telemetry.correct",
            "SELECT admin_rpc.review_phase5_correction(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                correction_id,
                expected_version,
                decision,
                reviewer_id,
                supplied_payload_hash,
                supplied_object_hash,
                supplied_scope_hash,
                supplied_leaf_hash,
                at,
                self._command(command),
            ),
            organization_id=command.audit_event.organization_id,
            station_id=command.audit_event.station_id,
            write=True,
        )
        return self._write_result(value, self._correction)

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
        value = self._protected_rpc(
            "metric.change",
            "SELECT admin_rpc.create_phase5_metric_request("
            "%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                action.value,
                code,
                direction_domain.value,
                name,
                unit,
                value_type,
                recommended_interval_seconds,
                display_interval_seconds,
                valid_min,
                valid_max,
                list(allowed_station_types),
                registry_status,
                protocol_version,
                Jsonb(metadata),
                source_document_ref,
                compatibility_plan,
                schema_change_required,
                base_version,
                actor_id,
                at,
                self._command(command),
            ),
            write=True,
        )
        return self._write_result(value, self._metric_request)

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
        value = self._protected_rpc(
            "metric.change",
            "SELECT admin_rpc.review_phase5_metric_request(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                request_id,
                expected_version,
                decision,
                reviewer_id,
                supplied_payload_hash,
                supplied_object_hash,
                supplied_scope_hash,
                base_version,
                at,
                self._command(command),
            ),
            write=True,
        )
        return self._write_result(value, self._metric_request)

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
        value = self._protected_rpc(
            "metric.change",
            "SELECT admin_rpc.apply_phase5_metric_request(%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                request_id,
                expected_version,
                actor_id,
                supplied_payload_hash,
                supplied_object_hash,
                supplied_scope_hash,
                at,
                self._command(command),
            ),
            write=True,
        )
        if not isinstance(value, dict) or not isinstance(value.get("value"), dict):
            raise RuntimeError("POSTGRES_ADMIN_RPC_RESPONSE_INVALID")
        result = value["value"]
        return WriteResult(
            (
                self._metric_request(dict(result["request"])),
                self._metric_version(dict(result["metric_version"])),
            ),
            replayed=bool(value.get("replayed")),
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
        value = self._protected_rpc(
            "audit.export",
            "SELECT admin_rpc.create_phase5_export_job(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                export_kind,
                organization_id,
                station_id,
                time_from,
                time_to,
                production_claim,
                actor_id,
                at,
                self._command(command),
            ),
            organization_id=organization_id,
            station_id=station_id,
            write=True,
        )
        return self._write_result(value, self._job)


__all__ = ["PostgresPhase5Mixin", "PostgresPhase5Page"]
