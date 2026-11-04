"""新增动作独立可授予，旧维护授权只在没有新覆盖时兼容。"""

# ruff: noqa: F811 -- 复用显式导入的pytest fixture。

import pytest
from test_function_permissions import put, setup  # noqa: F401

from huahai_iot_admin.function_permissions import PERMISSION_CODES
from huahai_iot_admin.metadata_repository import MetadataRepositoryError


@pytest.mark.parametrize("kind", ["gateway", "sensor"])
def test_create_only_does_not_grant_update(setup, kind):
    repo, _, service = setup
    assert kind + ":create" in PERMISSION_CODES
    put(
        service,
        grants=[
            {"permission_code": kind + ":create", "allowed": True},
            {"permission_code": kind + ":update", "allowed": False},
        ],
    )
    service.require(repo.users["viewer"], kind + ":create", "org-a")
    with pytest.raises(MetadataRepositoryError):
        service.require(repo.users["viewer"], kind + ":update", "org-a")


@pytest.mark.parametrize("kind", ["gateway", "sensor"])
@pytest.mark.parametrize("allowed", [True, False])
def test_legacy_explicit_update_remains_effective_without_rewriting_grants(setup, kind, allowed):
    repo, store, service = setup
    grant = {"permission_code": kind + ":update", "allowed": allowed}
    result = put(service, target="operator", grants=[grant])
    assert (kind + ":create" in result["effective_permissions"]) is allowed
    assert store.read("operator", "org-a")["grants"] == [grant]
    assert (
        kind + ":create" in service.effective(repo.users["operator"], "org-a")["effective_permissions"]
    ) is allowed


@pytest.mark.parametrize("kind", ["gateway", "sensor"])
def test_explicit_create_deny_overrides_legacy_update_allow(setup, kind):
    repo, _, service = setup
    put(
        service,
        grants=[
            {"permission_code": kind + ":update", "allowed": True},
            {"permission_code": kind + ":create", "allowed": False},
        ],
    )
    service.require(repo.users["viewer"], kind + ":update", "org-a")
    with pytest.raises(MetadataRepositoryError):
        service.require(repo.users["viewer"], kind + ":create", "org-a")


def test_screen_only_still_cannot_create(setup):
    repo, _, service = setup
    put(service, surface_mode="SCREEN_ONLY", grants=[{"permission_code": "gateway:create", "allowed": True}])
    with pytest.raises(MetadataRepositoryError):
        service.require(repo.users["viewer"], "gateway:create", "org-a")
