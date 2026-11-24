"""账号级已有授权维护；角色与共用范围不建立虚构归属。"""
from copy import deepcopy
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime
from uuid import uuid4

from .metadata_repository import MetadataRepositoryError
from .models import ChangeRequestRecord, ChangeRequestStatus, SystemRole, UserStatus
from .security import canonical_json_hash


def authorized(repo, actor, target, payload, at):
    if actor.user_id == target.user_id or not repo._can_manage(actor, target):
        return False
    from .iam_management import effective_user
    current_target = effective_user(target, at)
    owner_store = getattr(repo, '_iam_company_permission_owner_store', None)
    if payload['operation'] == 'REPLACE_SCOPES' and owner_store and any(user == target.user_id and row['state'] == 'ACTIVE' and (org not in payload['organization_ids'] or org not in current_target.organization_scopes) for (user, org), row in owner_store.owners.copy().items()):
        raise MetadataRepositoryError(409, 'COMPANY_OWNER_REQUIRES_HANDOFF', '该人员仍是公司超级管理员，请先处理其超级管理员设置，再变更公司范围。')
    roles = [SystemRole(payload['role_code'])] if payload['operation'] == 'REVOKE_ROLE' else [*current_target.roles, SystemRole.VIEWER]
    until = datetime.fromisoformat(payload['valid_until']) if payload.get('valid_until') else None
    return all(repo._authority_covers(actor, role, frozenset(payload['organization_ids']),
        frozenset(payload['station_ids']), until, at) for role in roles)


def create_memory_request(repo, user_id, *, actor_id, operation, role, organization_ids, station_ids,
                          valid_until, reason, base_version, expires_at, command):
    def create():
        at = command.audit_event.occurred_at
        actor = repo._require_actor(actor_id, at)
        target = repo._users.get(user_id)
        if target is None:
            raise MetadataRepositoryError(404, 'RESOURCE_NOT_FOUND', '账号不存在。')
        if actor_id == user_id:
            raise MetadataRepositoryError(403, 'USER_SELF_ELEVATION_FORBIDDEN', '不能维护自身角色与范围。')
        if not repo._can_manage(actor, target):
            raise MetadataRepositoryError(403, 'SCOPE_FORBIDDEN', '目标账号不在操作者管理范围。')
        if target.version != base_version:
            raise MetadataRepositoryError(409, 'VERSION_CONFLICT', '账号已有新版本，请重新读取。')
        if operation not in {'REVOKE_ROLE', 'REPLACE_SCOPES'} or not reason.strip() or expires_at <= at or valid_until is not None and valid_until <= at:
            raise MetadataRepositoryError(422, 'REQUEST_INVALID', '授权维护内容不完整。')
        if operation == 'REVOKE_ROLE':
            from .iam_management import effective_user
            if role not in effective_user(target, at).roles or organization_ids or station_ids or valid_until is not None:
                raise MetadataRepositoryError(422, 'ROLE_BINDING_MISSING', '只能撤销现有角色，不附带范围修改。')
            organization_ids_value, station_ids_value = target.organization_scopes, target.station_scopes
        else:
            if role is not None or any(identifier not in repo._stations or repo._stations[identifier].organization_id not in organization_ids for identifier in station_ids):
                raise MetadataRepositoryError(422, 'USER_SCOPE_INVALID', '基地与公司不一致。')
            organization_ids_value, station_ids_value = organization_ids, station_ids
        payload = {'operation': operation, 'role_code': role.value if role else 'VIEWER',
                   'organization_ids': sorted(organization_ids_value), 'station_ids': sorted(station_ids_value),
                   'valid_until': valid_until.isoformat() if valid_until else None, 'reason': reason.strip()}
        phone_guard = getattr(repo, '_phone_access_maintenance_guard', None)
        if target.login_name.startswith('sms_') and (phone_guard is None or not phone_guard(user_id)):
            raise MetadataRepositoryError(409, 'PHONE_IDENTITY_UNVERIFIED', '该账号的既有手机号身份尚未验证。')
        if not authorized(repo, actor, target, payload, at):
            raise MetadataRepositoryError(403, 'DELEGATION_FORBIDDEN', '维护范围超出操作者权限。')
        direct = repo._named_admin_direct(actor_id, at) and not target.login_name.startswith('sms_')
        checker = actor if direct else next((item for item in sorted(repo._users.values(), key=lambda item: item.user_id)
            if item.user_id != actor_id and item.status is UserStatus.ACTIVE and item.mfa_enabled
            and authorized(repo, repo._require_actor(item.user_id, at), target, payload, at)), None)
        if checker is None:
            raise MetadataRepositoryError(409, 'CHANGE_REQUEST_CHECKER_REQUIRED', '缺少有资格的独立复核人员。')
        scope = {key: payload[key] for key in ('organization_ids', 'station_ids')}
        item = ChangeRequestRecord(request_id=uuid4().hex, action='iam.access.maintain', object_type='admin_user_access',
            object_id=user_id, organization_id=next(iter(sorted(organization_ids_value)), None), station_id=None,
            payload=payload, payload_hash=canonical_json_hash(payload), scope_hash=canonical_json_hash(scope),
            object_hash=canonical_json_hash(repo._user_snapshot(target)), base_version=base_version,
            status=ChangeRequestStatus.DRAFT, created_by=actor_id, expires_at=expires_at,
            intended_applier_id=checker.user_id)
        repo._change_requests[item.request_id] = item
        if direct:
            return repo._complete_named_admin_role(item, at, command).value[0]
        return item
    owner_store = getattr(repo, '_iam_company_permission_owner_store', None)
    with owner_store.lock if owner_store else nullcontext():
        return repo._write(command, create)


