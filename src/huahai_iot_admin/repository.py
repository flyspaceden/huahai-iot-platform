"""Replaceable repository boundary and an explicit in-memory demo adapter."""

from __future__ import annotations

import hmac
from dataclasses import replace
from datetime import datetime, timedelta
from threading import RLock
from typing import Protocol, runtime_checkable

from huahai_iot.feeding import FeedingPolicy

from .iam_management import IamManagementMemoryMixin, effective_user, managed_user
from .metadata_repository import (
    DEFAULT_METRICS,
    MetadataRepositoryError,
    Phase2MetadataMixin,
    WriteCommand,
    WriteResult,
)
from .models import (
    AdminJobRecord,
    AdminSession,
    AdminUser,
    AlertRecord,
    AuditEventFilter,
    DataTruth,
    DecisionAdviceRecord,
    FeedingCommandDraftRecord,
    FeedingDailyLedgerRecord,
    FeedingPlanRecord,
    FeedingReservationRecord,
    FeedingSafetyLockRecord,
    GatewayCredentialRecord,
    GatewayRecord,
    InspectionAttachmentRecord,
    InspectionRecord,
    ManagedUserRecord,
    MetricChangeRequestRecord,
    MetricDefinitionRecord,
    MetricVersionRecord,
    MfaChallenge,
    ObservationFactRecord,
    OrganizationRecord,
    Phase4EvidenceRecord,
    ProductionBatchRecord,
    SecurityAuditEvent,
    SensorCalibrationRecord,
    SensorRecord,
    SessionResolution,
    SessionState,
    StationRecord,
    TelemetryCorrectionRecord,
    UserStatus,
)
from .phase3_repository import Phase3QualityMixin
from .phase4_repository import Phase4AiFeedingMixin
from .phase5_repository import Phase5GovernanceMixin
from .phone_auth import is_sms_login_name


