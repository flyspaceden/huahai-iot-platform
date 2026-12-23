"""PostgreSQL RPC adapter for the Phase 1–3 production admin slices.

The adapter never issues table DML.  Every scoped operation calls
``iam.authorize_request`` and one allow-listed ``admin_rpc`` function in the
same transaction.  The database capability is bound to backend pid + txid;
Python context is used only to carry the already-hashed session token to the
next repository call, never as the authorization decision.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import asdict
from datetime import datetime
from enum import Enum
from typing import Any, Protocol
from uuid import UUID

import psycopg
from psycopg import Connection
from psycopg.conninfo import conninfo_to_dict
from psycopg.errors import SerializationFailure
from psycopg.types.json import Jsonb

from .aquaculture import PostgresAquacultureMixin
from .aquaculture_real import PostgresAquacultureRealMixin
from .disease_demo_api import PostgresDiseaseDemoMixin
from .metadata_repository import MetadataRepositoryError, WriteCommand, WriteResult
from .models import (
    AdminSession,
    AdminUser,
    AuditEventFilter,
    ChangeRequestRecord,
    ChangeRequestReview,
    ChangeRequestStatus,
    DataTruth,
    GatewayCredentialRecord,
    GatewayRecord,
    GatewayStatus,
    MetricDefinitionRecord,
    MfaChallenge,
    OrganizationRecord,
    OrganizationStatus,
    SecurityAuditEvent,
    SensorCalibrationRecord,
    SensorRecord,
    SensorStatus,
    SessionResolution,
    SessionState,
    StationRecord,
    StationStatus,
    SystemRole,
    UserStatus,
)
from .postgres_calibration import PostgresCalibrationMixin
from .postgres_iam import PostgresIamManagementMixin
from .postgres_operations import PostgresOperationsMixin
from .postgres_phase3 import PostgresPhase3Mixin
from .postgres_phase4 import PostgresPhase4Mixin
from .postgres_phase5 import PostgresPhase5Mixin

_REASON = re.compile(r"HUAI_REASON:([A-Z0-9_]+)")
_EXPECTED_FOUNDATION_CHECKSUM = "ee0d04954d054f49978e2dc80f5f5a0fce33a08200002a77b0dc88087f33987c"
_EXPECTED_CHECKSUM = "9fc102a6c5932442735d02496d29806222617be5d1edd1228dcef3f520203d5f"


class TotpSecretDecryptor(Protocol):
    """Application/KMS boundary for an encrypted TOTP secret.

    The repository receives ciphertext and its key version only.  Plaintext is
    never stored in PostgreSQL and a production integration can inject KMS or
    an envelope-decryption implementation without changing database access.
    """

    def __call__(self, ciphertext: bytes, key_version: str) -> str: ...

    def encrypt(self, plaintext: str) -> tuple[bytes, str]: ...


class PostgresPgpTotpDecryptor:
    """Decrypt a pgcrypto PGP envelope using versioned file-loaded keys.

    The LOGIN still has no table access: this calls only pgcrypto on the
    ciphertext already returned by the narrow user RPC.  Key values are query
    parameters and must originate from a protected file, never the DSN.
    """

    def __init__(
        self,
        connect_factory: Callable[[], Connection[Any]],
        keys: dict[str, str],
    ) -> None:
        if not keys or any(not key or not value for key, value in keys.items()):
            raise ValueError("at least one non-empty TOTP envelope key is required")
        self._connect = connect_factory
        self._keys = dict(keys)

    def __call__(self, ciphertext: bytes, key_version: str) -> str:
        key = self._keys.get(key_version)
        if key is None:
            raise RuntimeError("TOTP_KEY_VERSION_UNAVAILABLE")
        try:
            with self._connect() as connection:
                row = connection.execute(
                    "SELECT admin_rpc.decrypt_totp_envelope(%s::bytea, %s)",
                    (ciphertext, key),
                ).fetchone()
        except psycopg.Error as exc:
            raise RuntimeError("TOTP_CIPHERTEXT_DECRYPTION_FAILED") from exc
        if row is None or not isinstance(row[0], str) or not row[0].strip():
            raise RuntimeError("TOTP_CIPHERTEXT_DECRYPTION_FAILED")
        return row[0]

    def encrypt(self, plaintext: str) -> tuple[bytes, str]:
        if not isinstance(plaintext, str) or not plaintext:
            raise ValueError("TOTP plaintext must be non-empty")
        key_version = next(reversed(self._keys))
        key = self._keys[key_version]
        try:
            with self._connect() as connection:
                row = connection.execute(
                    "SELECT admin_rpc.encrypt_totp_envelope(%s, %s)",
                    (plaintext, key),
                ).fetchone()
        except psycopg.Error as exc:
            raise RuntimeError("TOTP_CIPHERTEXT_ENCRYPTION_FAILED") from exc
        if row is None or not isinstance(row[0], bytes):
            raise RuntimeError("TOTP_CIPHERTEXT_ENCRYPTION_FAILED")
        return row[0], key_version


def _json_value(value: object) -> object:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, frozenset | set | tuple):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_value(item) for item in value]
    return value


def _dt(value: object) -> datetime | None:
    if value is None or isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _uuid_or_none(value: str | None) -> str | None:
    return value or None


_STATUS_BY_REASON: dict[str, int] = {
    "ADMIN_CAPABILITY_DISABLED": 503,
    "ADMIN_TRANSACTION_CAPABILITY_REQUIRED": 403,
    "AUTH_DATABASE_CALLER_FORBIDDEN": 403,
    "AUTH_SESSION_INVALID": 401,
    "ROLE_FORBIDDEN": 403,
    "FUNCTION_FORBIDDEN": 403,
    "SCOPE_FORBIDDEN": 403,
    "MEMBER_PRESET_NEEDS_RESET": 409,
    "INSURER_MANAGED_ACCOUNT": 409,  # 077：通用账号管理不能改保险公司管的电脑账号
    "RESOURCE_NOT_FOUND": 404,
    "REQUEST_INVALID": 422,
    "REMOTE_MONITORING_INVALID": 422,
    "REMOTE_RANGE_INVALID": 422,
    "REMOTE_RANGE_SIZE_INVALID": 422,
    "REMOTE_LOCATION_OUTSIDE_RANGE": 422,
    "REMOTE_CONFIRMATION_FORBIDDEN": 403,
    "BASE_BOX_WEATHER_ONLY": 409,  # 145
    "CONFIG_BUS_LIST_INVALID": 422,
    "CONFIG_METRIC_STATION_MISMATCH": 422,
    "CONFIG_METRIC_UNAVAILABLE": 422,
    "CONFIG_METRIC_UNIT_MISMATCH": 422,
    "VERSION_CONFLICT": 409,
    "IDEMPOTENCY_KEY_REUSED": 409,
    "IDEMPOTENCY_REQUEST_IN_PROGRESS": 409,
    "IDEMPOTENCY_STATE_INVALID": 409,
    "STATE_TRANSITION_INVALID": 409,
    "ORGANIZATION_ACTIVE_STATIONS_PRESENT": 409,
    "STATION_ACTIVE_ORGANIZATION_REQUIRED": 409,
    "STATION_ACTIVE_GATEWAYS_PRESENT": 409,
    "STATION_GATEWAYS_INSTALLED_ELSEWHERE": 409,
    "STATION_ACTIVE_SENSORS_PRESENT": 409,
    "STATION_CODE_CONFLICT": 409,
    "GATEWAY_CODE_CONFLICT": 409,
    "GATEWAY_NODE_ID_CONFLICT": 409,
    "GATEWAY_SERIAL_CONFLICT": 409,
    "GATEWAY_REVOKED_IMMUTABLE": 409,
    "POND_REQUIRED": 422,
    "GATEWAY_ACTIVE_SENSORS_PRESENT": 409,
    "GATEWAY_CREDENTIAL_CURRENT_EXISTS": 409,
    "GATEWAY_CREDENTIAL_VALIDITY_INVALID": 422,
    "GATEWAY_VALID_CREDENTIAL_REQUIRED": 409,
    "SENSOR_CODE_CONFLICT": 409,
    "SENSOR_ADDRESS_CONFLICT": 409,
    "SENSOR_INACTIVE_REQUIRED": 409,
    "SENSOR_ACTIVE_GATEWAY_REQUIRED": 409,
    "SENSOR_VALID_CALIBRATION_REQUIRED": 409,
    "CALIBRATION_CHANGE_REQUEST_REQUIRED": 409,
    "CALIBRATION_REQUEST_INVALID": 422,
    "CALIBRATION_BINDING_CHANGED": 409,
    "CALIBRATION_REQUEST_BINDING_INVALID": 409,
    "CALIBRATION_SCOPE_CHANGED": 409,
    "CALIBRATION_SENSOR_STATE_CHANGED": 409,
    "CALIBRATION_HEAD_CHANGED": 409,
    "CALIBRATION_VALIDITY_INVALID": 422,
    "CALIBRATION_PARAMETERS_INVALID": 422,
    "CALIBRATION_ACTOR_AUTHORIZATION_CHANGED": 403,
    "CALIBRATION_EFFECTIVE_WINDOW_CONFLICT": 409,
    "CALIBRATION_VERSION_CONFLICT": 409,
    "ACTIVE_SENSOR_STATION_METRIC_CONFLICT": 409,
    "METRIC_NOT_REGISTERED": 422,
    "METRIC_NOT_ACTIVE": 409,
    "CHANGE_REQUEST_ACTION_UNSUPPORTED": 422,
    "CHANGE_REQUEST_EXPIRY_INVALID": 422,
    "CHANGE_REQUEST_PAYLOAD_INVALID": 422,
    "CHANGE_REQUEST_REASON_REQUIRED": 422,
    "CHANGE_REQUEST_CHECKER_REQUIRED": 409,
    "CHANGE_REQUEST_MAKER_REQUIRED": 403,
    "CHANGE_REQUEST_EXPIRED": 409,
    "CHANGE_REQUEST_STATE_CONFLICT": 409,
    "CHANGE_REQUEST_SELF_REVIEW_FORBIDDEN": 403,
    "CHANGE_REQUEST_HASH_MISMATCH": 409,
    "CHANGE_REQUEST_REVIEW_ALREADY_RECORDED": 409,
    "CHANGE_REQUEST_ALREADY_APPLIED": 409,
    "CHANGE_REQUEST_APPROVING_CHECKER_REQUIRED": 403,
    "CHANGE_REQUEST_ACTION_MISMATCH": 409,
    "CHANGE_REQUEST_OBJECT_MISMATCH": 409,
    "CHANGE_REQUEST_OBJECT_CHANGED": 409,
    "CHANGE_REQUEST_BINDING_INVALID": 409,
    "BATCH_CODE_CONFLICT": 409,
    "BATCH_PATCH_PLANNED_ONLY": 409,
    "BATCH_ACTIVE_STATION_REQUIRED": 409,
    "BATCH_ACTIVE_STATION_CONFLICT": 409,
    "BATCH_CANCEL_CHANGE_REQUEST_REQUIRED": 409,
    "BATCH_CANCEL_ACTIVE_REQUIRED": 409,
    "BATCH_CANCEL_REASON_REQUIRED": 422,
    "TEST_GENERATOR_SOURCE_FORBIDDEN": 409,
    "INSPECTION_REVISION_FINALIZED_PARENT_REQUIRED": 409,
    "INSPECTION_REVISION_LEAF_REQUIRED": 409,
    "INSPECTION_CANCEL_PENDING_REQUIRED": 409,
    "INSPECTION_CANCELLATION_REASON_REQUIRED": 422,
    "INSPECTION_FINALIZED_IMMUTABLE": 409,
    "ATTACHMENT_SHA256_DUPLICATE": 409,
    "INSPECTION_MAKER_CHECKER_FORBIDDEN": 403,
    "INSPECTION_FINALIZATION_STATE_INVALID": 409,
    "INSPECTION_FINALIZATION_PAYLOAD_INVALID": 422,
    "INSPECTION_RESULT_REQUIRED": 422,
    "INSPECTION_ATTACHMENT_QUARANTINED": 409,
    "ALERT_STATE_TRANSITION_INVALID": 409,
    "ALERT_DISPOSITION_EVIDENCE_REQUIRED": 422,
    "ADVICE_STATE_CONFLICT": 409,
    "ADVICE_DECISION_INVALID": 422,
    "ADVICE_SELF_REVIEW_FORBIDDEN": 403,
    "ADVICE_REVIEW_TIME_INVALID": 409,
    "ADVICE_EXPIRED": 409,
    "ADVICE_NOT_EXPIRED": 409,
    "ADVICE_VALID_UNTIL_REQUIRED": 409,
    "ADVICE_REQUIRED_EVIDENCE_MISSING": 409,
    "EVIDENCE_ID_SET_INVALID": 422,
    "EVIDENCE_REFERENCE_NOT_FOUND": 409,
    "EVIDENCE_SCOPE_MISMATCH": 409,
    "EVIDENCE_PRODUCTION_SOURCE_REQUIRED": 409,
    "EVIDENCE_QUALITY_NOT_GOOD": 409,
    "EVIDENCE_EFFECTIVE_BAD_CORRECTION": 409,
    "EVIDENCE_FUTURE": 409,
    "EVIDENCE_STALE": 409,
    "EVIDENCE_CALIBRATION_INVALID": 409,
    "EVIDENCE_SET_HASH_MISMATCH": 409,
    "FEEDING_ACTIVE_SCOPE_REQUIRED": 409,
    "FEEDING_TEST_SOURCE_FORBIDDEN": 409,
    "FEEDING_ACTIVE_GATEWAY_REQUIRED": 409,
    "FEEDING_CURRENT_GATEWAY_CREDENTIAL_REQUIRED": 409,
    "FEEDING_POLICY_NOT_FOUND": 409,
    "FEEDING_SIX_EVIDENCE_CLASSES_REQUIRED": 409,
    "FEEDING_EVIDENCE_CLASS_INVALID": 422,
    "FEEDING_TYPED_EVIDENCE_INVALID": 409,
    "FEEDING_WATER_EVIDENCE_INCOMPLETE": 409,
    "FEEDING_DEVICE_WATER_REQUIRED": 409,
    "FEEDING_DEVICE_BIOLOGY_REQUIRED": 409,
    "FEEDING_CLIMATE_EVIDENCE_INVALID": 409,
    "FEEDING_CALIBRATION_SINGLE_REQUIRED": 409,
    "FEEDING_EVIDENCE_VALUE_INVALID": 422,
    "FEEDING_DOMAIN_GATE_BLOCKED": 409,
    "FEEDING_PLAN_MAKER_REQUIRED": 403,
    "FEEDING_PLAN_STATE_CONFLICT": 409,
    "FEEDING_PLAN_EXPIRED": 409,
    "FEEDING_REVIEW_REQUEST_SCOPE_MISMATCH": 409,
    "FEEDING_REVIEW_REQUEST_ALREADY_CONSUMED": 409,
    "FEEDING_REVIEW_DECISION_INVALID": 422,
    "FEEDING_SELF_REVIEW_FORBIDDEN": 403,
    "FEEDING_PLAN_NOT_APPROVED": 409,
    "FEEDING_REVIEW_REQUEST_NOT_CONSUMED": 409,
    "FEEDING_COMMAND_ALREADY_PREPARED": 409,
    "FEEDING_LOCAL_SAFETY_LOCK_ACTIVE": 409,
    "FEEDING_DAILY_LIMIT_EXCEEDED": 409,
    "FEEDING_SAFETY_LOCK_ALREADY_ACTIVE": 409,
    "FEEDING_SAFETY_RELEASE_STATE_CONFLICT": 409,
    "FEEDING_SAFETY_RELEASE_SCOPE_MISMATCH": 409,
    "FEEDING_SAFETY_RELEASE_ALREADY_CONSUMED": 409,
    "FEEDING_SAFETY_RELEASE_SELF_REVIEW_FORBIDDEN": 403,
    "FEEDING_SAFETY_RELEASE_HASH_MISMATCH": 409,
    "PAGE_LIMIT_INVALID": 422,
    "CURSOR_INVALID": 422,
    "CORRECTION_PAYLOAD_INVALID": 422,
    "CORRECTION_PARENT_INVALID": 422,
    "CORRECTION_PARENT_NOT_CURRENT_LEAF": 409,
    "CORRECTION_CURRENT_LEAF_REQUIRED": 409,
    "CORRECTION_REVOKE_APPLY_LEAF_REQUIRED": 409,
    "CORRECTION_CHAIN_FORKED": 409,
    "CORRECTION_REVIEW_ALREADY_CONSUMED": 409,
    "CORRECTION_SELF_REVIEW_FORBIDDEN": 403,
    "CORRECTION_REVIEW_BINDING_MISMATCH": 409,
    "CORRECTION_TARGET_CHANGED": 409,
    "CORRECTION_LEAF_CHANGED": 409,
    "CORRECTION_DECISION_INVALID": 422,
    "CORRECTION_MAKER_AUTHORIZATION_CHANGED": 403,
    "CORRECTION_REVIEWER_AUTHORIZATION_CHANGED": 403,
    "METRIC_DDL_FORBIDDEN": 422,
    "METRIC_DIRECTION_DOMAIN_MISMATCH": 422,
    "METRIC_SNAPSHOT_INVALID": 422,
    "METRIC_ALREADY_REGISTERED": 409,
    "METRIC_DEBUG_DOMAIN_PRODUCTION_FORBIDDEN": 422,
    "METRIC_COMPATIBILITY_PLAN_REQUIRED": 422,
    "METRIC_SEMANTIC_CHANGE_REQUIRES_NEW_CODE": 422,
    "METRIC_EXECUTION_CONTRACT_INVALID": 422,
    "METRIC_REVIEW_ALREADY_CONSUMED": 409,
    "METRIC_SELF_REVIEW_FORBIDDEN": 403,
    "METRIC_REVIEW_APPLIER_SEPARATION_REQUIRED": 403,
    "METRIC_REVIEWER_REQUIRED": 403,
    "METRIC_DECISION_INVALID": 422,
    "METRIC_REVIEW_BINDING_MISMATCH": 409,
    "METRIC_REQUEST_NOT_APPROVED": 409,
    "METRIC_SELF_APPLY_FORBIDDEN": 403,
    "METRIC_GLOBAL_APPLY_FORBIDDEN": 403,
    "METRIC_APPLICATION_BINDING_MISMATCH": 409,
    "METRIC_BASE_VERSION_CHANGED": 409,
    "METRIC_MAKER_AUTHORIZATION_CHANGED": 403,
    "METRIC_REVIEWER_AUTHORIZATION_CHANGED": 403,
    "EXPORT_TIME_RANGE_INVALID": 422,
    "EXPORT_TIME_RANGE_TOO_LARGE": 422,
    "EXPORT_SCOPE_TOO_LARGE": 422,
    "PRODUCTION_CLAIM_EXPORT_KIND_INVALID": 422,
    "TEST_DATA_PRODUCTION_ATTESTATION_FORBIDDEN": 409,
    "EVIDENCE_PRODUCTION_ATTESTATION_FORBIDDEN": 409,
    "USER_SELF_STATUS_CHANGE_FORBIDDEN": 403,
    "USER_SELF_ELEVATION_FORBIDDEN": 403,
    "DELEGATION_FORBIDDEN": 403,
    "LAST_PLATFORM_ADMIN_REQUIRED": 409,
    "USER_STATE_TRANSITION_INVALID": 409,
    "USER_MFA_REQUIRED": 409,
    "USER_SCOPE_INVALID": 422,
    "EXPLICIT_STATION_SCOPE_REQUIRED": 409,
    "USER_LOGIN_CONFLICT": 409,
    "ROLE_INVALID": 422,
    "ROLE_BINDING_EXISTS": 409,
    "PATCH_EMPTY": 422,
}


_MESSAGE_REASON: tuple[tuple[str, str], ...] = (
    ("invalid organization state transition", "STATE_TRANSITION_INVALID"),
    ("invalid station state transition", "STATE_TRANSITION_INVALID"),
    ("invalid gateway state transition", "STATE_TRANSITION_INVALID"),
    ("invalid sensor state transition", "STATE_TRANSITION_INVALID"),
    ("ACTIVE gateway requires", "GATEWAY_VALID_CREDENTIAL_REQUIRED"),
    ("ACTIVE sensor requires", "SENSOR_VALID_CALIBRATION_REQUIRED"),
    ("MVP permits only one ACTIVE sensor", "ACTIVE_SENSOR_STATION_METRIC_CONFLICT"),
)


# 行级安全拒绝写 iot.stations 时数据库的原话（建基地时在 RETURNING 处核对能不能看到新基地）
_STATION_ROW_REFUSED = 'new row violates row-level security policy for table "stations"'


class _PostgresAdminCore:
    """Phase 1/2 PostgreSQL core composed with the Phase 3 RPC mixin below."""

    mode = "POSTGRESQL_RPC"
    capabilities = {
        "phase1": True,
        "phase1.auth": True,
        "phase1.rls_read": True,
        "phase2.metadata_core": True,
        "phase2.calibration_read": True,
        "phase2.calibration_write": False,
        "phase3": False,
        "phase4": False,
        "phase5": False,
    }

    def __init__(
        self,
        *,
        dsn: str | None = None,
        password: str | None = None,
        connect_factory: Callable[[], Connection[Any]] | None = None,
        totp_decryptor: TotpSecretDecryptor | None = None,
    ) -> None:
        if connect_factory is None:
            if not dsn or password is None:
                raise ValueError("dsn and password are required without a connection factory")
            parsed = conninfo_to_dict(dsn)
            if parsed.get("password"):
                raise ValueError("PostgreSQL password must not be embedded in the DSN")

            def configured_connect() -> Connection[Any]:
                return psycopg.connect(dsn, password=password, autocommit=False)

            self._connect = configured_connect
        else:
            self._connect = connect_factory
        self._totp_decryptor = totp_decryptor
        self._current_token_hash: ContextVar[str | None] = ContextVar(
            f"huahai_admin_token_{id(self)}", default=None
        )

    @staticmethod
    def _raise_database_error(exc: psycopg.Error) -> None:
        message = str(exc)
        matched = _REASON.search(message)
        reason = matched.group(1) if matched else "DATABASE_OPERATION_REJECTED"
        if matched is None:
            for fragment, mapped in _MESSAGE_REASON:
                if fragment in message:
                    reason = mapped
                    break
        status = _STATUS_BY_REASON.get(reason, 409)
        if isinstance(exc, SerializationFailure):
            reason, status = "SERIALIZATION_CONFLICT", 409
        raise MetadataRepositoryError(
            status,
            reason,
            ("请先在成员设置中保存本次职责或资源范围，再配置后台或大屏权限。"
             if reason == "MEMBER_PRESET_NEEDS_RESET" else
             "这是保险公司的账号，请到“保险公司”页管理。"
             if reason == "INSURER_MANAGED_ACCOUNT" else
             "The database rejected the operation; reload or review the request."),
        ) from exc

    def _rpc(self, statement: str, params: tuple[object, ...] = (), *, write: bool = False) -> Any:
        try:
            with self._connect() as connection:
                if write:
                    connection.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
                row = connection.execute(statement, params).fetchone()
                return None if row is None else row[0]
        except psycopg.Error as exc:
            self._raise_database_error(exc)

    def _protected_rpc(
        self,
        action: str,
        statement: str,
        params: tuple[object, ...] = (),
        *,
        organization_id: str | None = None,
        station_id: str | None = None,
        write: bool = False,
        statement_timeout_ms: int | None = None,
        monitor_refresh: bool = False,
    ) -> Any:
        from .permission_context import SCREEN_READ_ACTIONS, current_function_context

        context = current_function_context.get()
        if context is not None and context.surface == "SCREEN" and action != "function.permissions.self":
            # 大屏只可刷新既有联调派生状态；固定RPC不允许修改用户阈值或设备。
            refresh = (
                write
                and monitor_refresh
                and action == "station.read"
                and organization_id
                and station_id
                and params
                and str(params[0]) == str(station_id)
                and statement
                in {
                    "SELECT admin_rpc.water_monitor_initialize(%s::uuid)",
                    "SELECT admin_rpc.water_monitor_state(%s::uuid,%s,%s,%s)",
                }
            )
            if (write and not refresh) or action not in SCREEN_READ_ACTIONS:
                raise MetadataRepositoryError(403, "SCREEN_ONLY", "大屏请求不能执行后台管理操作。")
            action = "screen.read"
        token = self._current_token_hash.get()
        if token is None:
            raise MetadataRepositoryError(401, "AUTH_SESSION_REQUIRED", "Authentication is required.")
        if statement_timeout_ms is not None and not 100 <= statement_timeout_ms <= 30_000:
            raise ValueError("invalid statement timeout")
        try:
            with self._connect() as connection:
                if not write:
                    connection.execute("SET LOCAL jit=off")
                if write:
                    connection.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
                connection.execute(
                    "SELECT iam.authorize_request(%s, %s, %s, %s)",
                    (token, action, _uuid_or_none(organization_id), _uuid_or_none(station_id)),
                ).fetchone()
                if write and organization_id is not None:
                    installed = connection.execute(
                        "SELECT to_regprocedure('admin_rpc.member_write_fence(uuid,text)') IS NOT NULL"
                    ).fetchone()[0]
                    if installed:
                        connection.execute(
                            "SELECT admin_rpc.member_write_fence(%s,%s)", (organization_id, action),
                        ).fetchone()
                from .pond_request_context import current_pond_request
                pond_request = None if action.startswith("function.permissions.") else current_pond_request.get()
                pond_scope = None
                if pond_request is not None:
                    pond_scope = connection.execute(
                        "SELECT admin_rpc.pond_request_guard(%s::uuid,%s,%s,%s,%s,%s::uuid)",
                        (pond_request.unit_id, pond_request.resource_kind, pond_request.resource_id, action, write, pond_request.user_id),
                    ).fetchone()[0]
                    for related_kind, related_id in pond_request.related_operations:
                        connection.execute(
                            "SELECT admin_rpc.pond_request_guard(%s::uuid,%s,%s,%s,false,%s::uuid)",
                            (pond_request.unit_id, related_kind, related_id, action, pond_request.user_id),
                        ).fetchone()
                if statement_timeout_ms is not None:
                    connection.execute(
                        "SELECT set_config('statement_timeout', %s, true)",
                        (f"{statement_timeout_ms}ms",),
                    )
                row = connection.execute(statement, params).fetchone()
                value = None if row is None else row[0]
                if pond_request is not None and write and pond_request.created_operation_kind:
                    if not isinstance(value, dict):
                        raise MetadataRepositoryError(503, "POND_OPERATION_RESULT_INVALID", "设备操作回执暂不可确认。")
                    operation_id = value.get("request_id") or value.get("deployment_id") or value.get("id")
                    if pond_request.operation_id and str(operation_id) != pond_request.operation_id:
                        raise MetadataRepositoryError(503, "POND_OPERATION_RESULT_INVALID", "设备操作回执身份不一致。")
                    connection.execute(
                        "SELECT admin_rpc.pond_record_operation(%s::uuid,%s,%s::uuid,%s::uuid)",
                        (pond_request.unit_id, pond_request.created_operation_kind, operation_id,
                         pond_request.gateway_id or (pond_scope or {}).get("gateway_id")),
                    ).fetchone()
                if pond_request is not None and pond_request.result_operation_kind and isinstance(value, dict) and value.get("request_id"):
                    connection.execute(
                        "SELECT admin_rpc.pond_request_guard(%s::uuid,%s,%s,%s,false,%s::uuid)",
                        (pond_request.unit_id, pond_request.result_operation_kind, str(value["request_id"]), action, pond_request.user_id),
                    ).fetchone()
                return value
        except psycopg.Error as exc:
            self._raise_database_error(exc)

    def validate_sensor_configuration_contract(self) -> None:
        """Fail startup when a feature-enabled admin lacks its fixed RPCs."""
        signatures = (
            "admin_rpc.sensor_template_list(uuid)",
            "admin_rpc.sensor_template_draft_get(uuid)",
            "admin_rpc.sensor_configuration_get(uuid)",
            "admin_rpc.sensor_configuration_save(uuid,bigint,text,text,text,text,uuid)",
            "admin_rpc.measurement_points(uuid)",
            "admin_rpc.measurement_point_create(uuid,text,uuid)",
            "admin_rpc.sensor_document_batch_list(uuid)",
            "admin_rpc.sensor_app_gateway_get(uuid)",
            "admin_rpc.sensor_app_gateway_baseline_get(uuid)",
            "admin_rpc.sensor_report_get(uuid)",
            "admin_rpc.channel_telemetry(uuid,text,bigint,integer,bigint)",
        )
        try:
            with self._connect() as connection:
                for signature in signatures:
                    row = connection.execute("SELECT to_regprocedure(%s)", (signature,)).fetchone()
                    if not row or row[0] is None:
                        raise RuntimeError("SENSOR_CONFIGURATION_SCHEMA_NOT_READY")
                    if (
                        connection.execute(
                            "SELECT has_function_privilege(current_user,%s,'EXECUTE')", (signature,)
                        ).fetchone()[0]
                        is not True
                    ):
                        raise RuntimeError("SENSOR_CONFIGURATION_ROLE_NOT_READY")
        except psycopg.Error:
            raise RuntimeError("SENSOR_CONFIGURATION_SCHEMA_NOT_READY") from None

    def validate_contract(self) -> dict[str, object]:
        """Fail closed unless 004/005 and the privilege boundary are active."""

        try:
            with self._connect() as connection:
                contract = connection.execute("SELECT admin_rpc.contract_status()").fetchone()[0]
                password_contract = connection.execute(
                    "SELECT admin_rpc.password_change_contract_status()"
                ).fetchone()[0]
                runtime_boundary = connection.execute(
                    """
                    SELECT
                      current_user = 'huahai_admin_login',
                      coalesce((
                        SELECT role_value.rolcanlogin
                          AND NOT role_value.rolinherit
                          AND NOT role_value.rolsuper
                          AND NOT role_value.rolcreatedb
                          AND NOT role_value.rolcreaterole
                          AND NOT role_value.rolreplication
                          AND NOT role_value.rolbypassrls
                        FROM pg_catalog.pg_roles AS role_value
                        WHERE role_value.rolname = current_user
                      ), false),
                      NOT EXISTS (
                        SELECT 1 FROM pg_catalog.pg_auth_members AS membership
                        WHERE membership.member = (
                          SELECT oid FROM pg_catalog.pg_roles WHERE rolname = current_user
                        ) OR membership.roleid = (
                          SELECT oid FROM pg_catalog.pg_roles WHERE rolname = current_user
                        )
                      ),
                      NOT EXISTS (
                      SELECT 1 FROM pg_catalog.pg_class AS relation
                      JOIN pg_catalog.pg_namespace AS namespace
                        ON namespace.oid = relation.relnamespace
                      WHERE namespace.nspname IN ('iam', 'iot')
                        AND relation.relkind IN ('r', 'p', 'v', 'm', 'f')
                        AND has_table_privilege(
                          current_user, relation.oid,
                          'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER'
                        )
                      ),
                      NOT EXISTS (
                        SELECT 1 FROM pg_catalog.pg_sequence AS sequence_value
                        JOIN pg_catalog.pg_class AS relation
                          ON relation.oid = sequence_value.seqrelid
                        JOIN pg_catalog.pg_namespace AS namespace
                          ON namespace.oid = relation.relnamespace
                        WHERE namespace.nspname IN ('iam', 'iot')
                          AND has_sequence_privilege(
                            current_user, sequence_value.seqrelid,
                            'USAGE,SELECT,UPDATE'
                          )
                      ),
                      NOT EXISTS (
                      SELECT 1 FROM pg_catalog.pg_namespace AS namespace
                      WHERE namespace.nspname IN ('iam', 'iot', 'admin_rpc', 'public')
                        AND has_schema_privilege(current_user, namespace.oid, 'CREATE')
                      ),
                      NOT EXISTS (
                        SELECT 1 FROM pg_catalog.pg_namespace AS namespace
                        WHERE namespace.nspname IN ('iot', 'public')
                          AND has_schema_privilege(current_user, namespace.oid, 'USAGE')
                      ),
                      NOT has_database_privilege(current_user, current_database(), 'CREATE'),
                      NOT EXISTS (
                        SELECT 1 FROM pg_catalog.pg_roles AS owner_role
                        WHERE owner_role.rolname IN (
                          'huahai_schema_owner', 'huahai_admin_rpc_owner',
                          'huahai_admin_data_rpc_owner'
                        ) AND (
                          NOT EXISTS (
                            SELECT 1 FROM pg_catalog.pg_default_acl AS defaults
                            WHERE defaults.defaclrole = owner_role.oid
                              AND defaults.defaclnamespace = 0
                              AND defaults.defaclobjtype = 'f'
                          ) OR EXISTS (
                            SELECT 1 FROM pg_catalog.pg_default_acl AS defaults,
                              LATERAL aclexplode(defaults.defaclacl) AS privilege
                            WHERE defaults.defaclrole = owner_role.oid
                              AND defaults.defaclnamespace = 0
                              AND defaults.defaclobjtype = 'f'
                              AND privilege.grantee = 0
                              AND privilege.privilege_type = 'EXECUTE'
                          )
                        )
                      )
                    """
                ).fetchone()
        except psycopg.Error as exc:
            raise RuntimeError("POSTGRES_ADMIN_RPC_CONTRACT_UNAVAILABLE") from exc
        expected = hashlib.sha256(b"005_admin_rpc_rls:v3:2026-09-02-rls-service-policy-isolation").hexdigest()
        expected_foundation = hashlib.sha256(
            b"004_admin_foundation:v4:2026-09-02-default-privilege-remediation"
        ).hexdigest()
        expected_password_change = hashlib.sha256(b"015_admin_password_change:v1:2026-09-03").hexdigest()
        if expected != _EXPECTED_CHECKSUM:
            raise RuntimeError("POSTGRES_ADMIN_ADAPTER_INTERNAL_CHECKSUM_INVALID")
        if expected_foundation != _EXPECTED_FOUNDATION_CHECKSUM:
            raise RuntimeError("POSTGRES_ADMIN_FOUNDATION_INTERNAL_CHECKSUM_INVALID")
        if (
            not isinstance(contract, dict)
            or contract.get("foundation_status") != "APPLIED"
            or contract.get("foundation_checksum") != expected_foundation
            or contract.get("adapter_status") != "APPLIED"
            or contract.get("adapter_checksum") != expected
            or contract.get("role_attributes_secure") is not True
            or contract.get("parent_role_membership_count") != 0
            or contract.get("login_role_grantee_count") != 0
            or contract.get("direct_table_access") is not False
            or contract.get("direct_sequence_access") is not False
            or contract.get("schema_create_access") is not False
            or contract.get("unexpected_schema_usage") is not False
            or contract.get("database_create_access") is not False
            or contract.get("owner_global_function_defaults_secure") is not True
            or runtime_boundary != (True, True, True, True, True, True, True, True, True)
            or not isinstance(password_contract, dict)
            or password_contract.get("status") != "APPLIED"
            or password_contract.get("checksum") != expected_password_change
            or password_contract.get("login_direct_user_access") is not False
        ):
            raise RuntimeError("POSTGRES_ADMIN_RPC_CONTRACT_INVALID")
        return contract

    def _decrypt_totp(self, value: dict[str, object]) -> str | None:
        ciphertext_hex = value.get("totp_ciphertext_hex")
        key_version = value.get("totp_key_version")
        if not ciphertext_hex or not key_version or self._totp_decryptor is None:
            return None
        plaintext = self._totp_decryptor(bytes.fromhex(str(ciphertext_hex)), str(key_version))
        if not isinstance(plaintext, str) or not plaintext.strip():
            raise RuntimeError("TOTP_DECRYPTOR_RETURNED_INVALID_SECRET")
        return plaintext

    def _user(self, value: object) -> AdminUser | None:
        if not isinstance(value, dict):
            return None
        status_value = str(value["status"])
        return AdminUser(
            user_id=str(value["user_id"]),
            login_name=str(value["login_name"]),
            display_name=str(value["display_name"]),
            password_hash=str(value["password_hash"]),
            roles=frozenset(SystemRole(item) for item in value.get("roles", [])),
            organization_scopes=frozenset(str(item) for item in value.get("organization_scopes", [])),
            station_scopes=frozenset(str(item) for item in value.get("station_scopes", [])),
            station_scope_restricted=bool(value.get("station_scope_restricted", False)),
            status=UserStatus(status_value),
            totp_secret=self._decrypt_totp(value),
            mfa_enabled=value.get("mfa_status") == "ENROLLED",
            last_accepted_totp_counter=int(value.get("last_accepted_totp_counter", -1)),
            version=int(value["version"]),
        )

    @staticmethod
    def _session(value: object) -> AdminSession | None:
        if not isinstance(value, dict):
            return None
        return AdminSession(
            session_id=str(value["session_id"]),
            family_id=str(value["family_id"]),
            user_id=str(value["user_id"]),
            user_version=int(value["user_version"]),
            token_hash=str(value["token_hash"]),
            csrf_hash=str(value["csrf_hash"]),
            issued_at=_dt(value["issued_at"]),
            last_seen_at=_dt(value["last_seen_at"]),
            idle_expires_at=_dt(value["idle_expires_at"]),
            absolute_expires_at=_dt(value["absolute_expires_at"]),
            auth_time=_dt(value["auth_time"]),
            mfa_assurance=bool(value["mfa_assurance"]),
            rotated_from_hash=value.get("rotated_from_hash"),
            revoked_at=_dt(value.get("revoked_at")),
            reuse_detected_at=_dt(value.get("reuse_detected_at")),
        )

    @staticmethod
    def _organization(value: dict[str, object]) -> OrganizationRecord:
        return OrganizationRecord(
            organization_id=str(value["organization_id"]),
            name=str(value["name"]),
            credit_subject_ref=value.get("credit_subject_ref"),
            status=OrganizationStatus(str(value["status"])),
            source_type=str(value["source_type"]),
            data_truth=DataTruth(str(value["data_truth"])),
            truth_label=str(value["truth_label"]),
            field_telemetry_verified=bool(value["field_telemetry_verified"]),
            version=int(value["version"]),
            business_type=str(value.get("business_type") or "AQUACULTURE"),
        )

    @staticmethod
    def _station(value: dict[str, object]) -> StationRecord:
        return StationRecord(
            station_id=str(value["station_id"]),
            organization_id=str(value["organization_id"]),
            station_code=str(value["station_code"]),
            name=str(value["name"]),
            status=StationStatus(str(value["status"])),
            source_type=str(value["source_type"]),
            data_truth=DataTruth(str(value["data_truth"])),
            truth_label=str(value["truth_label"]),
            field_telemetry_verified=bool(value["field_telemetry_verified"]),
            gateway_count=int(value.get("gateway_count", 0)),
            sensor_count=int(value.get("sensor_count", 0)),
            batch_count=int(value.get("batch_count", 0)),
            station_type=str(value["station_type"]),
            subtype=value.get("subtype"),
            province=value.get("province"),
            city=value.get("city"),
            district=value.get("district"),
            address_detail=value.get("address_detail"),
            latitude=float(value["latitude"]) if value.get("latitude") is not None else None,
            longitude=float(value["longitude"]) if value.get("longitude") is not None else None,
            version=int(value["version"]),
            demo_capabilities=(
                value["demo_capabilities"] if isinstance(value.get("demo_capabilities"), list) else []
            ),
            remote_monitoring=value.get("remote_monitoring"),
            selection_only=value.get("selection_only") is True,
        )

    @staticmethod
    def _gateway(value: dict[str, object]) -> GatewayRecord:
        return GatewayRecord(
            gateway_id=str(value["gateway_id"]),
            station_id=str(value["station_id"]),
            gateway_code=str(value["gateway_code"]),
            node_id=str(value["node_id"]),
            serial_no=value.get("serial_no"),
            firmware_version=value.get("firmware_version"),
            auth_status=GatewayStatus(str(value["auth_status"])),
            version=int(value["version"]),
            display_name=value.get("display_name"),
            install_position=value.get("install_position"),
        )

    @staticmethod
    def _sensor(value: dict[str, object]) -> SensorRecord:
        return SensorRecord(
            sensor_id=str(value["sensor_id"]),
            gateway_id=str(value["gateway_id"]),
            sensor_code=str(value["sensor_code"]),
            metric_code=int(value["metric_code"]),
            modbus_address=(
                int(value["modbus_address"]) if value.get("modbus_address") is not None else None
            ),
            install_position=value.get("install_position"),
            status=SensorStatus(str(value["status"])),
            version=int(value["version"]),
        )

    @staticmethod
    def _credential(value: dict[str, object]) -> GatewayCredentialRecord:
        return GatewayCredentialRecord(
            credential_id=str(value["credential_id"]),
            gateway_id=str(value["gateway_id"]),
            version_no=int(value["version_no"]),
            credential_hash=str(value["credential_hash"]),
            hash_key_version=str(value["hash_key_version"]),
            valid_from=_dt(value["valid_from"]),
            valid_until=_dt(value.get("valid_until")),
            created_by=str(value["created_by"]),
            revoked_at=_dt(value.get("revoked_at")),
        )

    @staticmethod
    def _calibration(value: dict[str, object]) -> SensorCalibrationRecord:
        return SensorCalibrationRecord(
            calibration_id=str(value["calibration_id"]),
            sensor_id=str(value["sensor_id"]),
            version_no=int(value["version_no"]),
            version_label=str(value["version_label"]),
            parameters=dict(value["parameters"]),
            calibrated_by=str(value["calibrated_by"]),
            calibrated_at=_dt(value["calibrated_at"]),
            valid_from=_dt(value["valid_from"]),
            due_at=_dt(value.get("due_at")),
            source_type=str(value["source_type"]),
            calibration_purpose=str(value["calibration_purpose"]),
            quality_status=str(value["quality_status"]),
            evidence_hash=str(value["evidence_hash"]),
            created_by=str(value["created_by"]),
            revoked_at=_dt(value.get("revoked_at")),
        )

    @staticmethod
    def _change_request(value: dict[str, object]) -> ChangeRequestRecord:
        reviews = tuple(
            ChangeRequestReview(
                review_id=str(review["review_id"]),
                reviewer_id=str(review["reviewer_id"]),
                decision=str(review["decision"]),
                action=str(review["action"]),
                object_type=str(review["object_type"]),
                object_id=str(review["object_id"]),
                base_version=(int(review["base_version"]) if review["base_version"] is not None else None),
                payload_hash=str(review["payload_hash"]),
                scope_hash=str(review["scope_hash"]),
                object_hash=str(review["object_hash"]),
                reviewed_at=_dt(review["reviewed_at"]),
            )
            for review in value.get("reviews", [])
        )
        return ChangeRequestRecord(
            request_id=str(value["request_id"]),
            action=str(value["action"]),
            object_type=str(value["object_type"]),
            object_id=str(value["object_id"]),
            organization_id=(str(value["organization_id"]) if value.get("organization_id") else None),
            station_id=(str(value["station_id"]) if value.get("station_id") else None),
            payload=dict(value["payload"]),
            payload_hash=str(value["payload_hash"]),
            scope_hash=str(value["scope_hash"]),
            object_hash=str(value["object_hash"]),
            base_version=(int(value["base_version"]) if value["base_version"] is not None else None),
            status=ChangeRequestStatus(str(value["status"])),
            created_by=str(value["created_by"]),
            expires_at=_dt(value["expires_at"]),
            version=int(value["version"]),
            submitted_at=_dt(value.get("submitted_at")),
            applied_at=_dt(value.get("applied_at")),
            applied_by=value.get("applied_by"),
            reviews=reviews,
            intended_applier_id=(
                str(value["intended_applier_id"]) if value.get("intended_applier_id") else None
            ),
            plan_hash=(str(value["plan_hash"]) if value.get("plan_hash") else None),
        )

    @staticmethod
    def _command(command: WriteCommand) -> Jsonb:
        return Jsonb(_json_value(asdict(command)))

    @staticmethod
    def _write_result(value: object, mapper: Callable[[dict[str, object]], Any]) -> WriteResult:
        if not isinstance(value, dict) or not isinstance(value.get("value"), dict):
            raise RuntimeError("POSTGRES_ADMIN_RPC_RESPONSE_INVALID")
        return WriteResult(mapper(value["value"]), replayed=bool(value.get("replayed")))

    # Phase 1 authentication/session methods -----------------------------

    def find_user_by_login(self, login_name: str) -> AdminUser | None:
        return self._user(self._rpc("SELECT admin_rpc.find_user_by_login(%s)", (login_name,)))

    def get_user(self, user_id: str) -> AdminUser | None:
        return self._user(self._rpc("SELECT admin_rpc.get_user(%s)", (user_id,)))

    @staticmethod
    def _throttle_hash(throttle_key: str) -> str:
        return hashlib.sha256(throttle_key.encode("utf-8")).hexdigest()

    def is_login_throttled(self, throttle_key: str, now: datetime) -> bool:
        return bool(
            self._rpc(
                "SELECT admin_rpc.is_login_throttled(%s, %s)",
                (self._throttle_hash(throttle_key), now),
            )
        )

    def record_login_failure(
        self,
        throttle_key: str,
        now: datetime,
        *,
        window_seconds: int,
        threshold: int,
        lock_seconds: int,
    ) -> bool:
        return bool(
            self._rpc(
                "SELECT admin_rpc.record_login_failure(%s, %s, %s, %s, %s)",
                (self._throttle_hash(throttle_key), now, window_seconds, threshold, lock_seconds),
            )
        )

    def clear_login_failures(self, throttle_key: str) -> None:
        self._rpc(
            "SELECT admin_rpc.clear_login_failures(%s)",
            (self._throttle_hash(throttle_key),),
        )

    def save_mfa_challenge(self, challenge: MfaChallenge) -> None:
        self._rpc(
            "SELECT admin_rpc.save_mfa_challenge(%s)",
            (Jsonb(_json_value(asdict(challenge))),),
        )

    def get_mfa_challenge(self, challenge_hash: str) -> MfaChallenge | None:
        value = self._rpc("SELECT admin_rpc.get_mfa_challenge(%s)", (challenge_hash,))
        if not isinstance(value, dict):
            return None
        return MfaChallenge(
            challenge_hash=str(value["challenge_hash"]),
            user_id=str(value["user_id"]),
            created_at=_dt(value["created_at"]),
            expires_at=_dt(value["expires_at"]),
            consumed_at=_dt(value.get("consumed_at")),
            failed_attempts=int(value["failed_attempts"]),
        )

    def complete_mfa_challenge(
        self, challenge_hash: str, accepted_counter: int, now: datetime
    ) -> tuple[str, AdminUser | None]:
        value = self._rpc(
            "SELECT admin_rpc.complete_mfa_challenge(%s, %s, %s)",
            (challenge_hash, accepted_counter, now),
        )
        return str(value["result"]), self._user(value.get("user"))

    def record_mfa_failure(self, challenge_hash: str, now: datetime, *, max_attempts: int) -> str:
        return str(
            self._rpc(
                "SELECT admin_rpc.record_mfa_failure(%s, %s, %s)",
                (challenge_hash, now, max_attempts),
            )
        )

    def create_session(self, session: AdminSession) -> None:
        self._rpc(
            "SELECT admin_rpc.create_session(%s)",
            (Jsonb(_json_value(asdict(session))),),
        )

    def bind_session_context(self, hashed_token: str) -> None:
        """Bind an already authenticated identity in the calling request task.

        This only propagates worker authentication context. Every protected RPC
        still authorizes this token against the database in its own transaction.
        """
        self._current_token_hash.set(hashed_token)

    def insurer_screen_identity(self, user_id: str) -> Any:
        """保险电脑账号（075 iam.insurer_screen_accounts 人的账号、
        077 iam.insurer_display_accounts 大屏幕账号）：
        不是 → None；是 → {"kind": "PERSON"|"DISPLAY", "insurer": {…} | None, …}
        （DISPLAY 另带 display_name）。
        查询失败照常抛错（请求入口据此拒绝，不当成“不是保险账号”）。"""
        return self._rpc("SELECT admin_rpc.insurer_screen_identity(%s)", (user_id,))

    def resolve_session(self, hashed_token: str, now: datetime) -> SessionResolution:
        value = self._rpc("SELECT admin_rpc.resolve_session(%s, %s)", (hashed_token, now))
        state = SessionState(str(value["state"]))
        if state is SessionState.ACTIVE:
            self._current_token_hash.set(hashed_token)
        elif self._current_token_hash.get() == hashed_token:
            self._current_token_hash.set(None)
        return SessionResolution(
            state,
            session=self._session(value.get("session")),
            user=self._user(value.get("user")),
        )

    def touch_session(self, session_id: str, now: datetime, idle_expires_at: datetime) -> AdminSession | None:
        return self._session(
            self._rpc(
                "SELECT admin_rpc.touch_session(%s, %s, %s)",
                (session_id, now, idle_expires_at),
            )
        )

    def replace_session_csrf(self, session_id: str, csrf_hash: str, now: datetime) -> AdminSession | None:
        current = self._current_token_hash.get()
        if current is None:
            return None
        return self._session(
            self._rpc(
                "SELECT admin_rpc.replace_session_csrf(%s, %s, %s, %s)",
                (session_id, current, csrf_hash, now),
            )
        )

    def rotate_session(self, old_token_hash: str, replacement: AdminSession, now: datetime) -> str:
        result = str(
            self._rpc(
                "SELECT admin_rpc.rotate_session(%s, %s, %s)",
                (old_token_hash, Jsonb(_json_value(asdict(replacement))), now),
            )
        )
        if result == "ROTATED":
            self._current_token_hash.set(replacement.token_hash)
        elif result == "REUSED":
            self._current_token_hash.set(None)
        return result

    def revoke_session(self, hashed_token: str, now: datetime) -> bool:
        result = bool(self._rpc("SELECT admin_rpc.revoke_session(%s, %s)", (hashed_token, now)))
        if self._current_token_hash.get() == hashed_token:
            self._current_token_hash.set(None)
        return result

    def revoke_user_sessions(self, user_id: str, now: datetime) -> int:
        self._current_token_hash.set(None)
        return int(self._rpc("SELECT admin_rpc.revoke_user_sessions(%s, %s)", (user_id, now)))

    def change_password(
        self,
        *,
        user_id: str,
        expected_password_hash: str,
        new_password_hash: str,
        at: datetime,
        audit_event: SecurityAuditEvent,
    ) -> tuple[AdminUser, int]:
        token = self._current_token_hash.get()
        if token is None:
            raise MetadataRepositoryError(401, "AUTH_SESSION_REQUIRED", "Authentication is required.")
        value = self._rpc(
            "SELECT admin_rpc.change_own_password(%s, %s, %s, %s, %s, %s)",
            (
                token,
                user_id,
                expected_password_hash,
                new_password_hash,
                at,
                Jsonb(_json_value(asdict(audit_event))),
            ),
        )
        if not isinstance(value, dict):
            raise RuntimeError("POSTGRES_ADMIN_RPC_RESPONSE_INVALID")
        user = self._user(value.get("user"))
        if user is None:
            raise RuntimeError("POSTGRES_ADMIN_RPC_RESPONSE_INVALID")
        self._current_token_hash.set(None)
        return user, int(value.get("revoked_sessions", 0))

    # Scoped reads --------------------------------------------------------

    def list_organizations(self) -> list[OrganizationRecord]:
        values = self._protected_rpc("organization.read", "SELECT admin_rpc.list_organizations()")
        return [self._organization(item) for item in values]

    def get_organization(self, organization_id: str) -> OrganizationRecord | None:
        from .permission_context import MODULE_READ_ACTIONS, current_function_context

        context = current_function_context.get()
        if context is not None and context.code in MODULE_READ_ACTIONS:
            value = self._protected_rpc(
                MODULE_READ_ACTIONS[context.code],
                "SELECT admin_rpc.function_organization_context(%s,%s)",
                (MODULE_READ_ACTIONS[context.code], organization_id),
                organization_id=organization_id,
            )
            return self._organization(value) if isinstance(value, dict) else None
        value = self._protected_rpc(
            "organization.read",
            "SELECT admin_rpc.get_organization(%s)",
            (organization_id,),
            organization_id=organization_id,
        )
        return self._organization(value) if isinstance(value, dict) else None

    def list_stations(self) -> list[StationRecord]:
        values = self._protected_rpc("station.read", "SELECT admin_rpc.list_stations()")
        return [self._station(item) for item in values]

    def get_station(self, station_id: str) -> StationRecord | None:
        from .permission_context import MODULE_READ_ACTIONS, current_function_context

        context = current_function_context.get()
        if context is not None and context.code in MODULE_READ_ACTIONS and context.code != "station:read":
            value = self._protected_rpc(
                MODULE_READ_ACTIONS[context.code],
                "SELECT admin_rpc.function_station_context(%s,%s)",
                (MODULE_READ_ACTIONS[context.code], station_id),
            )
            return self._station(value) if isinstance(value, dict) else None
        value = self._protected_rpc("station.read", "SELECT admin_rpc.get_station(%s)", (station_id,))
        return self._station(value) if isinstance(value, dict) else None

    def get_stations(self, identifiers) -> dict[str, StationRecord | None]:
        from .permission_context import MODULE_READ_ACTIONS, current_function_context

        ids = sorted({str(identifier) for identifier in identifiers})
        if not ids:
            return {}
        context = current_function_context.get()
        if context is not None and context.code in MODULE_READ_ACTIONS and context.code != "station:read":
            action = MODULE_READ_ACTIONS[context.code]
            values = self._protected_rpc(
                action,
                "SELECT COALESCE(jsonb_object_agg(identifier, "
                "admin_rpc.function_station_context(%s,identifier)),'{}'::jsonb) "
                "FROM unnest(%s::text[]) AS identifier",
                (action, ids),
            )
        else:
            values = self._protected_rpc(
                "station.read",
                "SELECT COALESCE(jsonb_object_agg(identifier, "
                "admin_rpc.get_station(identifier)),'{}'::jsonb) "
                "FROM unnest(%s::text[]) AS identifier",
                (ids,),
            )
        return {identifier: self._station(value) if isinstance(value := values.get(identifier), dict) else None
                for identifier in ids}

    def list_gateways(self) -> list[GatewayRecord]:
        values = self._protected_rpc("gateway.read", "SELECT admin_rpc.list_gateways()")
        return [self._gateway(item) for item in values]

    def get_gateway(self, identifier: str) -> GatewayRecord | None:
        value = self._protected_rpc("gateway.read", "SELECT admin_rpc.get_gateway(%s)", (identifier,))
        return self._gateway(value) if isinstance(value, dict) else None

    def list_sensors(self) -> list[SensorRecord]:
        values = self._protected_rpc("sensor.read", "SELECT admin_rpc.list_sensors()")
        return [self._sensor(item) for item in values]

    def get_sensor(self, identifier: str) -> SensorRecord | None:
        value = self._protected_rpc("sensor.read", "SELECT admin_rpc.get_sensor(%s)", (identifier,))
        return self._sensor(value) if isinstance(value, dict) else None

    def list_metrics(self) -> list[MetricDefinitionRecord]:
        values = self._protected_rpc("metric.read", "SELECT admin_rpc.list_metrics()")
        return [MetricDefinitionRecord(**item) for item in values]

    def list_gateway_credentials(self, gateway_id: str) -> list[GatewayCredentialRecord]:
        values = self._protected_rpc(
            "gateway.read", "SELECT admin_rpc.list_gateway_credentials(%s)", (gateway_id,)
        )
        return [self._credential(item) for item in values]

    def list_sensor_calibrations(self, sensor_id: str) -> list[SensorCalibrationRecord]:
        values = self._protected_rpc(
            "sensor.read", "SELECT admin_rpc.list_sensor_calibrations(%s)", (sensor_id,)
        )
        return [self._calibration(item) for item in values]

    def get_change_request(self, request_id: str) -> ChangeRequestRecord | None:
        value = self._protected_rpc("gateway.read", "SELECT admin_rpc.get_change_request(%s)", (request_id,))
        return self._change_request(value) if isinstance(value, dict) else None

    # Scoped writes -------------------------------------------------------

    def create_organization(
        self, *, name: str, credit_subject_ref: str | None, command: WriteCommand
    ) -> WriteResult:
        value = self._protected_rpc(
            "organization.create",
            "SELECT admin_rpc.create_organization(%s, %s, %s)",
            (name, credit_subject_ref, self._command(command)),
            write=True,
        )
        return self._write_result(value, self._organization)

    # 一步开通公司与公司超级管理员（SQL 011）。手机号与摘要由上游规范化 / 计算。

    def open_company(
        self,
        *,
        name: str,
        display_name: str,
        phone: str,
        phone_hash: str,
        password_hash: str,
        command_id: str,
        business_type: str = "AQUACULTURE",
    ) -> dict[str, Any]:
        value = self._protected_rpc(
            "organization.create",
            "SELECT admin_rpc.open_company(%s, %s, %s, %s, %s, %s::uuid, %s)",
            (name, display_name, phone, phone_hash, password_hash, command_id, business_type),
            write=True,
        )
        if not isinstance(value, dict) or not isinstance(value.get("super_admin"), dict):
            raise RuntimeError("POSTGRES_ADMIN_RPC_RESPONSE_INVALID")
        return value

    def add_company_super_admin(
        self,
        organization_id: str,
        *,
        display_name: str,
        phone: str,
        phone_hash: str,
        password_hash: str,
        command_id: str,
    ) -> dict[str, Any]:
        value = self._protected_rpc(
            "function.permissions.manage",
            "SELECT admin_rpc.add_company_super_admin(%s::uuid, %s, %s, %s, %s, %s::uuid)",
            (organization_id, display_name, phone, phone_hash, password_hash, command_id),
            organization_id=organization_id,
            write=True,
        )
        if not isinstance(value, dict) or "user_id" not in value:
            raise RuntimeError("POSTGRES_ADMIN_RPC_RESPONSE_INVALID")
        return value

    def list_company_super_admins(self, organization_id: str) -> dict[str, Any]:
        value = self._protected_rpc(
            "function.permissions.manage",
            "SELECT admin_rpc.list_company_super_admins(%s::uuid)",
            (organization_id,),
            organization_id=organization_id,
        )
        if not isinstance(value, dict) or not isinstance(value.get("items"), list):
            raise RuntimeError("POSTGRES_ADMIN_RPC_RESPONSE_INVALID")
        return value

    def set_own_password_without_old(
        self, *, user_id: str, new_password_hash: str, at: datetime, audit_event: SecurityAuditEvent,
        keep_session_id: str | None = None,
    ) -> int:
        """短信账号本人设置登录密码；本人、改密、保留本次登录（本事务 capability 的会话，
        keep_session_id 只用于内存仓库）、其他会话失效与审计都由数据库函数完成。"""
        value = self._protected_rpc(
            "function.permissions.self",
            "SELECT admin_rpc.set_own_password_without_old(%s)",
            (new_password_hash,),
            write=True,
        )
        if not isinstance(value, dict) or str(value.get("user_id")) != str(user_id):
            raise RuntimeError("POSTGRES_ADMIN_RPC_RESPONSE_INVALID")
        return int(value.get("revoked_sessions", 0))

    def update_organization(
        self,
        organization_id: str,
        *,
        expected_version: int,
        changes: dict[str, object],
        command: WriteCommand,
    ) -> WriteResult:
        value = self._protected_rpc(
            "organization.update",
            "SELECT admin_rpc.update_organization(%s, %s, %s, %s)",
            (organization_id, expected_version, Jsonb(_json_value(changes)), self._command(command)),
            organization_id=organization_id,
            write=True,
        )
        return self._write_result(value, self._organization)

    def transition_organization(
        self,
        organization_id: str,
        *,
        expected_version: int,
        target_status: OrganizationStatus,
        command: WriteCommand,
    ) -> WriteResult:
        value = self._protected_rpc(
            "organization.transition",
            "SELECT admin_rpc.transition_organization(%s, %s, %s, %s)",
            (organization_id, expected_version, target_status.value, self._command(command)),
            organization_id=organization_id,
            write=True,
        )
        return self._write_result(value, self._organization)

    def create_station(self, *, command: WriteCommand, **values: object) -> WriteResult:
        organization_id = str(values["organization_id"])
        params = (
            organization_id,
            values["station_code"],
            values["name"],
            values["station_type"],
            values.get("subtype"),
            values.get("province"),
            values.get("city"),
            values.get("district"),
            values.get("latitude"),
            values.get("longitude"),
            self._command(command),
        )
        statement = "SELECT admin_rpc.create_station(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"
        if values.get("address_detail") is not None:
            params = params[:-1] + (values["address_detail"], params[-1])
            statement = "SELECT admin_rpc.create_station(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"
        if values.get("remote_monitoring") is not None:
            params = (
                organization_id,
                values["station_code"],
                values["name"],
                values["station_type"],
                values.get("subtype"),
                values.get("province"),
                values.get("city"),
                values.get("district"),
                values.get("latitude"),
                values.get("longitude"),
                values.get("address_detail"),
                Jsonb(values["remote_monitoring"]),
                self._command(command),
            )
            statement = "SELECT admin_rpc.create_station(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"
        try:
            value = self._protected_rpc(
                "station.create",
                statement,
                params,
                organization_id=organization_id,
                write=True,
            )
        except MetadataRepositoryError as error:
            # 范围只有部分基地的人看不到新基地，建不成；只认这一条，别的数据库错误照旧
            cause = error.__cause__
            if (
                isinstance(cause, psycopg.errors.InsufficientPrivilege)
                and cause.diag.message_primary == _STATION_ROW_REFUSED
            ):
                raise MetadataRepositoryError(
                    403, "SCOPE_FORBIDDEN", "你只管部分基地，不能新建基地"
                ) from cause
            raise
        return self._write_result(value, self._station)

    def update_station(
        self,
        identifier: str,
        *,
        expected_version: int,
        changes: dict[str, object],
        command: WriteCommand,
    ) -> WriteResult:
        value = self._protected_rpc(
            "station.update",
            "SELECT admin_rpc.update_station(%s, %s, %s, %s)",
            (identifier, expected_version, Jsonb(_json_value(changes)), self._command(command)),
            organization_id=command.audit_event.organization_id,
            station_id=command.audit_event.station_id,
            write=True,
        )
        return self._write_result(value, self._station)

    def transition_station(
        self,
        identifier: str,
        *,
        expected_version: int,
        target_status: StationStatus,
        command: WriteCommand,
    ) -> WriteResult:
        value = self._protected_rpc(
            "station.transition",
            "SELECT admin_rpc.transition_station(%s, %s, %s, %s)",
            (identifier, expected_version, target_status.value, self._command(command)),
            organization_id=command.audit_event.organization_id,
            station_id=command.audit_event.station_id,
            write=True,
        )
        return self._write_result(value, self._station)

    def create_gateway(self, *, command: WriteCommand, **values: object) -> WriteResult:
        params = (
            values["station_id"],
            values["gateway_code"],
            values["node_id"],
            values.get("serial_no"),
            values.get("firmware_version"),
            self._command(command),
        )
        value = self._protected_rpc(
            "gateway.create",
            "SELECT admin_rpc.create_gateway(%s,%s,%s,%s,%s,%s)",
            params,
            organization_id=command.audit_event.organization_id,
            station_id=command.audit_event.station_id,
            write=True,
        )
        return self._write_result(value, self._gateway)

    def gateway_serial_context(self, identifier: str, unit_id: str) -> dict:
        return self._protected_rpc(
            "gateway.update", "SELECT admin_rpc.pond_gateway_serial_context(%s,%s::uuid)",
            (identifier, unit_id),
        )

    def update_gateway(
        self,
        identifier: str,
        *,
        expected_version: int,
        changes: dict[str, object],
        at: datetime,
        command: WriteCommand,
        unit_id: str | None = None,
    ) -> WriteResult:
        del at
        statement = "SELECT admin_rpc.update_gateway(%s, %s, %s, %s)"
        params = (identifier, expected_version, Jsonb(_json_value(changes)), self._command(command))
        if unit_id is not None:
            statement = "SELECT admin_rpc.update_gateway_serial_for_pond(%s,%s::uuid,%s,%s,%s)"
            params = (identifier, unit_id, *params[1:])
        value = self._protected_rpc(
            "gateway.update",
            statement,
            params,
            organization_id=command.audit_event.organization_id,
            station_id=command.audit_event.station_id,
            write=True,
        )
        return self._write_result(value, self._gateway)

    def rename_gateway(
        self,
        gateway_id: str,
        *,
        expected_version: int,
        display_name: str,
        command: WriteCommand,
        unit_id: str | None = None,
    ) -> WriteResult:
        try:
            target = str(UUID(gateway_id))
        except ValueError:
            raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.") from None
        value = self._protected_rpc(
            "gateway.update",
            "SELECT admin_rpc.rename_gateway(%s::uuid,%s::uuid,%s,%s,%s)",
            (target, unit_id, expected_version, display_name, self._command(command)),
            organization_id=command.audit_event.organization_id,
            station_id=command.audit_event.station_id,
            write=True,
        )
        return self._write_result(value, self._gateway)

    def quarantine_gateway(
        self, identifier: str, *, expected_version: int, command: WriteCommand
    ) -> WriteResult:
        value = self._protected_rpc(
            "gateway.quarantine",
            "SELECT admin_rpc.quarantine_gateway(%s, %s, %s)",
            (identifier, expected_version, self._command(command)),
            organization_id=command.audit_event.organization_id,
            station_id=command.audit_event.station_id,
            write=True,
        )
        return self._write_result(value, self._gateway)

    def create_gateway_credential(
        self,
        identifier: str,
        *,
        credential_hash: str,
        hash_key_version: str,
        valid_from: datetime,
        valid_until: datetime | None,
        command: WriteCommand,
    ) -> WriteResult:
        value = self._protected_rpc(
            "gateway.credential.register_hash",
            "SELECT admin_rpc.create_gateway_credential(%s,%s,%s,%s,%s,%s)",
            (identifier, credential_hash, hash_key_version, valid_from, valid_until, self._command(command)),
            organization_id=command.audit_event.organization_id,
            station_id=command.audit_event.station_id,
            write=True,
        )
        return self._write_result(value, self._credential)

    def create_sensor(self, *, command: WriteCommand, **values: object) -> WriteResult:
        value = self._protected_rpc(
            "sensor.create",
            "SELECT admin_rpc.create_sensor(%s,%s,%s,%s,%s,%s)",
            (
                values["gateway_id"],
                values["sensor_code"],
                values["metric_code"],
                values.get("modbus_address"),
                values.get("install_position"),
                self._command(command),
            ),
            organization_id=command.audit_event.organization_id,
            station_id=command.audit_event.station_id,
            write=True,
        )
        return self._write_result(value, self._sensor)

    def update_sensor(
        self,
        identifier: str,
        *,
        expected_version: int,
        changes: dict[str, object],
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        del at
        value = self._protected_rpc(
            "sensor.update",
            "SELECT admin_rpc.update_sensor(%s, %s, %s, %s)",
            (identifier, expected_version, Jsonb(_json_value(changes)), self._command(command)),
            organization_id=command.audit_event.organization_id,
            station_id=None,
            write=True,
        )
        return self._write_result(value, self._sensor)

    def transition_sensor(
        self,
        identifier: str,
        *,
        expected_version: int,
        target_status: SensorStatus,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        value = self._protected_rpc(
            "sensor.transition",
            "SELECT admin_rpc.transition_sensor(%s,%s,%s,%s,%s)",
            (identifier, expected_version, target_status.value, at, self._command(command)),
            organization_id=command.audit_event.organization_id,
            station_id=command.audit_event.station_id,
            write=True,
        )
        return self._write_result(value, self._sensor)

    def create_sensor_calibration(self, identifier: str, **_values: object) -> WriteResult:
        del identifier
        raise MetadataRepositoryError(
            503,
            "ADMIN_CAPABILITY_DISABLED",
            "Production calibration writes require a change_request_id API contract.",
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
        if object_type != "gateway" or action not in {"gateway.activate", "gateway.revoke"}:
            raise MetadataRepositoryError(
                503,
                "ADMIN_CAPABILITY_DISABLED",
                "Only gateway Phase 2 change requests are enabled in PostgreSQL.",
            )
        value = self._protected_rpc(
            action,
            "SELECT admin_rpc.create_gateway_change_request(%s,%s,%s,%s,%s,%s)",
            (
                action,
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
        self, request_id: str, *, actor_id: str, at: datetime, command: WriteCommand
    ) -> WriteResult:
        request_value = self.get_change_request(request_id)
        if request_value is None:
            raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
        value = self._protected_rpc(
            request_value.action,
            "SELECT admin_rpc.submit_change_request(%s,%s,%s,%s)",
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
        if request_value is None:
            raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
        value = self._protected_rpc(
            request_value.action,
            "SELECT admin_rpc.review_change_request(%s,%s,%s,%s,%s,%s)",
            (request_id, reviewer_id, decision, supplied_payload_hash, at, self._command(command)),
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
        if request_value is None:
            raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
        value = self._protected_rpc(
            request_value.action,
            "SELECT admin_rpc.apply_gateway_change_request(%s,%s,%s,%s,%s,%s,%s)",
            (
                request_id,
                actor_id,
                supplied_payload_hash,
                expected_action,
                expected_object_id,
                at,
                self._command(command),
            ),
            organization_id=request_value.organization_id,
            station_id=request_value.station_id,
            write=True,
        )
        if not isinstance(value, dict) or not isinstance(value.get("value"), dict):
            raise RuntimeError("POSTGRES_ADMIN_RPC_RESPONSE_INVALID")
        result_value = value["value"]
        return WriteResult(
            (self._change_request(result_value["change_request"]), self._gateway(result_value["gateway"])),
            replayed=bool(value.get("replayed")),
        )

    def record_security_event(self, event: SecurityAuditEvent) -> None:
        self._rpc(
            "SELECT admin_rpc.record_security_event(%s)",
            (Jsonb(_json_value(asdict(event))),),
        )

    def list_audit_events(self) -> list[SecurityAuditEvent]:
        return [_audit_event(value) for value in
                self._protected_rpc("audit.read", "SELECT admin_rpc.list_audit_events()")]

    def page_audit_events(
        self, wanted: AuditEventFilter, *, limit: int, offset: int
    ) -> tuple[list[SecurityAuditEvent], int]:
        """只读要看的那一页（迁移 156）；库里还没有这两个函数时，照旧整表读出来再切页。"""
        if "\0" in "".join(filter(None, (wanted.organization_id, wanted.station_id, wanted.action,
                                         wanted.result, wanted.actor, wanted.q))):
            return [], 0  # 库里存不了这个字符，不可能有
        try:
            organizations = self._protected_rpc("audit.read", "SELECT admin_rpc.audit_event_organizations()")
            found = self._protected_rpc(
                "audit.read",
                "SELECT admin_rpc.page_audit_events(%s,%s,%s)",
                (Jsonb({
                    "platform": wanted.platform,
                    # 逐家核对权限要查库：选定了一家就只核对它
                    "organizations": [org for org in organizations
                                      if wanted.organization_id in (None, org) and wanted.can_see_organization(org)],
                    "stations": None if wanted.stations is None else sorted(wanted.stations),
                    "organization_id": wanted.organization_id, "station_id": wanted.station_id,
                    "action": wanted.action, "result": wanted.result, "actor": wanted.actor, "q": wanted.q,
                    "date_from": wanted.date_from and wanted.date_from.isoformat(),
                    "date_to": wanted.date_to and wanted.date_to.isoformat(),
                    "oldest_first": wanted.oldest_first,
                }), limit, offset),
            )
        except MetadataRepositoryError as error:
            if not isinstance(error.__cause__, psycopg.errors.UndefinedFunction):
                raise
            return wanted.page(self.list_audit_events(), limit, offset)
        return [_audit_event(value) for value in found["items"]], found["total"]


def _audit_event(value: dict[str, Any]) -> SecurityAuditEvent:
    return SecurityAuditEvent(
        event_id=str(value["event_id"]),
        trace_id=str(value.get("trace_id") or ""),
        actor_hint=value.get("actor_hint"),
        action=str(value["action"]),
        target_hint=value.get("target_hint"),
        result=str(value.get("result") or "RECORDED"),
        reason_code=str(value["reason_code"]),
        occurred_at=_dt(value["occurred_at"]),
        organization_id=(str(value["organization_id"]) if value.get("organization_id") else None),
        station_id=str(value["station_id"]) if value.get("station_id") else None,
        remote_address=value.get("remote_address"),
        user_agent_hash=value.get("user_agent_hash"),
    )


class PostgresPhase2Repository(_PostgresAdminCore):
    """Stage-specific adapter for validating the 005 Phase 1/2 contract."""


class PostgresPhase3Repository(PostgresPhase3Mixin, _PostgresAdminCore):
    """Stage-specific adapter for validating the 006 Phase 3 contract."""

    capabilities = {
        **_PostgresAdminCore.capabilities,
        "phase3": True,
        "phase3.attachment_metadata": True,
        "phase3.object_upload_scan": False,
    }


class PostgresPhase4Repository(PostgresPhase4Mixin, PostgresPhase3Repository):
    """Stage-specific adapter for validating the 007 Phase 4 contract."""

    capabilities = {
        **_PostgresAdminCore.capabilities,
        "phase3": True,
        "phase3.attachment_metadata": True,
        "phase3.object_upload_scan": False,
        "phase4": True,
        "phase4.command_draft_only": True,
        "phase4.dispatch": False,
        "phase4.receipt": False,
        "phase4.emergency_stop": False,
    }


class PostgresAdminRepository(
    PostgresDiseaseDemoMixin,
    PostgresAquacultureMixin,
    PostgresAquacultureRealMixin,
    PostgresOperationsMixin,
    PostgresIamManagementMixin,
    PostgresCalibrationMixin,
    PostgresPhase5Mixin,
    PostgresPhase4Repository,
):
    """Current PostgreSQL adapter with read-only operations visibility."""

    capabilities = {
        **PostgresPhase4Repository.capabilities,
        "phase5": True,
        "phase5.corrections": True,
        "phase5.metric_registry": True,
        "phase5.export_candidate": True,
        "phase5.tdengine_read": False,
        "phase5.tdengine_cleanup_dry_run": False,
        "phase5.tdengine_delete": False,
        "phase5.oss_signature": False,
        "phase5.external_attestation": False,
        "phase1.iam_management": True,
        "phase1.mfa_enrollment": True,
        "phase1.mfa_reset": False,
        "phase2.calibration_write": True,
        "phase2.calibration_maker_checker": True,
        "supports_iam_keyset_pagination": True,
        "phase6.operations_readonly": True,
        "phase6.ingest_retry": False,
        "phase6.outbox": False,
        "phase6.system_health": True,
        "phase6.tdengine_readonly": False,
    }


__all__ = [
    "PostgresAdminRepository",
    "PostgresPhase2Repository",
    "PostgresPhase3Repository",
    "PostgresPhase4Repository",
    "PostgresPgpTotpDecryptor",
    "TotpSecretDecryptor",
]