def assert_binding(repo, item, at):
    if item.action != 'iam.access.maintain' or item.object_type != 'admin_user_access' or item.payload.get('operation') not in {'REVOKE_ROLE', 'REPLACE_SCOPES'}:
        raise MetadataRepositoryError(409, 'CHANGE_REQUEST_ACTION_MISMATCH', '维护操作类型不匹配。')
    target = repo._users.get(item.object_id)
    scope = {key: item.payload[key] for key in ('organization_ids', 'station_ids')}
    if target is None or target.version != item.base_version or canonical_json_hash(repo._user_snapshot(target)) != item.object_hash or canonical_json_hash(item.payload) != item.payload_hash or canonical_json_hash(scope) != item.scope_hash:
        raise MetadataRepositoryError(409, 'CHANGE_REQUEST_HASH_MISMATCH', '原账号或维护内容已变化。')
    if item.payload['operation'] == 'REVOKE_ROLE' and SystemRole(item.payload['role_code']) not in target.roles:
        raise MetadataRepositoryError(409, 'ROLE_BINDING_MISSING', '角色已经变化。')
    if not all(authorized(repo, repo._require_actor(actor, at), target, item.payload, at)
               for actor in (item.created_by, item.intended_applier_id)):
        raise MetadataRepositoryError(403, 'DELEGATION_FORBIDDEN', '操作者或复核人员权限已变化。')
    return target, SystemRole(item.payload['role_code']), frozenset(item.payload['organization_ids'])


def apply_memory_request(repo, item, *, actor_id, supplied_payload_hash, at, command):
    def apply():
        if item.status is not ChangeRequestStatus.APPROVED or item.expires_at <= at:
            raise MetadataRepositoryError(409, 'CHANGE_REQUEST_STATE_CONFLICT', '维护申请尚未批准或已失效。')
        if actor_id != item.intended_applier_id or actor_id == item.created_by and not repo._named_admin_direct(actor_id, at) or supplied_payload_hash != item.payload_hash:
            raise MetadataRepositoryError(403, 'CHANGE_REQUEST_APPROVING_CHECKER_REQUIRED', '仅原指定复核人员可执行。')
        target, role, orgs = assert_binding(repo, item, at)
        phone_guard = getattr(repo, '_phone_access_maintenance_guard', None)
        if target.login_name.startswith('sms_') and (phone_guard is None or not phone_guard(target.user_id)):
            raise MetadataRepositoryError(409, 'PHONE_IDENTITY_UNVERIFIED', '既有手机号认证已变化，请重新核对。')
        if not any(review.reviewer_id == actor_id and review.decision == 'APPROVE' and review.payload_hash == item.payload_hash and review.scope_hash == item.scope_hash and review.object_hash == item.object_hash for review in item.reviews):
            raise MetadataRepositoryError(409, 'CHANGE_REQUEST_BINDING_INVALID', '缺少原内容的有效审批。')
        if item.payload['operation'] == 'REVOKE_ROLE':
            if role is SystemRole.PLATFORM_SUPER_ADMIN and not any(user.user_id != target.user_id and user.status is UserStatus.ACTIVE and user.mfa_enabled and SystemRole.PLATFORM_SUPER_ADMIN in repo._require_actor(user.user_id, at).roles for user in repo._users.values()):
                raise MetadataRepositoryError(409, 'LAST_PLATFORM_ADMIN_REQUIRED', '必须保留另一位有效平台管理员。')
            updated = replace(target, roles=target.roles - {role}, role_valid_until=tuple((key, value) for key, value in target.role_valid_until if key != role), version=target.version + 1)
        else:
            stations = frozenset(item.payload['station_ids'])
            until = datetime.fromisoformat(item.payload['valid_until']) if item.payload.get('valid_until') else None
            from .iam_management import effective_user
            before_user = effective_user(target, at)
            def expiry(old, before, desired):
                retained = tuple((key, value) for key, value in old if key in desired and value > at)
                return retained + tuple((key, until) for key in sorted(desired - before)) if until else retained
            updated = replace(target, organization_scopes=orgs, station_scopes=stations, station_scope_restricted=True,
                organization_scope_valid_until=expiry(target.organization_scope_valid_until, before_user.organization_scopes, orgs),
                station_scope_valid_until=expiry(target.station_scope_valid_until, before_user.station_scopes, stations), version=target.version + 1)
        repo._users[target.user_id] = updated
        repo.revoke_user_sessions(target.user_id, at)
        applied = replace(item, status=ChangeRequestStatus.APPLIED, applied_at=at, applied_by=actor_id, version=item.version + 1)
        repo._change_requests[item.request_id] = applied
        from .iam_management import managed_user
        return deepcopy(applied), managed_user(updated)
    owner_store = getattr(repo, '_iam_company_permission_owner_store', None)
    with owner_store.lock if owner_store else nullcontext():
        return repo._write(command, apply)
