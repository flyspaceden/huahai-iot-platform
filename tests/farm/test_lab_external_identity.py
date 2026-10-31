from uuid import uuid4

import pytest
from starlette.requests import Request

from huahai_iot_farm.repository import FarmError
from huahai_iot_farm.service import FarmService


class Repository:
    def linked_actor(self, admin_id):
        return {"user_id": uuid4()}

    def run(self, actor, org, operation, **options):
        class Tx:
            def membership(self):
                if not options["platform_permission_admin"]:
                    raise FarmError("SCOPE_FORBIDDEN", "无公司权限", 403)

            def require(self, code):
                raise AssertionError("测试路径不应有隐式功能权限")

        return operation(Tx())


def request(org, tail):
    return Request({"type": "http", "method": "POST", "path": f"/api/iot/farm/v1/organizations/{org}/{tail}",
                    "headers": []})


def test_platform_exception_is_limited_to_exact_settings_route(tmp_path):
    org = uuid4()
    principal = {"admin_user_id": str(uuid4()), "organization_ids": None,
                 "station_ids": None, "platform_super_admin": True}
    service = FarmService(Repository(), private_storage_root=tmp_path,
                          iam_authenticator=lambda *_: principal, load_alert_provider_from_environment=False)
    actor = service.context(request(org, "lab-external-settings"), org, write=True)
    assert actor["platform_permission_admin"] is True
    receipt = str(uuid4())
    assert service.context(request(org, "lab-external-settings/receipts/" + receipt), org)[
        "platform_permission_admin"
    ] is True
    with pytest.raises(FarmError):
        service.context(request(org, "lab-external-settings/receipts/not-a-uuid"), org)
    with pytest.raises(FarmError):
        service.context(request(org, "sync/receipts/" + receipt), org)
    with pytest.raises(FarmError):
        service.context(request(org, "lab-external-settings/other"), org, write=True)
    with pytest.raises(FarmError):
        service.context(request(org, "lab-documents"), org, write=True)
    principal["platform_super_admin"] = "true"
    with pytest.raises(FarmError):
        service.context(request(org, "lab-external-settings"), org, write=True)


def test_company_scopes_still_enforced_before_any_platform_exception(tmp_path):
    org = uuid4()
    service = FarmService(Repository(), private_storage_root=tmp_path,
                          iam_authenticator=lambda *_: {"admin_user_id": str(uuid4()),
                              "organization_ids": [str(uuid4())], "platform_super_admin": True},
                          load_alert_provider_from_environment=False)
    with pytest.raises(FarmError) as error:
        service.context(request(org, "lab-external-settings"), org, write=True)
    assert error.value.code == "SCOPE_FORBIDDEN"
