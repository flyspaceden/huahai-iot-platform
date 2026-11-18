"""Phase 1 IAM management operations for the memory and PostgreSQL adapters."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta
from uuid import uuid4

from .metadata_repository import MetadataRepositoryError, WriteCommand, WriteResult
from .models import (
    ROLE_DESCRIPTIONS,
    SYSTEM_ROLES,
    AdminUser,
    ChangeRequestRecord,
    ChangeRequestReview,
    ChangeRequestStatus,
    ManagedUserRecord,
    MFA_REQUIRED_ROLES,
    SystemRole,
    UserStatus,
)
from .security import canonical_json_hash


def managed_user(user: AdminUser) -> ManagedUserRecord:
    return ManagedUserRecord(
        user_id=user.user_id,
        login_name=user.login_name,
        display_name=user.display_name,
        status=user.status,
        mfa_status="ENROLLED" if user.mfa_enabled else "NOT_ENROLLED",
        roles=user.roles,
        organization_scopes=user.organization_scopes,
        station_scopes=user.station_scopes,
        version=user.version,
    )


def effective_user(user: AdminUser, at: datetime) -> AdminUser:
    role_expiry = dict(user.role_valid_until)
    organization_expiry = dict(user.organization_scope_valid_until)
    station_expiry = dict(user.station_scope_valid_until)
    return replace(
        user,
        roles=frozenset(role for role in user.roles if role not in role_expiry or role_expiry[role] > at),
        organization_scopes=frozenset(
            scope
            for scope in user.organization_scopes
            if scope not in organization_expiry or organization_expiry[scope] > at
        ),
        station_scopes=frozenset(
            scope
            for scope in user.station_scopes
            if scope not in station_expiry or station_expiry[scope] > at
        ),
        station_scope_restricted=user.has_station_scope_limit,
    )


def role_catalog() -> list[dict[str, object]]:
    return [
        {
            "role_code": role.value,
            "name": ROLE_DESCRIPTIONS[role][0],
            "permissions": sorted(set(ROLE_DESCRIPTIONS[role][1])),
            "is_system": True,
            "mutable": False,
        }
        for role in SYSTEM_ROLES
    ]


def permission_catalog() -> list[dict[str, object]]:
    codes = sorted({code for _name, codes in ROLE_DESCRIPTIONS.values() for code in codes})
    return [{"permission_code": code, "mutable": False} for code in codes]


class IamManagementMemoryMixin:
    """Minimal complete IAM management slice for local interaction tests."""

    def _named_admin_direct(self, actor_id: str, at: datetime) -> bool:
        actor = self._users.get(actor_id)
        return bool(actor and actor.login_name.casefold() == "admin"
                    and actor.status is UserStatus.ACTIVE and actor.mfa_enabled and actor.totp_secret
                    and SystemRole.PLATFORM_SUPER_ADMIN in effective_user(actor, at).roles)

    def _complete_named_admin_role(self, item: ChangeRequestRecord, at: datetime, command: WriteCommand):
        if not self._named_admin_direct(item.created_by, at):
            raise MetadataRepositoryError(403, "ROLE_FORBIDDEN", "Direct assignment is unavailable.")
        def step(name):
            return replace(command, route_key=command.route_key + "." + name, idempotency_key_hash=None)
        self.submit_user_role_change_request(item.request_id, actor_id=item.created_by, at=at, command=step("submit"))
        self.review_user_role_change_request(item.request_id, reviewer_id=item.created_by, decision="APPROVE",
                                            supplied_payload_hash=item.payload_hash, at=at, command=step("review"))
        return self.apply_user_role_change_request(item.request_id, actor_id=item.created_by,
                                                  supplied_payload_hash=item.payload_hash, at=at, command=step("apply"))

    def create_user_with_role(self, *, actor_id, login_name, display_name, password_hash,
                              role, organization_ids, station_ids, reason, valid_until, command):
        def operation():
            state = deepcopy((self._users, self._login_index, self._change_requests,
                              self._idempotency, self._audit_events))
            try:
                if not organization_ids or not station_ids:
                    raise MetadataRepositoryError(422, "USER_SCOPE_INVALID", "Explicit scopes are required.")
                if role in MFA_REQUIRED_ROLES or role is SystemRole.AUDITOR:
                    raise MetadataRepositoryError(409, "USER_MFA_REQUIRED", "Use verified phone onboarding.")
                account = self.create_managed_user(actor_id=actor_id, login_name=login_name,
                    display_name=display_name, password_hash=password_hash,
                    organization_ids=frozenset(), station_ids=frozenset(),
                    command=replace(command, route_key=command.route_key + ".account")).value
                assignment = self.create_user_role_change_request(account.user_id, actor_id=actor_id,
                    role=role, organization_ids=organization_ids, station_ids=station_ids,
                    valid_until=valid_until, reason=reason, base_version=account.version,
                    expires_at=command.audit_event.occurred_at + timedelta(hours=1),
                    command=replace(command, route_key="iam.role.assign|onboard:" + account.user_id)).value
                if assignment.status is ChangeRequestStatus.APPLIED:
                    current = self._users[account.user_id]
                    self._users[account.user_id] = replace(current, status=UserStatus.ACTIVE, version=current.version + 1)
                from .api import _managed_user_json
                from .phase2 import _change_request_json
                return {"user": _managed_user_json(managed_user(self._users[account.user_id])),
                        "role_assignment": _change_request_json(assignment)}
            except Exception:
                (self._users, self._login_index, self._change_requests,
                 self._idempotency, self._audit_events) = state
                raise
        return self._write(command, operation)

    @staticmethod
    def _user_snapshot(user: AdminUser) -> dict[str, object]:
        return {
            "user_id": user.user_id,
            "login_name": user.login_name,
            "display_name": user.display_name,
            "status": user.status.value,
            "mfa_status": "ENROLLED" if user.mfa_enabled else "NOT_ENROLLED",
            "roles": sorted(role.value for role in user.roles),
            "organization_scopes": sorted(user.organization_scopes),
            "station_scopes": sorted(user.station_scopes),
            "version": user.version,
        }

    @staticmethod
    def _can_manage(actor: AdminUser, target: AdminUser) -> bool:
        if SystemRole.PLATFORM_SUPER_ADMIN in actor.roles:
            return True
        return (
            SystemRole.ORG_ADMIN in actor.roles
            and len(actor.organization_scopes) == 1
            and len(target.organization_scopes) == 1
            and target.organization_scopes <= actor.organization_scopes
            and not target.roles & {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.AUDITOR}
            and (
                not actor.has_station_scope_limit
                or (bool(target.station_scopes) and target.station_scopes <= actor.station_scopes)
            )
        )

    @staticmethod
    def _can_delegate(actor: AdminUser, role: SystemRole, organization_ids: frozenset[str]) -> bool:
        if SystemRole.PLATFORM_SUPER_ADMIN in actor.roles:
            return True
        return (
            SystemRole.ORG_ADMIN in actor.roles
            and role in {SystemRole.VIEWER, SystemRole.STATION_OPERATOR}
            and len(actor.organization_scopes) == 1
            and len(organization_ids) == 1
            and organization_ids <= actor.organization_scopes
        )

    def _require_actor(self, actor_id: str, at: datetime | None = None) -> AdminUser:
        actor = self._users.get(actor_id)
        if actor is None or actor.status is not UserStatus.ACTIVE:
            raise MetadataRepositoryError(403, "ROLE_FORBIDDEN", "The actor is no longer eligible.")
        return effective_user(actor, at) if at is not None else actor

    @staticmethod
    def _authority_covers(
        actor: AdminUser,
        role: SystemRole,
        organization_ids: frozenset[str],
        station_ids: frozenset[str],
        valid_until: datetime | None,
        at: datetime,
    ) -> bool:
        effective = effective_user(actor, at)
        if not IamManagementMemoryMixin._can_delegate(effective, role, organization_ids):
            return False
        controlling_role = (
            SystemRole.PLATFORM_SUPER_ADMIN
            if SystemRole.PLATFORM_SUPER_ADMIN in effective.roles
            else SystemRole.ORG_ADMIN
        )
        bounds: list[datetime] = []
        role_expiry = dict(actor.role_valid_until)
        if controlling_role in role_expiry:
            bounds.append(role_expiry[controlling_role])
        if controlling_role is SystemRole.ORG_ADMIN:
            organization_expiry = dict(actor.organization_scope_valid_until)
            bounds.extend(
                organization_expiry[value] for value in organization_ids if value in organization_expiry
            )
            if effective.has_station_scope_limit:
                if not station_ids or not station_ids <= effective.station_scopes:
                    return False
                station_expiry = dict(actor.station_scope_valid_until)
                bounds.extend(station_expiry[value] for value in station_ids if value in station_expiry)
        return not bounds or (valid_until is not None and valid_until <= min(bounds))

    def list_managed_users(self, *, actor_id: str) -> list[ManagedUserRecord]:
        with self._lock:
            actor = self._require_actor(actor_id)
            values = [user for user in self._users.values() if self._can_manage(actor, user)]
            return [managed_user(user) for user in sorted(values, key=lambda item: item.user_id)]

    def page_managed_users(
        self,
        *,
        actor_id: str,
        after_user_id: str | None,
        limit: int,
        organization_id: str | None,
        status: UserStatus | None,
    ) -> tuple[list[ManagedUserRecord], str | None]:
        values = [
            item
            for item in self.list_managed_users(actor_id=actor_id)
            if (after_user_id is None or item.user_id > after_user_id)
            and (organization_id is None or organization_id in item.organization_scopes)
            and (status is None or item.status is status)
        ]
        selected = values[: limit + 1]
        if len(selected) <= limit:
            return selected, None
        return selected[:limit], selected[limit - 1].user_id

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
        with self._lock:
            actor = self._require_actor(actor_id)
            global_scope = bool(actor.roles & {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.AUDITOR})
            values = sorted(self._change_requests.values(), key=lambda item: item.request_id)
            visible = [
                deepcopy(item)
                for item in values
                if (after_request_id is None or item.request_id > after_request_id)
                and (status is None or item.status is status)
                and (organization_id is None or item.organization_id == organization_id)
                and (station_id is None or item.station_id == station_id)
                and (
                    global_scope
                    or (
                        item.organization_id is not None
                        and item.organization_id in actor.organization_scopes
                        and (
                            item.station_id is None
                            or not actor.has_station_scope_limit
                            or item.station_id in actor.station_scopes
                        )
                    )
                )
            ]
            selected = visible[: limit + 1]
            if len(selected) <= limit:
                return selected, None
            return selected[:limit], selected[limit - 1].request_id

    def get_managed_user(self, user_id: str, *, actor_id: str) -> ManagedUserRecord | None:
        with self._lock:
            actor = self._require_actor(actor_id)
            target = self._users.get(user_id)
            if target is None:
                return None
            if not self._can_manage(actor, target):
                raise MetadataRepositoryError(
                    403, "SCOPE_FORBIDDEN", "The user is outside the assigned scope."
                )
            return managed_user(target)

    def list_role_catalog(self, *, actor_id: str) -> list[dict[str, object]]:
        with self._lock:
            self._require_actor(actor_id)
            return role_catalog()

    def list_permission_catalog(self, *, actor_id: str) -> list[dict[str, object]]:
        with self._lock:
            self._require_actor(actor_id)
            return permission_catalog()

    def revoke_managed_user_sessions(
        self, user_id: str, *, actor_id: str, at: datetime, command: WriteCommand
    ) -> WriteResult:
        def operation() -> int:
            actor = self._require_actor(actor_id)
            target = self._users.get(user_id)
            if target is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The user was not found.")
            if not self._can_manage(actor, target):
                raise MetadataRepositoryError(
                    403, "SCOPE_FORBIDDEN", "The user is outside the assigned scope."
                )
            return self.revoke_user_sessions(user_id, at)

        return self._write(command, operation)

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
        def operation() -> ManagedUserRecord:
            actor = self._require_actor(actor_id)
            if SystemRole.ORG_ADMIN not in actor.roles and SystemRole.PLATFORM_SUPER_ADMIN not in actor.roles:
                raise MetadataRepositoryError(403, "ROLE_FORBIDDEN", "The role cannot create users.")
            if (
                SystemRole.ORG_ADMIN in actor.roles
                and SystemRole.PLATFORM_SUPER_ADMIN not in actor.roles
                and (
                    len(actor.organization_scopes) != 1
                    or len(organization_ids) != 1
                    or not organization_ids <= actor.organization_scopes
                    or (
                        actor.has_station_scope_limit
                        and (not station_ids or not station_ids <= actor.station_scopes)
                    )
                )
            ):
                raise MetadataRepositoryError(
                    403, "SCOPE_FORBIDDEN", "The user scope exceeds the actor scope."
                )
            if any(identifier not in self._organizations for identifier in organization_ids):
                raise MetadataRepositoryError(422, "USER_SCOPE_INVALID", "An organization scope is invalid.")
            if any(
                identifier not in self._stations
                or self._stations[identifier].organization_id not in organization_ids
                for identifier in station_ids
            ):
                raise MetadataRepositoryError(422, "USER_SCOPE_INVALID", "A station scope is invalid.")
            normalized = login_name.strip().casefold()
            if normalized in self._login_index:
                raise MetadataRepositoryError(409, "USER_LOGIN_CONFLICT", "The login name is already used.")
            item = AdminUser(
                user_id=uuid4().hex,
                login_name=login_name.strip(),
                display_name=display_name.strip(),
                password_hash=password_hash,
                roles=frozenset(),
                organization_scopes=organization_ids,
                station_scopes=station_ids,
                status=UserStatus.PENDING,
            )
            self._users[item.user_id] = item
            self._login_index[normalized] = item.user_id
            return managed_user(item)

        return self._write(command, operation)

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
        def operation() -> ManagedUserRecord:
            actor = self._require_actor(actor_id)
            target = self._users.get(user_id)
            if target is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The user was not found.")
            if not self._can_manage(actor, target):
                raise MetadataRepositoryError(
                    403, "SCOPE_FORBIDDEN", "The user is outside the assigned scope."
                )
            if target.version != expected_version:
                raise MetadataRepositoryError(409, "VERSION_CONFLICT", "The user changed; reload it.")
            if target_status is UserStatus.ACTIVE and target.status is UserStatus.ACTIVE:
                raise MetadataRepositoryError(
                    409, "USER_STATE_TRANSITION_INVALID", "The user is already active."
                )
            allowed = {
                UserStatus.PENDING: {UserStatus.ACTIVE, UserStatus.DISABLED},
                UserStatus.ACTIVE: {UserStatus.LOCKED, UserStatus.DISABLED},
                UserStatus.LOCKED: {UserStatus.ACTIVE, UserStatus.DISABLED},
                UserStatus.DISABLED: {UserStatus.ACTIVE},
            }
            if target_status is not None and target_status not in allowed[target.status]:
                raise MetadataRepositoryError(
                    409, "USER_STATE_TRANSITION_INVALID", "The user state transition is invalid."
                )
            if actor_id == user_id and target_status is not None:
                raise MetadataRepositoryError(
                    403,
                    "USER_SELF_STATUS_CHANGE_FORBIDDEN",
                    "A user cannot change its own security status.",
                )
            if (
                target_status is UserStatus.ACTIVE
                and target.roles
                & {
                    SystemRole.PLATFORM_SUPER_ADMIN,
                    SystemRole.ORG_ADMIN,
                    SystemRole.REVIEWER,
                    SystemRole.CONTROL_OPERATOR,
                }
                and not target.mfa_enabled
            ):
                raise MetadataRepositoryError(409, "USER_MFA_REQUIRED", "MFA is required for this role.")
            if (
                target_status in {UserStatus.LOCKED, UserStatus.DISABLED}
                and SystemRole.PLATFORM_SUPER_ADMIN in target.roles
            ):
                remaining = sum(
                    item.user_id != user_id
                    and item.status is UserStatus.ACTIVE
                    and item.mfa_enabled
                    and SystemRole.PLATFORM_SUPER_ADMIN in item.roles
                    for item in self._users.values()
                )
                if remaining < 1:
                    raise MetadataRepositoryError(
                        409,
                        "LAST_PLATFORM_ADMIN_REQUIRED",
                        "At least one login-capable platform administrator is required.",
                    )
            updated = replace(
                target,
                display_name=display_name.strip() if display_name is not None else target.display_name,
                status=target_status or target.status,
                version=target.version + 1,
            )
            self._users[user_id] = updated
            self.revoke_user_sessions(user_id, command.audit_event.occurred_at)
            return managed_user(updated)

        return self._write(command, operation)

    def create_user_access_change_request(self, user_id, **kwargs):
        from .access_maintenance import create_memory_request
        return create_memory_request(self, user_id, **kwargs)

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
        def operation() -> ChangeRequestRecord:
            maker = self._require_actor(actor_id, command.audit_event.occurred_at)
            target = self._users.get(user_id)
            if target is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The user was not found.")
            if actor_id == user_id:
                raise MetadataRepositoryError(
                    403, "USER_SELF_ELEVATION_FORBIDDEN", "A user cannot grant itself a role."
                )
            if not self._can_manage(maker, target):
                raise MetadataRepositoryError(
                    403, "SCOPE_FORBIDDEN", "The target user is outside the maker scope."
                )
            if target.version != base_version:
                raise MetadataRepositoryError(409, "VERSION_CONFLICT", "The user changed; reload it.")
            if not self._authority_covers(
                maker,
                role,
                organization_ids,
                station_ids,
                valid_until,
                command.audit_event.occurred_at,
            ):
                raise MetadataRepositoryError(
                    403, "DELEGATION_FORBIDDEN", "The requested delegation exceeds the actor authority."
                )
            if station_ids and any(
                station_id not in self._stations
                or self._stations[station_id].organization_id not in organization_ids
                for station_id in station_ids
            ):
                raise MetadataRepositoryError(422, "USER_SCOPE_INVALID", "A station scope is invalid.")
            if expires_at <= command.audit_event.occurred_at or (
                valid_until is not None and valid_until <= command.audit_event.occurred_at
            ):
                raise MetadataRepositoryError(422, "CHANGE_REQUEST_EXPIRY_INVALID", "The expiry is invalid.")
            checker = next(
                (
                    item
                    for item in sorted(self._users.values(), key=lambda value: value.user_id)
                    if item.user_id != actor_id
                    and item.status is UserStatus.ACTIVE
                    and item.mfa_enabled
                    and self._can_manage(item, target)
                    and self._authority_covers(
                        item,
                        role,
                        organization_ids,
                        station_ids,
                        valid_until,
                        command.audit_event.occurred_at,
                    )
                ),
                None,
            )
            if self._named_admin_direct(actor_id, command.audit_event.occurred_at):
                checker = maker
            if checker is None:
                raise MetadataRepositoryError(
                    409, "CHANGE_REQUEST_CHECKER_REQUIRED", "An independent eligible checker is required."
                )
            payload = {
                "role_code": role.value,
                "organization_ids": sorted(organization_ids),
                "station_ids": sorted(station_ids),
                "valid_until": valid_until.isoformat() if valid_until else None,
                "reason": reason.strip(),
            }
            item = ChangeRequestRecord(
                request_id=uuid4().hex,
                action="iam.role.assign",
                object_type="admin_user",
                object_id=user_id,
                organization_id=next(iter(sorted(organization_ids)), None),
                station_id=None,
                payload=deepcopy(payload),
                payload_hash=canonical_json_hash(payload),
                scope_hash=canonical_json_hash(
                    {"organization_ids": sorted(organization_ids), "station_ids": sorted(station_ids)}
                ),
                object_hash=canonical_json_hash(self._user_snapshot(target)),
                base_version=base_version,
                status=ChangeRequestStatus.DRAFT,
                created_by=actor_id,
                expires_at=expires_at,
                intended_applier_id=checker.user_id,
            )
            direct = (self._named_admin_direct(actor_id, command.audit_event.occurred_at)
                      and command.route_key.split("|", 1)[0] == "iam.role.assign"
                      and not target.login_name.startswith("sms_"))
            if direct and role in MFA_REQUIRED_ROLES and not target.mfa_enabled:
                raise MetadataRepositoryError(409, "USER_MFA_REQUIRED", "MFA is required.")
            self._change_requests[item.request_id] = item
            if direct:
                return self._complete_named_admin_role(item, command.audit_event.occurred_at, command).value[0]
            return item

        return self._write(command, operation)

    def _assert_iam_binding(self, item: ChangeRequestRecord, *, at: datetime | None = None) -> tuple[AdminUser, SystemRole, frozenset[str]]:
        if item.action == 'iam.access.maintain' or 'operation' in item.payload:
            from .access_maintenance import assert_binding
            return assert_binding(self, item, at)
        target = self._users.get(item.object_id)
        if target is None:
            raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The user was not found.")
        if (
            target.version != item.base_version
            or canonical_json_hash(self._user_snapshot(target)) != item.object_hash
        ):
            raise MetadataRepositoryError(409, "CHANGE_REQUEST_OBJECT_CHANGED", "The target user changed.")
        if canonical_json_hash(item.payload) != item.payload_hash:
            raise MetadataRepositoryError(409, "CHANGE_REQUEST_HASH_MISMATCH", "The payload hash changed.")
        role = SystemRole(str(item.payload.get("role_code")))
        organizations = frozenset(str(value) for value in item.payload.get("organization_ids", []))
        scope_hash = canonical_json_hash(
            {
                "organization_ids": sorted(organizations),
                "station_ids": sorted(item.payload.get("station_ids", [])),
            }
        )
        if scope_hash != item.scope_hash:
            raise MetadataRepositoryError(409, "CHANGE_REQUEST_HASH_MISMATCH", "The scope hash changed.")
        return target, role, organizations

    def submit_user_role_change_request(
        self, request_id: str, *, actor_id: str, at: datetime, command: WriteCommand
    ) -> WriteResult:
        def operation() -> ChangeRequestRecord:
            item = self._change_requests.get(request_id)
            if item is None or item.action not in {"iam.role.assign", "iam.access.maintain"}:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The request was not found.")
            if item.created_by != actor_id:
                raise MetadataRepositoryError(
                    403, "CHANGE_REQUEST_MAKER_REQUIRED", "Only the maker can submit."
                )
            if item.status is not ChangeRequestStatus.DRAFT or item.expires_at <= at:
                raise MetadataRepositoryError(
                    409, "CHANGE_REQUEST_STATE_CONFLICT", "The request cannot be submitted."
                )
            _target, role, organizations = self._assert_iam_binding(item, at=at)
            stations = frozenset(str(value) for value in item.payload.get("station_ids", []))
            valid_until = (
                datetime.fromisoformat(str(item.payload["valid_until"]))
                if item.payload.get("valid_until")
                else None
            )
            maker = self._require_actor(actor_id, at)
            if not self._can_manage(maker, self._users[item.object_id]) or not self._authority_covers(
                maker, role, organizations, stations, valid_until, at
            ):
                raise MetadataRepositoryError(403, "DELEGATION_FORBIDDEN", "The maker authority changed.")
            updated = replace(
                item, status=ChangeRequestStatus.PENDING_REVIEW, submitted_at=at, version=item.version + 1
            )
            self._change_requests[request_id] = updated
            return updated

        return self._write(command, operation)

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
        def operation() -> ChangeRequestRecord:
            item = self._change_requests.get(request_id)
            if item is None or item.action not in {"iam.role.assign", "iam.access.maintain"}:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The request was not found.")
            if item.status is not ChangeRequestStatus.PENDING_REVIEW or item.expires_at <= at:
                raise MetadataRepositoryError(
                    409, "CHANGE_REQUEST_STATE_CONFLICT", "The request is not pending review."
                )
            if reviewer_id == item.created_by and not self._named_admin_direct(reviewer_id, at):
                raise MetadataRepositoryError(
                    403, "CHANGE_REQUEST_SELF_REVIEW_FORBIDDEN", "The maker cannot review."
                )
            if reviewer_id != item.intended_applier_id or supplied_payload_hash != item.payload_hash:
                raise MetadataRepositoryError(
                    409, "CHANGE_REQUEST_HASH_MISMATCH", "The frozen request binding differs."
                )
            _target, role, organizations = self._assert_iam_binding(item, at=at)
            stations = frozenset(str(value) for value in item.payload.get("station_ids", []))
            valid_until = (
                datetime.fromisoformat(str(item.payload["valid_until"]))
                if item.payload.get("valid_until")
                else None
            )
            reviewer = self._require_actor(reviewer_id, at)
            if not self._can_manage(reviewer, self._users[item.object_id]) or not self._authority_covers(
                reviewer, role, organizations, stations, valid_until, at
            ):
                raise MetadataRepositoryError(403, "DELEGATION_FORBIDDEN", "The reviewer authority changed.")
            review = ChangeRequestReview(
                uuid4().hex,
                reviewer_id,
                decision,
                item.action,
                item.object_type,
                item.object_id,
                item.base_version,
                item.payload_hash,
                item.scope_hash,
                item.object_hash,
                at,
            )
            updated = replace(
                item,
                reviews=(*item.reviews, review),
                status=ChangeRequestStatus.APPROVED
                if decision == "APPROVE"
                else ChangeRequestStatus.REJECTED,
                version=item.version + 1,
            )
            self._change_requests[request_id] = updated
            return updated

        return self._write(command, operation)

    def apply_user_role_change_request(
        self,
        request_id: str,
        *,
        actor_id: str,
        supplied_payload_hash: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        existing = self._change_requests.get(request_id)
        if existing is not None and (existing.action == 'iam.access.maintain' or 'operation' in existing.payload):
            from .access_maintenance import apply_memory_request
            return apply_memory_request(self, existing, actor_id=actor_id,
                supplied_payload_hash=supplied_payload_hash, at=at, command=command)
        def operation() -> tuple[ChangeRequestRecord, ManagedUserRecord]:
            item = self._change_requests.get(request_id)
            if item is None or item.action not in {"iam.role.assign", "iam.access.maintain"}:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The request was not found.")
            if item.status is ChangeRequestStatus.APPLIED:
                raise MetadataRepositoryError(
                    409, "CHANGE_REQUEST_ALREADY_APPLIED", "The request was already applied."
                )
            if item.status is not ChangeRequestStatus.APPROVED or item.expires_at <= at:
                raise MetadataRepositoryError(
                    409, "CHANGE_REQUEST_STATE_CONFLICT", "The request is not applicable."
                )
            if (
                actor_id != item.intended_applier_id
                or (actor_id == item.created_by and not self._named_admin_direct(actor_id, at))
                or supplied_payload_hash != item.payload_hash
            ):
                raise MetadataRepositoryError(
                    403, "CHANGE_REQUEST_APPROVING_CHECKER_REQUIRED", "The approving checker must apply."
                )
            target, role, organizations = self._assert_iam_binding(item, at=at)
            phone_guard = getattr(self, "_phone_role_apply_guard", None)
            if (phone_guard is not None and not phone_guard(item.request_id)) or (
                target.login_name.startswith("sms_") and phone_guard is None
            ):
                raise MetadataRepositoryError(
                    409, "PHONE_INVITATION_REQUIRED", "The phone holder must accept the invitation first."
                )
            stations = frozenset(str(value) for value in item.payload.get("station_ids", []))
            valid_until = (
                datetime.fromisoformat(str(item.payload["valid_until"]))
                if item.payload.get("valid_until")
                else None
            )
            maker = self._require_actor(item.created_by, at)
            reviewer = self._require_actor(actor_id, at)
            if (
                not maker.mfa_enabled
                or not reviewer.mfa_enabled
                or not self._can_manage(maker, target)
                or not self._can_manage(reviewer, target)
                or not self._authority_covers(maker, role, organizations, stations, valid_until, at)
                or not self._authority_covers(reviewer, role, organizations, stations, valid_until, at)
            ):
                raise MetadataRepositoryError(
                    403, "DELEGATION_FORBIDDEN", "Maker or checker authority changed."
                )
            updated_user = replace(
                target,
                roles=target.roles | {role},
                organization_scopes=target.organization_scopes | organizations,
                station_scopes=target.station_scopes | stations,
                version=target.version + 1,
                role_valid_until=(
                    tuple((key, value) for key, value in target.role_valid_until if key != role)
                    + ((role, valid_until),)
                    if valid_until is not None
                    else tuple((key, value) for key, value in target.role_valid_until if key != role)
                ),
                organization_scope_valid_until=(
                    tuple(
                        (key, value)
                        for key, value in target.organization_scope_valid_until
                        if key not in organizations
                    )
                    + tuple((key, valid_until) for key in sorted(organizations))
                    if valid_until is not None
                    else tuple(
                        (key, value)
                        for key, value in target.organization_scope_valid_until
                        if key not in organizations
                    )
                ),
                station_scope_valid_until=(
                    tuple(
                        (key, value) for key, value in target.station_scope_valid_until if key not in stations
                    )
                    + tuple((key, valid_until) for key in sorted(stations))
                    if valid_until is not None
                    else tuple(
                        (key, value) for key, value in target.station_scope_valid_until if key not in stations
                    )
                ),
            )
            self._users[target.user_id] = updated_user
            self.revoke_user_sessions(target.user_id, at)
            updated_request = replace(
                item,
                status=ChangeRequestStatus.APPLIED,
                applied_at=at,
                applied_by=actor_id,
                version=item.version + 1,
            )
            self._change_requests[request_id] = updated_request
            return updated_request, managed_user(updated_user)

        return self._write(command, operation)


__all__ = [
    "IamManagementMemoryMixin",
    "effective_user",
    "managed_user",
    "permission_catalog",
    "role_catalog",
]