@runtime_checkable
class AdminRepository(Protocol):
    """Persistence interface used by the application layer.

    A PostgreSQL adapter should implement these operations transactionally and
    additionally rely on the Phase 0 RLS/RPC migrations.  This interface does
    not imply that those database controls already exist.
    """

    mode: str

    def create_user_with_role(self, *, actor_id, login_name, display_name, password_hash,
                              role, organization_ids, station_ids, reason, valid_until, command) -> object: ...

    def find_user_by_login(self, login_name: str) -> AdminUser | None: ...

    def get_user(self, user_id: str) -> AdminUser | None: ...

    def list_managed_users(self, *, actor_id: str) -> list[ManagedUserRecord]: ...

    def page_managed_users(
        self,
        *,
        actor_id: str,
        after_user_id: str | None,
        limit: int,
        organization_id: str | None,
        status: UserStatus | None,
    ) -> tuple[list[ManagedUserRecord], str | None]: ...

    def page_change_requests(
        self,
        *,
        actor_id: str,
        after_request_id: str | None,
        limit: int,
        status: object | None,
        organization_id: str | None,
        station_id: str | None,
    ) -> tuple[list[object], str | None]: ...

    def get_managed_user(self, user_id: str, *, actor_id: str) -> ManagedUserRecord | None: ...

    def list_role_catalog(self, *, actor_id: str) -> list[dict[str, object]]: ...

    def list_permission_catalog(self, *, actor_id: str) -> list[dict[str, object]]: ...

    def revoke_managed_user_sessions(
        self, user_id: str, *, actor_id: str, at: datetime, command: object
    ) -> object: ...

    def is_login_throttled(self, throttle_key: str, now: datetime) -> bool: ...

    def record_login_failure(
        self,
        throttle_key: str,
        now: datetime,
        *,
        window_seconds: int,
        threshold: int,
        lock_seconds: int,
    ) -> bool: ...

    def clear_login_failures(self, throttle_key: str) -> None: ...

    def save_mfa_challenge(self, challenge: MfaChallenge) -> None: ...

    def get_mfa_challenge(self, challenge_hash: str) -> MfaChallenge | None: ...

    def complete_mfa_challenge(
        self, challenge_hash: str, accepted_counter: int, now: datetime
    ) -> tuple[str, AdminUser | None]: ...

    def start_mfa_enrollment(
        self, *, actor_id: str, secret: str, at: datetime, command: object
    ) -> object: ...

    def confirm_mfa_enrollment(
        self,
        *,
        actor_id: str,
        accepted_counter: int,
        recovery_code_hashes: tuple[str, ...],
        at: datetime,
        command: object,
    ) -> object: ...

    def get_pending_mfa_secret(self, *, actor_id: str) -> str | None: ...

    def consume_recovery_code(
        self,
        challenge_hash: str,
        recovery_code_hash: str,
        session: AdminSession,
        now: datetime,
    ) -> tuple[str, AdminUser | None]: ...

    def record_mfa_failure(self, challenge_hash: str, now: datetime, *, max_attempts: int) -> str: ...

    def create_session(self, session: AdminSession) -> None: ...

    def resolve_session(self, hashed_token: str, now: datetime) -> SessionResolution: ...

    def touch_session(
        self, session_id: str, now: datetime, idle_expires_at: datetime
    ) -> AdminSession | None: ...

    def replace_session_csrf(self, session_id: str, csrf_hash: str, now: datetime) -> AdminSession | None: ...

    def rotate_session(self, old_token_hash: str, replacement: AdminSession, now: datetime) -> str: ...

    def revoke_session(self, hashed_token: str, now: datetime) -> bool: ...

    def revoke_user_sessions(self, user_id: str, now: datetime) -> int: ...

    def change_password(
        self, *, user_id: str, expected_password_hash: str, new_password_hash: str,
        at: datetime, audit_event: SecurityAuditEvent
    ) -> tuple[AdminUser, int]: ...

    def list_organizations(self) -> list[OrganizationRecord]: ...

    def get_organization(self, organization_id: str) -> OrganizationRecord | None: ...

    def list_stations(self) -> list[StationRecord]: ...

    def get_station(self, station_id: str) -> StationRecord | None: ...

    def record_security_event(self, event: SecurityAuditEvent) -> None: ...

    def list_audit_events(self) -> list[SecurityAuditEvent]: ...

    def page_audit_events(
        self, wanted: AuditEventFilter, *, limit: int, offset: int
    ) -> tuple[list[SecurityAuditEvent], int]: ...


