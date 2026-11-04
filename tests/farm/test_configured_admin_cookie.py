from uuid import uuid4

import pytest
from starlette.requests import Request

from huahai_iot_farm.repository import FarmError
from huahai_iot_farm.service import FarmService


class Repository:
    def __init__(self):
        self.tokens = []

    def authenticate(self, token):
        self.tokens.append(token)
        return {"user_id": uuid4(), "organization_id": None, "scope_kind": "IDENTITY"}


def request(cookie):
    return Request({
        "type": "http", "method": "GET", "path": "/api/iot/farm/v1/me",
        "headers": [(b"authorization", b"Bearer test-only-token"), (b"cookie", cookie.encode())],
    })


def test_configured_cookie_cannot_be_mixed_with_farm_bearer(tmp_path):
    repository = Repository()
    service = FarmService(repository, private_storage_root=tmp_path,
                          admin_session_cookie_names={"isolated_admin_session"},
                          load_alert_provider_from_environment=False)
    with pytest.raises(FarmError) as error:
        service.context(request("isolated_admin_session=test-only-cookie"))
    assert error.value.code == "AUTH_REQUIRED" and "混用" in error.value.message
    assert repository.tokens == []


def test_another_local_project_cookie_does_not_select_admin_identity(tmp_path):
    repository = Repository()
    service = FarmService(repository, private_storage_root=tmp_path,
                          admin_session_cookie_names={"isolated_admin_session"},
                          load_alert_provider_from_environment=False)
    result = service.context(request("huahai_admin_session=other-project-cookie"))
    assert result["scope_kind"] == "IDENTITY" and repository.tokens == ["test-only-token"]


@pytest.mark.parametrize("name", ["__Host-huai_admin_session", "huahai_admin_session", "admin_session"])
def test_standalone_service_keeps_legacy_mixed_identity_guard(tmp_path, name):
    repository = Repository()
    service = FarmService(repository, private_storage_root=tmp_path,
                          load_alert_provider_from_environment=False)
    with pytest.raises(FarmError):
        service.context(request(name + "=test-only-cookie"))
    assert repository.tokens == []
