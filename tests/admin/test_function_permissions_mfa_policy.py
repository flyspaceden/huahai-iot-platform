"""身份验证器开关（Python 层）：require_mfa=False 时“人员须已登记验证器”的检查放开；默认仍要求。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from huahai_iot_admin.function_permissions import (
    PERMISSION_CATALOG,
    FunctionPermissionService,
    MemoryFunctionPermissionStore,
)
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.models import AdminUser, SystemRole

NOW = datetime(2026, 11, 23, 12, tzinfo=UTC)


def person(identifier, role):
    """未登记验证器的人员（mfa_enabled=False）。"""
    return AdminUser(
        identifier,
        identifier,
        identifier,
        "unused",
        frozenset({role}),
        organization_scopes=frozenset({"org-a"}),
        mfa_enabled=False,
    )


class Repo:
    def __init__(self):
        self.users = {
            "owner": person("owner", SystemRole.VIEWER),
            "viewer": person("viewer", SystemRole.VIEWER),
        }

    def get_user(self, identifier):
        return self.users.get(identifier)


def build(**kwargs):
    repo = Repo()
    store = MemoryFunctionPermissionStore(owners={("owner", "org-a")})
    return repo, FunctionPermissionService(repo, store, lambda: NOW, **kwargs)


def appoint(service):
    return service.set_company_permission_owner(
        "owner",
        "viewer",
        "org-a",
        expected_version=0,
        state="ACTIVE",
        reason="指定第二位最高负责人",
        command_id=str(uuid4()),
    )


def test_owner_without_mfa_gets_full_catalog_when_policy_off():
    repo, service = build(require_mfa=False)
    result = service.effective(repo.users["owner"], "org-a")
    expected = {row["code"] for row in PERMISSION_CATALOG if not row["platform_only"]}
    assert expected <= set(result["effective_permissions"])
    assert "iam:permissions:manage" in result["effective_permissions"]
    assert result["is_company_permission_owner"] and result["can_manage_permissions"]
    assert service.is_company_permission_owner("owner", "org-a")


def test_owner_without_mfa_can_manage_and_be_appointed_when_policy_off():
    repo, service = build(require_mfa=False)
    assert service._manager("owner", "org-a").user_id == "owner"
    result = appoint(service)
    assert result["state"] == "ACTIVE" and result["version"] == 1
    assert service.is_company_permission_owner("viewer", "org-a")


def test_default_still_requires_mfa():
    repo, service = build()
    state = service.effective(repo.users["owner"], "org-a")
    assert "iam:permissions:manage" not in state["effective_permissions"]
    assert not service.is_company_permission_owner("owner", "org-a")
    with pytest.raises(MetadataRepositoryError) as manager:
        service._manager("owner", "org-a")
    assert manager.value.reason_code == "ROLE_FORBIDDEN"
    # 任命人自身有效时，目标未登记验证器仍被拒绝。
    repo.users["owner"] = replace(repo.users["owner"], mfa_enabled=True)
    with pytest.raises(MetadataRepositoryError) as target:
        appoint(service)
    assert target.value.reason_code == "MFA_ENROLLMENT_REQUIRED"