class InMemoryAdminRepository(
    IamManagementMemoryMixin,
    Phase5GovernanceMixin,
    Phase4AiFeedingMixin,
    Phase3QualityMixin,
    Phase2MetadataMixin,
):
    """Thread-safe Phase 1–4 demo repository.

    It is intentionally named and labelled as a memory demo adapter.  It has
    no built-in user, password, TOTP secret, or session secret.  Tests and
    local harnesses must inject identities explicitly.
    """

    mode = "MEMORY_DEMO"

    def __init__(
        self,
        *,
        users: list[AdminUser] | tuple[AdminUser, ...] = (),
        organizations: list[OrganizationRecord] | tuple[OrganizationRecord, ...] = (),
        stations: list[StationRecord] | tuple[StationRecord, ...] = (),
        gateways: list[GatewayRecord] | tuple[GatewayRecord, ...] = (),
        sensors: list[SensorRecord] | tuple[SensorRecord, ...] = (),
        credentials: list[GatewayCredentialRecord] | tuple[GatewayCredentialRecord, ...] = (),
        calibrations: list[SensorCalibrationRecord] | tuple[SensorCalibrationRecord, ...] = (),
        metrics: list[MetricDefinitionRecord] | tuple[MetricDefinitionRecord, ...] = DEFAULT_METRICS,
        batches: list[ProductionBatchRecord] | tuple[ProductionBatchRecord, ...] = (),
        inspections: list[InspectionRecord] | tuple[InspectionRecord, ...] = (),
        attachments: list[InspectionAttachmentRecord] | tuple[InspectionAttachmentRecord, ...] = (),
        alerts: list[AlertRecord] | tuple[AlertRecord, ...] = (),
        evidence_registry: list[Phase4EvidenceRecord] | tuple[Phase4EvidenceRecord, ...] = (),
        feeding_policies: list[FeedingPolicy] | tuple[FeedingPolicy, ...] = (),
        advices: list[DecisionAdviceRecord] | tuple[DecisionAdviceRecord, ...] = (),
        feeding_plans: list[FeedingPlanRecord] | tuple[FeedingPlanRecord, ...] = (),
        feeding_ledgers: list[FeedingDailyLedgerRecord] | tuple[FeedingDailyLedgerRecord, ...] = (),
        feeding_reservations: list[FeedingReservationRecord] | tuple[FeedingReservationRecord, ...] = (),
        feeding_safety_locks: list[FeedingSafetyLockRecord] | tuple[FeedingSafetyLockRecord, ...] = (),
        feeding_commands: list[FeedingCommandDraftRecord] | tuple[FeedingCommandDraftRecord, ...] = (),
        observations: list[ObservationFactRecord] | tuple[ObservationFactRecord, ...] = (),
        telemetry_corrections: list[TelemetryCorrectionRecord] | tuple[TelemetryCorrectionRecord, ...] = (),
        metric_versions: list[MetricVersionRecord] | tuple[MetricVersionRecord, ...] = (),
        metric_change_requests: list[MetricChangeRequestRecord] | tuple[MetricChangeRequestRecord, ...] = (),
        admin_jobs: list[AdminJobRecord] | tuple[AdminJobRecord, ...] = (),
        audit_events: list[SecurityAuditEvent] | tuple[SecurityAuditEvent, ...] = (),
    ) -> None:
        self._lock = RLock()
        self._users = {user.user_id: user for user in users}
        self._login_index = {user.login_name.strip().casefold(): user.user_id for user in users}
        if len(self._users) != len(users) or len(self._login_index) != len(users):
            raise ValueError("admin users must have unique ids and login names")
        self._organizations = {item.organization_id: item for item in organizations}
        self._stations = {item.station_id: item for item in stations}
        if len(self._organizations) != len(organizations):
            raise ValueError("organizations must have unique ids")
        if len(self._stations) != len(stations):
            raise ValueError("stations must have unique ids")
        if any(station.organization_id not in self._organizations for station in self._stations.values()):
            raise ValueError("every station must reference a known organization")

        self._challenges: dict[str, MfaChallenge] = {}
        self._recovery_codes: dict[str, dict[str, tuple[datetime, datetime | None]]] = {}
        self._sessions: dict[str, AdminSession] = {}
        self._active_token_index: dict[str, str] = {}
        self._rotated_tokens: dict[str, str] = {}
        self._audit_events = list(audit_events)
        self._login_failures: dict[str, list[datetime]] = {}
        self._login_locked_until: dict[str, datetime] = {}
        self._init_phase2_metadata(
            gateways=gateways,
            sensors=sensors,
            credentials=credentials,
            calibrations=calibrations,
            metrics=metrics,
        )
        self._init_phase3_quality(
            batches=batches,
            inspections=inspections,
            attachments=attachments,
            alerts=alerts,
        )
        self._init_phase4_ai_feeding(
            evidence_registry=evidence_registry,
            feeding_policies=feeding_policies,
            advices=advices,
            feeding_plans=feeding_plans,
            feeding_ledgers=feeding_ledgers,
            feeding_reservations=feeding_reservations,
            feeding_safety_locks=feeding_safety_locks,
            feeding_commands=feeding_commands,
        )
        self._init_phase5_governance(
            observations=observations,
            telemetry_corrections=telemetry_corrections,
            metric_versions=metric_versions,
            metric_change_requests=metric_change_requests,
            admin_jobs=admin_jobs,
        )

    @classmethod
    def demo(
        cls,
        *,
        users: list[AdminUser] | tuple[AdminUser, ...] = (),
    ) -> InMemoryAdminRepository:
        truth_label = "测试数据（非现场传感器事实）"
        organization = OrganizationRecord(
            organization_id="demo-org-wuhan",
            name="华海演示组织",
            status="ACTIVE",
            data_truth=DataTruth.TEST_ONLY,
            source_type="TEST_GENERATOR",
            truth_label=truth_label,
            field_telemetry_verified=False,
        )
        station = StationRecord(
            station_id="aquaculture_station_01",
            organization_id=organization.organization_id,
            station_code="aquaculture_station_01",
            name="武汉水产养殖基地",
            status="ACTIVE",
            source_type="TEST_GENERATOR",
            data_truth=DataTruth.TEST_ONLY,
            truth_label=truth_label,
            field_telemetry_verified=False,
            gateway_count=1,
            sensor_count=12,
            batch_count=1,
        )
        return cls(users=users, organizations=[organization], stations=[station])

    def find_user_by_login(self, login_name: str) -> AdminUser | None:
        with self._lock:
            user_id = self._login_index.get(login_name.strip().casefold())
            return self._users.get(user_id) if user_id is not None else None

    def get_user(self, user_id: str) -> AdminUser | None:
        with self._lock:
            return self._users.get(user_id)

    def is_login_throttled(self, throttle_key: str, now: datetime) -> bool:
        with self._lock:
            locked_until = self._login_locked_until.get(throttle_key)
            if locked_until is None:
                return False
            if locked_until <= now:
                self._login_locked_until.pop(throttle_key, None)
                self._login_failures.pop(throttle_key, None)
                return False
            return True

    def record_login_failure(
        self,
        throttle_key: str,
        now: datetime,
        *,
        window_seconds: int,
        threshold: int,
        lock_seconds: int,
    ) -> bool:
        with self._lock:
            cutoff = now.timestamp() - window_seconds
            attempts = [
                occurred_at
                for occurred_at in self._login_failures.get(throttle_key, [])
                if occurred_at.timestamp() >= cutoff
            ]
            attempts.append(now)
            self._login_failures[throttle_key] = attempts
            if len(attempts) < threshold:
                return False
            self._login_locked_until[throttle_key] = datetime.fromtimestamp(
                now.timestamp() + lock_seconds, tz=now.tzinfo
            )
            return True

    def clear_login_failures(self, throttle_key: str) -> None:
        with self._lock:
            self._login_failures.pop(throttle_key, None)
            self._login_locked_until.pop(throttle_key, None)

    def save_mfa_challenge(self, challenge: MfaChallenge) -> None:
        with self._lock:
            self._challenges[challenge.challenge_hash] = challenge

    def get_mfa_challenge(self, challenge_hash: str) -> MfaChallenge | None:
        with self._lock:
            return self._challenges.get(challenge_hash)

    def complete_mfa_challenge(
        self, challenge_hash: str, accepted_counter: int, now: datetime
    ) -> tuple[str, AdminUser | None]:
        with self._lock:
            challenge = self._challenges.get(challenge_hash)
            if challenge is None or challenge.consumed_at is not None or challenge.expires_at <= now:
                return "INVALID", None
            user = self._users.get(challenge.user_id)
            if user is None or user.status is not UserStatus.ACTIVE:
                return "INVALID", None
            if accepted_counter <= user.last_accepted_totp_counter:
                return "REPLAYED", user
            updated = replace(user, last_accepted_totp_counter=accepted_counter)
            self._users[user.user_id] = updated
            self._challenges[challenge_hash] = replace(challenge, consumed_at=now)
            return "ACCEPTED", updated

    def start_mfa_enrollment(
        self,
        *,
        actor_id: str,
        secret: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> ManagedUserRecord:
            user = self._users.get(actor_id)
            if user is None or user.status is not UserStatus.ACTIVE:
                raise MetadataRepositoryError(403, "ROLE_FORBIDDEN", "The user is not active.")
            if user.mfa_enabled:
                raise MetadataRepositoryError(409, "MFA_ENROLLMENT_EXISTS", "MFA enrollment exists.")
            updated = replace(user, totp_secret=secret)
            self._users[actor_id] = updated
            return managed_user(updated)

        return self._write(command, operation)

    def get_pending_mfa_secret(self, *, actor_id: str) -> str | None:
        with self._lock:
            user = self._users.get(actor_id)
            if user is None or user.mfa_enabled:
                return None
            return user.totp_secret

    def confirm_mfa_enrollment(
        self,
        *,
        actor_id: str,
        accepted_counter: int,
        recovery_code_hashes: tuple[str, ...],
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> ManagedUserRecord:
            user = self._users.get(actor_id)
            if user is None or user.status is not UserStatus.ACTIVE or user.totp_secret is None:
                raise MetadataRepositoryError(409, "MFA_ENROLLMENT_NOT_PENDING", "No enrollment is pending.")
            if user.mfa_enabled:
                raise MetadataRepositoryError(409, "MFA_ENROLLMENT_EXISTS", "MFA is already enrolled.")
            updated = replace(
                user,
                mfa_enabled=True,
                last_accepted_totp_counter=accepted_counter,
                version=user.version + 1,
            )
            self._users[actor_id] = updated
            self._recovery_codes[actor_id] = {
                value: (at + timedelta(days=90), None) for value in recovery_code_hashes
            }
            self.revoke_user_sessions(actor_id, at)
            return managed_user(updated)

        return self._write(command, operation)

    def consume_recovery_code(
        self,
        challenge_hash: str,
        recovery_code_hash: str,
        session: AdminSession,
        now: datetime,
    ) -> tuple[str, AdminUser | None]:
        with self._lock:
            challenge = self._challenges.get(challenge_hash)
            if challenge is None or challenge.consumed_at is not None or challenge.expires_at <= now:
                return "INVALID", None
            user = self._users.get(challenge.user_id)
            if user is None or user.status is not UserStatus.ACTIVE or not user.mfa_enabled:
                return "INVALID", None
            matched_hash = next(
                (
                    stored_hash
                    for stored_hash in self._recovery_codes.get(user.user_id, {})
                    if hmac.compare_digest(stored_hash, recovery_code_hash)
                ),
                None,
            )
            if matched_hash is None:
                return "INVALID", None
            expires_at, used_at = self._recovery_codes[user.user_id][matched_hash]
            if used_at is not None or expires_at <= now:
                return "INVALID", None
            if session.user_id != user.user_id or not session.mfa_assurance:
                return "INVALID", None
            self.create_session(session)
            self._recovery_codes[user.user_id][matched_hash] = (expires_at, now)
            self._challenges[challenge_hash] = replace(challenge, consumed_at=now)
            return "ACCEPTED", user

    def record_mfa_failure(self, challenge_hash: str, now: datetime, *, max_attempts: int) -> str:
        with self._lock:
            challenge = self._challenges.get(challenge_hash)
            if challenge is None or challenge.consumed_at is not None or challenge.expires_at <= now:
                return "INVALID"
            failed_attempts = challenge.failed_attempts + 1
            locked = failed_attempts >= max_attempts
            self._challenges[challenge_hash] = replace(
                challenge,
                failed_attempts=failed_attempts,
                consumed_at=now if locked else None,
            )
            return "LOCKED" if locked else "RETRY"

    def create_session(self, session: AdminSession) -> None:
        with self._lock:
            if session.session_id in self._sessions:
                raise ValueError("duplicate session id")
            if session.token_hash in self._active_token_index:
                raise ValueError("duplicate session token hash")
            self._sessions[session.session_id] = session
            self._active_token_index[session.token_hash] = session.session_id

    def _revoke_family_locked(self, family_id: str, now: datetime, *, reuse: bool) -> None:
        for session_id, session in tuple(self._sessions.items()):
            if session.family_id != family_id:
                continue
            self._sessions[session_id] = replace(
                session,
                revoked_at=session.revoked_at or now,
                reuse_detected_at=now if reuse else session.reuse_detected_at,
            )

    def resolve_session(self, hashed_token: str, now: datetime) -> SessionResolution:
        with self._lock:
            reused_family = self._rotated_tokens.get(hashed_token)
            if reused_family is not None:
                self._revoke_family_locked(reused_family, now, reuse=True)
                return SessionResolution(SessionState.REUSED)

            session_id = self._active_token_index.get(hashed_token)
            if session_id is None:
                return SessionResolution(SessionState.UNKNOWN)
            session = self._sessions[session_id]
            if session.revoked_at is not None:
                return SessionResolution(SessionState.REVOKED, session=session)
            if session.idle_expires_at <= now or session.absolute_expires_at <= now:
                self._sessions[session_id] = replace(session, revoked_at=now)
                return SessionResolution(SessionState.EXPIRED, session=session)
            user = self._users.get(session.user_id)
            if user is None or user.status is not UserStatus.ACTIVE:
                self._revoke_family_locked(session.family_id, now, reuse=False)
                return SessionResolution(SessionState.REVOKED, session=session)
            if user.version != session.user_version:
                self._revoke_family_locked(session.family_id, now, reuse=False)
                return SessionResolution(SessionState.REVOKED, session=session)
            return SessionResolution(
                SessionState.ACTIVE,
                session=session,
                user=effective_user(user, now),
            )

    def touch_session(self, session_id: str, now: datetime, idle_expires_at: datetime) -> AdminSession | None:
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None or session.revoked_at is not None:
                return None
            bounded_idle_expiry = min(idle_expires_at, session.absolute_expires_at)
            updated = replace(
                session,
                last_seen_at=max(session.last_seen_at, now),
                idle_expires_at=max(session.idle_expires_at, bounded_idle_expiry),
            )
            self._sessions[session_id] = updated
            return updated

    def replace_session_csrf(self, session_id: str, csrf_hash: str, now: datetime) -> AdminSession | None:
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None or session.revoked_at is not None or session.absolute_expires_at <= now:
                return None
            updated = replace(session, csrf_hash=csrf_hash, last_seen_at=max(session.last_seen_at, now))
            self._sessions[session_id] = updated
            return updated

    def rotate_session(self, old_token_hash: str, replacement: AdminSession, now: datetime) -> str:
        with self._lock:
            reused_family = self._rotated_tokens.get(old_token_hash)
            if reused_family is not None:
                self._revoke_family_locked(reused_family, now, reuse=True)
                return "REUSED"
            session_id = self._active_token_index.get(old_token_hash)
            if session_id is None:
                return "CONFLICT"
            current = self._sessions[session_id]
            if current.revoked_at is not None or replacement.session_id != session_id:
                return "CONFLICT"
            if replacement.family_id != current.family_id:
                return "CONFLICT"
            del self._active_token_index[old_token_hash]
            self._rotated_tokens[old_token_hash] = current.family_id
            self._active_token_index[replacement.token_hash] = session_id
            self._sessions[session_id] = replace(
                replacement,
                last_seen_at=max(current.last_seen_at, replacement.last_seen_at),
                idle_expires_at=max(
                    current.idle_expires_at,
                    min(replacement.idle_expires_at, current.absolute_expires_at),
                ),
            )
            return "ROTATED"

    def revoke_session(self, hashed_token: str, now: datetime) -> bool:
        with self._lock:
            reused_family = self._rotated_tokens.get(hashed_token)
            if reused_family is not None:
                self._revoke_family_locked(reused_family, now, reuse=False)
                return True
            session_id = self._active_token_index.get(hashed_token)
            if session_id is None:
                return False
            session = self._sessions[session_id]
            self._sessions[session_id] = replace(session, revoked_at=session.revoked_at or now)
            return True

    def revoke_user_sessions(self, user_id: str, now: datetime) -> int:
        with self._lock:
            affected = 0
            for session_id, session in tuple(self._sessions.items()):
                if session.user_id != user_id or session.revoked_at is not None:
                    continue
                self._sessions[session_id] = replace(session, revoked_at=now)
                affected += 1
            return affected

    def change_password(
        self, *, user_id: str, expected_password_hash: str, new_password_hash: str,
        at: datetime, audit_event: SecurityAuditEvent
    ) -> tuple[AdminUser, int]:
        with self._lock:
            user = self._users.get(user_id)
            if user is None or user.status is not UserStatus.ACTIVE:
                raise MetadataRepositoryError(
                    403, "AUTH_PASSWORD_CHANGE_FORBIDDEN", "Password change is unavailable."
                )
            if not hmac.compare_digest(user.password_hash, expected_password_hash):
                raise MetadataRepositoryError(
                    409, "AUTH_PASSWORD_CHANGED", "The password changed; sign in again."
                )
            updated = replace(
                user,
                password_hash=new_password_hash,
                version=user.version + 1,
            )
            self._users[user_id] = updated
            revoked = self.revoke_user_sessions(user_id, at)
            self._audit_events.append(audit_event)
            return updated, revoked

    def set_own_password_without_old(
        self, *, user_id: str, new_password_hash: str, at: datetime, audit_event: SecurityAuditEvent,
        keep_session_id: str | None = None,
    ) -> int:
        """短信账号（登录名恰为 sms_<64 位十六进制>）本人设置登录密码，不需要旧密码；
        本次登录（keep_session_id）保留并跟上账号新版本，其他会话全部失效。"""
        with self._lock:
            user = self._users.get(user_id)
            if user is None or user.status is not UserStatus.ACTIVE or not is_sms_login_name(user.login_name):
                raise MetadataRepositoryError(
                    403, "AUTH_PASSWORD_SET_FORBIDDEN", "Password set is unavailable."
                )
            self._users[user_id] = replace(user, password_hash=new_password_hash, version=user.version + 1)
            revoked = 0
            for session_id, session in tuple(self._sessions.items()):
                if session.user_id != user_id or session.revoked_at is not None:
                    continue
                if session_id == keep_session_id:
                    self._sessions[session_id] = replace(session, user_version=user.version + 1)
                else:
                    self._sessions[session_id] = replace(session, revoked_at=at)
                    revoked += 1
            self._audit_events.append(audit_event)
            return revoked

    def list_organizations(self) -> list[OrganizationRecord]:
        with self._lock:
            return sorted(self._organizations.values(), key=lambda item: item.organization_id)

    def get_organization(self, organization_id: str) -> OrganizationRecord | None:
        with self._lock:
            return self._organizations.get(organization_id)

    def list_stations(self) -> list[StationRecord]:
        with self._lock:
            return sorted(self._stations.values(), key=lambda item: item.station_id)

    def get_station(self, station_id: str) -> StationRecord | None:
        with self._lock:
            return self._station_locked(station_id)

    def record_security_event(self, event: SecurityAuditEvent) -> None:
        with self._lock:
            self._audit_events.append(event)

    def list_audit_events(self) -> list[SecurityAuditEvent]:
        with self._lock:
            return sorted(
                self._audit_events,
                key=lambda event: (event.occurred_at, event.event_id),
                reverse=True,
            )

    def page_audit_events(
        self, wanted: AuditEventFilter, *, limit: int, offset: int
    ) -> tuple[list[SecurityAuditEvent], int]:
        return wanted.page(self.list_audit_events(), limit, offset)


__all__ = ["AdminRepository", "InMemoryAdminRepository"]
