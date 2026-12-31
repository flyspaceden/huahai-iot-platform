"""设备移动路由独立授权，不从既有遥测或农事角色推定写权限。"""

import pytest

from huahai_iot_farm.permissions import PERMISSION_CATALOG, baseline, route_permission

BASE = "/api/iot/farm/v1/organizations/00000000-0000-4000-8000-000000000001/collection"


@pytest.mark.parametrize(
    ("path", "permission"),
    [
        ("sensor-assets/registrations", "register"),
        ("gateways/box/deployment-moves", "deploy"),
        ("gateways/box/detachments", "deploy"),
        ("gateways/box/scraps", "deploy"),
        ("sensor-assets/probe/transfers", "transfer"),
        ("sensor-assets/probe/removals", "transfer"),
        ("sensor-assets/probe/relocations", "transfer"),
        ("gateways/box/configuration-syncs", "transfer"),
        ("gateways/box/network-settings", "deploy"),
        ("gateways/box/network-settings/retries", "deploy"),
        ("changes/change/corrections", "correct"),
        ("changes/change/voids", "void"),
        ("changes/change/reviews", "review"),
        ("gateways/box/control-pauses", "control_pause"),
        ("gateways/box/control-reconfirmations", "control_reconfirm"),
    ],
)
def test_each_collection_write_has_separate_permission(path, permission):
    assert route_permission(BASE + "/" + path, "POST") == "collection." + permission


@pytest.mark.parametrize(
    "path",
    [
        "equipment", "equipment/gateways/box", "equipment/sensors/probe",
        "equipment/sensors/probe/pending-readings", "changes", "changes/change",
    ],
)
def test_collection_read_is_not_telemetry_or_production_read(path):
    assert route_permission(BASE + "/" + path, "GET") == "collection.read"


def test_action_options_do_not_require_unrelated_history_read():
    assert route_permission(BASE + "/options", "GET") is None
    assert route_permission(BASE + "/options", "POST") == "collection.read"
    assert route_permission(BASE + "/changes/change/configuration-plan", "GET") == "collection.read"
    assert route_permission(BASE + "/changes/change/configuration-plan/imports", "POST") == "collection.read"


def test_new_device_permissions_are_delegable_and_not_inferred_from_farm_roles():
    expected = {
        "collection." + action
        for action in [
            "read",
            "register",
            "deploy",
            "transfer",
            "correct",
            "void",
            "review",
            "control_pause",
            "control_reconfirm",
        ]
    }
    entries = [item for item in PERMISSION_CATALOG if item["group"] == "collection"]
    assert {item["code"] for item in entries} == expected
    assert all(item["delegable"] and "设备换塘" in item["label"] for item in entries)
    assert expected <= baseline("COMPANY_ADMIN")
    for role in ["FARMER", "MANAGER", "PHOTO_MANAGER", "PERMISSION_OWNER"]:
        assert not (expected & baseline(role))


def test_collection_http_keeps_company_context_in_path_and_rejects_body_scope_override():
    from fastapi import APIRouter, FastAPI
    from fastapi.testclient import TestClient

    from huahai_iot_farm.collection_api import install

    calls = []

    def run(request, organization_id, callback, write=False, status=200):
        calls.append((organization_id, write))
        return {"data": {"accepted": True}}

    app = FastAPI()
    router = APIRouter(prefix="/api/iot/farm/v1")
    install(router, run)
    app.include_router(router)
    client = TestClient(app)
    command = {
        "client_command_id": "00000000-0000-4000-8000-000000000002",
        "expected": [{"kind": "GATEWAY", "id": "00000000-0000-4000-8000-000000000003", "version": 0}],
        "occurred_at": "2026-10-19T08:00:00+08:00",
        "reason": "按现场位置登记",
        "target_unit_id": "00000000-0000-4000-8000-000000000004",
    }
    path = BASE + "/gateways/00000000-0000-4000-8000-000000000003/deployment-moves"
    assert (
        client.post(
            path, json={**command, "organization_id": "00000000-0000-4000-8000-000000000005"}
        ).status_code
        == 422
    )
    assert calls == []
    assert client.post(path, json=command).status_code == 201
    assert (
        len(calls) == 1 and str(calls[0][0]) == "00000000-0000-4000-8000-000000000001" and calls[0][1] is True
    )
    assert client.get(BASE + "/options?kind=UNKNOWN").status_code == 422
    assert len(calls) == 1
    plan = {
        "client_command_id": command["client_command_id"],
        "reason": "按已登记换盒计划导入",
        "side": "TARGET",
        "expected_change_id": command["target_unit_id"],
        "expected_config_revision": 1,
        "plan_hash": "a" * 64,
    }
    imports = BASE + "/changes/" + command["target_unit_id"] + "/configuration-plan/imports"
    for extra in [
        {"desired": {}},
        {"gateway_id": command["target_unit_id"]},
        {"admin_user_id": command["target_unit_id"]},
    ]:
        assert client.post(imports, json={**plan, **extra}).status_code == 422
    assert len(calls) == 1
    assert client.post(imports, json=plan).status_code == 201
    assert len(calls) == 2 and calls[1][1] is True
