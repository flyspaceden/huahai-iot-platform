"""PostgreSQL adapter for the Phase 1 IAM management completion migration."""

from __future__ import annotations

import hashlib
from datetime import datetime

from .metadata_repository import WriteCommand, WriteResult
from .models import (
    AdminSession,
    ChangeRequestRecord,
    ChangeRequestStatus,
    ManagedUserRecord,
    SystemRole,
    UserStatus,
)

_EXPECTED_IAM_CHECKSUM = hashlib.sha256(b"009_admin_iam_management:v2:2026-09-03-mfa-lifecycle").hexdigest()
_EXPECTED_MFA_LIFECYCLE_CHECKSUM = hashlib.sha256(b"011_admin_mfa_lifecycle:v1:2026-09-03").hexdigest()


class PostgresIamManagementMixin:
    @staticmethod
    def _managed_user(value: dict[str, object]) -> ManagedUserRecord:
        return ManagedUserRecord(
            user_id=str(value["user_id"]),
            login_name=str(value["login_name"]),
            display_name=str(value["display_name"]),
            status=UserStatus(str(value["status"])),
            mfa_status=str(value["mfa_status"]),
            roles=frozenset(SystemRole(item) for item in value.get("roles", [])),
            organization_scopes=frozenset(str(item) for item in value.get("organization_scopes", [])),
            station_scopes=frozenset(str(item) for item in value.get("station_scopes", [])),
            version=int(value["version"]),
        )

    def validate_contract(self) -> dict[str, object]:
        contract = super().validate_contract()
        iam_contract = self._rpc("SELECT admin_rpc.iam_management_contract_status()")
        if (
            not isinstance(iam_contract, dict)
            or iam_contract.get("iam_management_status") != "APPLIED"
            or iam_contract.get("iam_management_checksum") != _EXPECTED_IAM_CHECKSUM
            or iam_contract.get("fixed_roles_only") is not True
            or iam_contract.get("mfa_enrollment") is not True
            or iam_contract.get("mfa_recovery") is not True
            or iam_contract.get("maximum_page_size") != 200
            or iam_contract.get("login_direct_table_access") is not False
            or iam_contract.get("public_iam_execute") is not False
        ):
            raise RuntimeError("POSTGRES_ADMIN_IAM_MANAGEMENT_CONTRACT_INVALID")
        lifecycle = self._rpc("SELECT admin_rpc.mfa_lifecycle_contract_status()")
        if (
            not isinstance(lifecycle, dict)
            or lifecycle.get("mfa_lifecycle_status") != "APPLIED"
            or lifecycle.get("mfa_lifecycle_checksum") != _EXPECTED_MFA_LIFECYCLE_CHECKSUM
            or lifecycle.get("iam_management_checksum") != _EXPECTED_IAM_CHECKSUM
            or lifecycle.get("operations_status") != "APPLIED"
            or lifecycle.get("pending_owner") != "huahai_admin_data_rpc_owner"
            or lifecycle.get("public_mfa_execute") is not False
            or lifecycle.get("mfa_action_mapping") is not True
            or lifecycle.get("system_action_mapping") is not True
            or lifecycle.get("business_candidate_policy") is not True
            or lifecycle.get("recovery_session_atomic") is not True
            or lifecycle.get("mfa_reset") is not False
        ):
            raise RuntimeError("POSTGRES_ADMIN_MFA_LIFECYCLE_CONTRACT_INVALID")
        return {**contract, **iam_contract, **lifecycle}

    def list_managed_users(self, *, actor_id: str) -> list[ManagedUserRecord]:
        values, _next = self.page_managed_users(
            actor_id=actor_id,
            after_user_id=None,
            limit=200,
            organization_id=None,
            status=None,
        )
        return values

    def start_mfa_enrollment(
        self,
        *,
        actor_id: str,
        secret: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        encrypt = getattr(self._totp_decryptor, "encrypt", None)
        if encrypt is None:
            raise RuntimeError("TOTP_ENCRYPTOR_NOT_CONFIGURED")
        ciphertext, key_version = encrypt(secret)
        value = self._protected_rpc(
            "iam.mfa.enroll",
            "SELECT admin_rpc.start_mfa_enrollment(%s,%s,%s,%s,%s)",
            (actor_id, ciphertext, key_version, at, self._command(command)),
            write=True,
        )
        return self._write_result(value, self._managed_user)

    def confirm_mfa_enrollment(
        self,
        *,
        actor_id: str,
        accepted_counter: int,
        recovery_code_hashes: tuple[str, ...],
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        value = self._protected_rpc(
            "iam.mfa.enroll",
            "SELECT admin_rpc.confirm_mfa_enrollment(%s,%s,%s,%s,%s)",
            (actor_id, accepted_counter, list(recovery_code_hashes), at, self._command(command)),
            write=True,
        )
        return self._write_result(value, self._managed_user)

    def get_pending_mfa_secret(self, *, actor_id: str) -> str | None:
        if self._totp_decryptor is None:
            raise RuntimeError("TOTP_DECRYPTOR_NOT_CONFIGURED")
        envelope = self._protected_rpc(
            "iam.mfa.enroll",
            "SELECT admin_rpc.get_pending_mfa_envelope(%s)",
            (actor_id,),
        )
        if not isinstance(envelope, dict):
            return None
        return self._totp_decryptor(
            bytes.fromhex(str(envelope["ciphertext_hex"])), str(envelope["key_version"])
        )

    def consume_recovery_code(
        self,
        challenge_hash: str,
        recovery_code_hash: str,
        session: AdminSession,
        now: datetime,
    ):
        value = self._rpc(
            "SELECT admin_rpc.consume_recovery_code(%s,%s,%s,%s)",
            (challenge_hash, recovery_code_hash, self._command(session), now),
        )
        if not isinstance(value, dict):
            return "INVALID", None
        return str(value.get("result", "INVALID")), self._user(value.get("user"))

    def page_managed_users(
        self,
        *,
        actor_id: str,
        after_user_id: str | None,
        limit: int,
        organization_id: str | None,
        status: UserStatus | None,
    ) -> tuple[list[ManagedUserRecord], str | None]:
        value = self._protected_rpc(
            "iam.user.read",
            "SELECT admin_rpc.page_admin_users(%s,%s,%s,%s)",
            (after_user_id, limit, organization_id, status.value if status else None),
            organization_id=organization_id,
        )
        if not isinstance(value, dict) or not isinstance(value.get("items"), list):
            raise RuntimeError("POSTGRES_ADMIN_RPC_RESPONSE_INVALID")
        return (
            [self._managed_user(item) for item in value["items"]],
            str(value["next_cursor"]) if value.get("next_cursor") else None,
        )

    def page_change_requests(
        self,
        *,
        actor_id: str,
        after_request_id: str | None,
        limit: int,
        status: ChangeRequestStatus | None,
        organization_id: str | None,
        station_id: str | None,
    ) -> tuple[list[ChangeRequestRecord], str | None]:
        value = self._protected_rpc(
            "change_request.read",
            "SELECT admin_rpc.page_change_requests(%s,%s,%s,%s,%s)",
            (
                after_request_id,
                limit,
                status.value if status else None,
                organization_id,
                station_id,
            ),
            organization_id=organization_id,
            station_id=station_id,
        )
        if not isinstance(value, dict) or not isinstance(value.get("items"), list):
            raise RuntimeError("POSTGRES_ADMIN_RPC_RESPONSE_INVALID")
        return (
            [self._change_request(item) for item in value["items"]],
            str(value["next_cursor"]) if value.get("next_cursor") else None,
        )

    def get_managed_user(self, user_id: str, *, actor_id: str) -> ManagedUserRecord | None:
        value = self._protected_rpc("iam.user.read", "SELECT admin_rpc.get_managed_user(%s)", (user_id,))
        return self._managed_user(value) if isinstance(value, dict) else None

    def list_role_catalog(self, *, actor_id: str) -> list[dict[str, object]]:
        return list(self._protected_rpc("iam.role.read", "SELECT admin_rpc.list_fixed_roles()"))

    def list_permission_catalog(self, *, actor_id: str) -> list[dict[str, object]]:
        return list(self._protected_rpc("iam.role.read", "SELECT admin_rpc.list_permissions()"))

    def create_managed_user(
        self,
        *,
        actor_id: str,
        login_name: str,
        display_name: str,
        password_hash: str,
        organization_ids: frozenset[str],
        station_ids: frozenset[str],
        command: WriteCommand,
    ) -> WriteResult:
        value = self._protected_rpc(
            "iam.user.create",
            "SELECT admin_rpc.create_admin_user(%s,%s,%s,%s,%s,%s)",
            (
                login_name,
                display_name,
                password_hash,
                sorted(organization_ids),
                sorted(station_ids),
                self._command(command),
            ),
            write=True,
        )
        return self._write_result(value, self._managed_user)

    def create_user_with_role(self, *, actor_id, login_name, display_name, password_hash,
                              role, organization_ids, station_ids, reason, valid_until, command):
        value = self._protected_rpc(
            "iam.user.create",
            "WITH role_authorization AS MATERIALIZED ("
            "SELECT iam.authorize_request(%s,'iam.role.assign',NULL,NULL)) "
            "SELECT admin_rpc.onboard_admin_user(%s,%s,%s,%s,%s,%s,%s,%s,%s) "
            "FROM role_authorization",
            (self._current_token_hash.get(), login_name, display_name, password_hash, role.value,
             sorted(organization_ids), sorted(station_ids), reason, valid_until, self._command(command)),
            write=True,
        )
        return self._write_result(value, lambda result: result)

    def update_managed_user(
        self,
        user_id: str,
        *,
        actor_id: str,
        expected_version: int,
        display_name: str | None,
        target_status: UserStatus | None,
        command: WriteCommand,
    ) -> WriteResult:
        value = self._protected_rpc(
            "iam.user.update",
            "SELECT admin_rpc.update_admin_user(%s,%s,%s,%s,%s)",
            (
                user_id,
                expected_version,
                display_name,
                target_status.value if target_status else None,
                self._command(command),
            ),
            write=True,
        )
        return self._write_result(value, self._managed_user)

    def revoke_managed_user_sessions(
        self, user_id: str, *, actor_id: str, at: datetime, command: WriteCommand
    ) -> WriteResult:
        value = self._protected_rpc(
            "iam.user.update",
            "SELECT admin_rpc.revoke_managed_user_sessions(%s,%s,%s)",
            (user_id, at, self._command(command)),
            write=True,
        )
        if not isinstance(value, dict) or "value" not in value:
            raise RuntimeError("POSTGRES_ADMIN_RPC_RESPONSE_INVALID")
        return WriteResult(int(value["value"]), replayed=bool(value.get("replayed")))

    def create_user_access_change_request(self, user_id, *, actor_id, operation, role,
            organization_ids, station_ids, valid_until, reason, base_version, expires_at, command):
        value = self._protected_rpc('iam.role.assign',
            'SELECT admin_rpc.create_user_access_change_request(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
            (user_id, operation, role.value if role else None, sorted(organization_ids), sorted(station_ids),
             valid_until, reason, base_version, expires_at, self._command(command)), write=True)
        return self._write_result(value, self._change_request)

    def create_user_role_change_request(
        self,
        user_id: str,
        *,
        actor_id: str,
        role: SystemRole,
        organization_ids: frozenset[str],
        station_ids: frozenset[str],
        valid_until: datetime | None,
        reason: str,
        base_version: int,
        expires_at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        value = self._protected_rpc(
            "iam.role.assign",
            "SELECT admin_rpc.create_user_role_change_request(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                user_id,
                role.value,
                sorted(organization_ids),
                sorted(station_ids),
                valid_until,
                reason,
                base_version,
                expires_at,
                self._command(command),
            ),
            write=True,
        )
        return self._write_result(value, self._change_request)

    def submit_user_role_change_request(
        self, request_id: str, *, actor_id: str, at: datetime, command: WriteCommand
    ) -> WriteResult:
        value = self._protected_rpc(
            "iam.role.assign",
            "SELECT admin_rpc.submit_user_role_change_request(%s,%s,%s,%s)",
            (request_id, actor_id, at, self._command(command)),
            write=True,
        )
        return self._write_result(value, self._change_request)

    def review_user_role_change_request(
        self,
        request_id: str,
        *,
        reviewer_id: str,
        decision: str,
        supplied_payload_hash: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        value = self._protected_rpc(
            "iam.role.assign",
            "SELECT admin_rpc.review_user_role_change_request(%s,%s,%s,%s,%s,%s)",
            (
                request_id,
                reviewer_id,
                decision,
                supplied_payload_hash,
                at,
                self._command(command),
            ),
            write=True,
        )
        return self._write_result(value, self._change_request)

    def apply_user_role_change_request(
        self,
        request_id: str,
        *,
        actor_id: str,
        supplied_payload_hash: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        value = self._protected_rpc(
            "iam.role.assign",
            "SELECT admin_rpc.apply_user_role_change_request(%s,%s,%s,%s,%s)",
            (request_id, actor_id, supplied_payload_hash, at, self._command(command)),
            write=True,
        )
        if not isinstance(value, dict) or not isinstance(value.get("value"), dict):
            raise RuntimeError("POSTGRES_ADMIN_RPC_RESPONSE_INVALID")
        result = value["value"]
        return WriteResult(
            (
                self._change_request(dict(result["change_request"])),
                self._managed_user(dict(result["user"])),
            ),
            replayed=bool(value.get("replayed")),
        )


__all__ = ["PostgresIamManagementMixin"]
