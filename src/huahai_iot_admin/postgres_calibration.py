"""Reviewed PostgreSQL sensor-calibration write adapter."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

import psycopg
from psycopg.types.json import Jsonb

from .metadata_repository import MetadataRepositoryError, WriteCommand, WriteResult
from .models import SensorCalibrationRecord
from .sensor_documents import ValidatedUpload

_CONTRACT_SOURCE = "012_admin_calibration_write:v1:2026-09-03"
_EXPECTED_CHECKSUM = hashlib.sha256(_CONTRACT_SOURCE.encode()).hexdigest()


def _json_value(value: object) -> object:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    return value


@dataclass(frozen=True, slots=True)
class PostgresCalibrationPage:
    items: tuple[SensorCalibrationRecord, ...]
    next_key: str | None


class PostgresCalibrationMixin:
    """Calibration requests and immutable calibration versions."""

    supports_calibration_keyset_pagination = True

    def validate_contract(self) -> dict[str, object]:
        base = super().validate_contract()
        try:
            with self._connect() as connection:
                contract = connection.execute(
                    "SELECT admin_rpc.calibration_write_contract_status()"
                ).fetchone()[0]
        except psycopg.Error as exc:
            raise RuntimeError("POSTGRES_ADMIN_CALIBRATION_CONTRACT_UNAVAILABLE") from exc
        if (
            not isinstance(contract, dict)
            or contract.get("calibration_status") != "APPLIED"
            or contract.get("calibration_checksum") != _EXPECTED_CHECKSUM
            or contract.get("calibration_write") is not True
            or contract.get("maker_checker") is not True
            or contract.get("append_only") is not True
            or contract.get("maximum_page_size") != 200
            or contract.get("keyset_pagination") is not True
            or contract.get("force_rls_candidate") is not True
            or contract.get("login_direct_table_access") is not False
            or contract.get("public_calibration_execute") is not False
            or contract.get("action_mapping") is not True
            or contract.get("reviewer_permission") is not True
            or contract.get("candidate_immutable") is not True
            or contract.get("direct_single_step_rpc_present") is not False
        ):
            raise RuntimeError("POSTGRES_ADMIN_CALIBRATION_CONTRACT_INVALID")
        return {**base, **contract}

    def page_sensor_calibrations(self, *, sensor_id: str, after: str, limit: int) -> PostgresCalibrationPage:
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 200:
            raise ValueError("calibration page limit must be between 1 and 200")
        value = self._protected_rpc(
            "sensor.read",
            "SELECT admin_rpc.page_sensor_calibrations_keyset(%s,%s,%s)",
            (sensor_id, after, limit),
        )
        if not isinstance(value, list) or len(value) > limit + 1:
            raise RuntimeError("POSTGRES_ADMIN_CALIBRATION_PAGE_INVALID")
        mapped = tuple(self._calibration(item) for item in value)
        selected = mapped[:limit]
        next_key = None
        if len(mapped) > limit and selected:
            last = selected[-1]
            next_key = f"{last.version_no:010d}:{last.calibration_id}"
        return PostgresCalibrationPage(selected, next_key)

    def list_sensor_calibrations(self, sensor_id: str) -> list[SensorCalibrationRecord]:
        return list(self.page_sensor_calibrations(sensor_id=sensor_id, after="", limit=200).items)

    def create_sensor_calibration(self, identifier: str, **_values: object) -> WriteResult:
        del identifier
        raise MetadataRepositoryError(
            409,
            "CALIBRATION_CHANGE_REQUEST_REQUIRED",
            "Create and apply a reviewed calibration change request.",
        )

    def calibration_targets(self, sensor_id: str, unit_id: str, organization_id: str, station_id: str):
        return self._protected_rpc(
            "sensor.calibrate", "SELECT admin_rpc.sensor_calibration_targets(%s,%s)", (sensor_id, unit_id),
            organization_id=organization_id, station_id=station_id,
        )

    def create_bound_calibration_request(
        self, sensor_id, unit_id, channel_instance, base_version, payload, expires_at,
        command: WriteCommand, evidence: ValidatedUpload,
    ) -> WriteResult:
        value = self._protected_rpc(
            "sensor.calibrate",
            "SELECT admin_rpc.create_bound_calibration_request(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (sensor_id, unit_id, channel_instance, base_version, Jsonb(payload), expires_at,
             self._command(command), evidence.request.filename, evidence.media_type, evidence.content),
            organization_id=command.audit_event.organization_id,
            station_id=command.audit_event.station_id,
            write=True,
        )
        return self._write_result(value, self._change_request)

    def calibration_evidence(self, request_id, *, include_content=True):
        return self._protected_rpc(
            "change_request.read", "SELECT admin_rpc.calibration_evidence_get(%s,%s)", (request_id, include_content),
        )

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
        if action != "sensor.calibrate":
            return super().create_change_request(
                action=action,
                object_type=object_type,
                object_id=object_id,
                base_version=base_version,
                payload=payload,
                expires_at=expires_at,
                command=command,
            )
        if object_type != "sensor":
            raise MetadataRepositoryError(
                422, "CHANGE_REQUEST_OBJECT_MISMATCH", "Calibration requests target sensors."
            )
        value = self._protected_rpc(
            "sensor.calibrate",
            "SELECT admin_rpc.create_calibration_change_request(%s,%s,%s,%s,%s)",
            (
                object_id,
                base_version,
                Jsonb(_json_value(payload)),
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
        if request_value is None or request_value.action != "sensor.calibrate":
            return super().submit_change_request(request_id, actor_id=actor_id, at=at, command=command)
        value = self._protected_rpc(
            "sensor.calibrate",
            "SELECT admin_rpc.submit_calibration_change_request(%s,%s,%s,%s)",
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
        if request_value is None or request_value.action != "sensor.calibrate":
            return super().review_change_request(
                request_id,
                reviewer_id=reviewer_id,
                decision=decision,
                supplied_payload_hash=supplied_payload_hash,
                at=at,
                command=command,
            )
        value = self._protected_rpc(
            "sensor.calibrate",
            "SELECT admin_rpc.review_calibration_change_request(%s,%s,%s,%s,%s,%s)",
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

    def apply_change_request(
        self,
        request_id: str,
        *,
        actor_id: str,
        supplied_payload_hash: str,
        at: datetime,
        expected_action: str | None,
        expected_object_id: str | None,
        command: WriteCommand,
    ) -> WriteResult:
        request_value = self.get_change_request(request_id)
        if request_value is None or request_value.action != "sensor.calibrate":
            return super().apply_change_request(
                request_id,
                actor_id=actor_id,
                supplied_payload_hash=supplied_payload_hash,
                at=at,
                expected_action=expected_action,
                expected_object_id=expected_object_id,
                command=command,
            )
        if expected_action is not None and expected_action != request_value.action:
            raise MetadataRepositoryError(
                409, "CHANGE_REQUEST_ACTION_MISMATCH", "The request action does not match."
            )
        if expected_object_id is not None and expected_object_id != request_value.object_id:
            raise MetadataRepositoryError(
                409, "CHANGE_REQUEST_OBJECT_MISMATCH", "The request object does not match."
            )
        value = self._protected_rpc(
            "sensor.calibrate",
            "SELECT admin_rpc.apply_calibration_change_request(%s,%s,%s,%s,%s)",
            (request_id, actor_id, supplied_payload_hash, at, self._command(command)),
            organization_id=request_value.organization_id,
            station_id=request_value.station_id,
            write=True,
        )
        if not isinstance(value, dict) or not isinstance(value.get("value"), dict):
            raise RuntimeError("POSTGRES_ADMIN_RPC_RESPONSE_INVALID")
        result = value["value"]
        return WriteResult(
            (
                self._change_request(result["change_request"]),
                self._calibration(result["calibration"]),
            ),
            replayed=bool(value.get("replayed")),
        )


__all__ = ["PostgresCalibrationMixin", "PostgresCalibrationPage"]
