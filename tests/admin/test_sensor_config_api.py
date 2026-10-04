"""Contract tests for the opt-in sensor configuration admin routes."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from huahai_iot.sensor_configuration import GatewayConfiguration
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.sensor_config_api import install_sensor_config_routes

GATEWAY_ID = uuid4()
NODE_ID = "node-test-01"


def configuration(node_id: str = NODE_ID) -> GatewayConfiguration:
    return GatewayConfiguration.model_validate(
        {
            "node_id": node_id,
            "buses": [{"bus_id": "rs485-1"}],
            "devices": [
                {
                    "asset_id": "probe-1",
                    "point_id": "plot-1",
                    "bus_id": "rs485-1",
                    "modbus_address": 1,
                    "interval_seconds": 10,
                    "template": {
                        "template_id": "soil",
                        "version": 1,
                        "source_ref": "published-fixture",
                        "blocks": [{"block_id": "both", "function": 3, "start": 0, "count": 2}],
                        "outputs": [
                            {
                                "channel_key": "temperature",
                                "metric_code": 41301,
                                "unit": "℃",
                                "block_id": "both",
                                "register_offset": 0,
                                "data_type": "u16",
                                "byte_order": "AB",
                                "scale": 0.1,
                            }
                        ],
                    },
                    "channels": [{"channel_id": "temperature-1", "channel_key": "temperature"}],
                }
            ],
        }
    )


def body(**overrides):
    value = {"desired": configuration().model_dump(mode="json"), "expected_revision": 0}
    value.update(overrides)
    return value


def make_client(*, published_template_validator=None, repository=None):
    app = FastAPI()
    calls: list[tuple] = []
    principal = SimpleNamespace(user=SimpleNamespace(user_id="admin-1"))

    class Repo:
        def get(self, identifier):
            calls.append(("get", identifier))
            return {
                "gateway_id": identifier,
                "node_id": NODE_ID,
                "desired_revision": 0,
                "reported_revision": None,
                "sync_status": "NOT_CONFIGURED",
                "payload": None,
                "payload_hash": None,
                "binding_current": True,
                "password": "must-not-leak",
                "nested": {"control_key": "must-not-leak"},
            }

        def preview(self, identifier, desired, expected_revision):
            calls.append(("preview", identifier, desired, expected_revision))
            return {
                "state": "PENDING_PERSISTENCE",
                "node_id": desired.node_id,
                "expected_revision": expected_revision,
                "secret": "must-not-leak",
            }

        def save(self, identifier, desired, expected_revision, idempotency_key, trace_id):
            calls.append(("save", identifier, desired, expected_revision, idempotency_key, trace_id))
            return {
                "gateway_id": identifier,
                "revision": expected_revision + 1,
                "payload_hash": "0" * 64,
                "sync_status": "WAITING_DEVICE",
                "reported_revision": None,
                "replayed": False,
                "password": "must-not-leak",
                "control_key": "must-not-leak",
            }

    repo = repository or Repo()

    def authenticated(request: Request):
        if request.headers.get("Authorization") != "test":
            raise HTTPException(401, "AUTH")
        return principal

    def write(request: Request):
        who = authenticated(request)
        if request.headers.get("X-CSRF-Token") != "csrf":
            raise HTTPException(403, "CSRF")
        return who

    install_sensor_config_routes(
        app,
        repository=repo,
        authenticated_dependency=Depends(authenticated),
        write_dependency=Depends(write),
        api_error=lambda status, reason, message: HTTPException(
            status, detail={"reason": reason, "message": message}
        ),
        published_template_validator=published_template_validator,
        success=lambda request, value, status_code: JSONResponse(value, status_code=status_code),
    )
    return TestClient(app), calls, principal


def auth_headers(*, csrf: bool = False, idempotency: str | None = None) -> dict[str, str]:
    result = {"Authorization": "test"}
    if csrf:
        result["X-CSRF-Token"] = "csrf"
    if idempotency is not None:
        result["Idempotency-Key"] = idempotency
    return result


def reason(response):
    return response.json()["detail"]["reason"]


def test_get_requires_authentication_and_redacts_repository_secrets():
    client, calls, _ = make_client()
    path = f"/api/iot/admin/v1/gateways/{GATEWAY_ID}/configuration"

    assert client.get(path).status_code == 401
    response = client.get(path, headers=auth_headers())

    assert response.status_code == 200
    value = response.json()
    assert value["node_id"] == NODE_ID
    assert "password" not in value
    assert "control_key" not in value
    assert "password" not in value["nested"]
    assert calls == [("get", str(GATEWAY_ID))]


def test_preview_uses_write_dependency_and_passes_typed_configuration_and_revision():
    client, calls, _ = make_client()
    path = f"/api/iot/admin/v1/gateways/{GATEWAY_ID}/configuration/preview"

    assert client.post(path, json=body()).status_code == 401
    assert client.post(path, json=body(), headers=auth_headers()).status_code == 403
    response = client.post(path, json=body(), headers=auth_headers(csrf=True))

    assert response.status_code == 200
    assert response.json() == {
        "state": "PENDING_PERSISTENCE",
        "node_id": NODE_ID,
        "expected_revision": 0,
        "device_applied": False,
        "application_status": "PENDING_NOT_APPLIED",
    }
    assert calls[0][0] == "preview"
    assert calls[0][1] == str(GATEWAY_ID)
    assert calls[0][2] == configuration()
    assert calls[0][3] == 0


@pytest.mark.parametrize(
    "code,text",
    [
        ("CONFIG_METRIC_STATION_MISMATCH", "已启用指标不适用于当前基地类别"),
        ("CONFIG_METRIC_UNAVAILABLE", "已启用指标尚未获准入库"),
        ("CONFIG_METRIC_UNIT_MISMATCH", "模板单位与登记指标不一致"),
    ],
)
def test_preflight_errors_remain_actionable_without_exposing_repository_data(code, text):
    class Repo:
        def preview(self, *_args):
            raise MetadataRepositoryError(422, code, "sensitive-internal-context")

    client, _, _ = make_client(repository=Repo())
    response = client.post(
        f"/api/iot/admin/v1/gateways/{GATEWAY_ID}/configuration/preview",
        json=body(),
        headers=auth_headers(csrf=True),
    )
    assert response.status_code == 422
    assert reason(response) == code
    assert text in response.json()["detail"]["message"]
    assert "sensitive-internal-context" not in response.text


def test_configuration_alias_is_rejected_as_an_unknown_field():
    client, calls, _ = make_client()
    path = f"/api/iot/admin/v1/gateways/{GATEWAY_ID}/configuration/preview"

    response = client.post(
        path,
        json={"configuration": configuration().model_dump(mode="json"), "expected_revision": 0},
        headers=auth_headers(csrf=True),
    )
    assert response.status_code == 422
    assert calls == []


@pytest.mark.parametrize(
    "patch",
    [
        {"password": "credential"},
        {"control_key": "credential"},
        {"desired": body()["desired"] | {"password": "credential"}},
        {"expected_revision": True},
    ],
)
def test_unknown_or_secret_fields_are_rejected_at_http_model_boundary(patch):
    client, _, _ = make_client()
    path = f"/api/iot/admin/v1/gateways/{GATEWAY_ID}/configuration/preview"

    response = client.post(path, json=body(**patch), headers=auth_headers(csrf=True))
    assert response.status_code == 422


def test_save_is_unavailable_without_published_template_validator_and_does_not_call_repository():
    client, calls, _ = make_client()
    path = f"/api/iot/admin/v1/gateways/{GATEWAY_ID}/configuration"

    response = client.post(
        path,
        json=body(),
        headers=auth_headers(csrf=True, idempotency="save-1"),
    )

    assert response.status_code == 503
    assert reason(response) == "PUBLISHED_TEMPLATE_VALIDATION_UNAVAILABLE"
    assert calls == []


def test_save_requires_csrf_before_template_validation():
    validator_calls = []

    def validator(desired, gateway_id):
        assert gateway_id == str(GATEWAY_ID)
        validator_calls.append(desired)
        return True

    client, calls, _ = make_client(published_template_validator=validator)
    path = f"/api/iot/admin/v1/gateways/{GATEWAY_ID}/configuration"

    assert client.post(path, json=body(), headers=auth_headers()).status_code == 403
    assert validator_calls == []
    assert calls == []


def test_save_requires_validator_confirmation_and_then_returns_pending_without_secrets():
    validator_calls = []

    def validator(desired, gateway_id):
        assert gateway_id == str(GATEWAY_ID)
        validator_calls.append(desired)
        return True

    client, calls, _ = make_client(published_template_validator=validator)
    path = f"/api/iot/admin/v1/gateways/{GATEWAY_ID}/configuration"
    response = client.post(
        path,
        json=body(),
        headers=auth_headers(csrf=True, idempotency="save-1"),
    )

    assert response.status_code == 200
    value = response.json()
    assert value["sync_status"] == "WAITING_DEVICE"
    assert value["device_applied"] is False
    assert value["application_status"] == "PENDING_NOT_APPLIED"
    assert "password" not in value and "control_key" not in value
    assert validator_calls == [configuration()]
    assert calls[0][0] == "save"
    assert calls[0][1:5] == (str(GATEWAY_ID), configuration(), 0, "save-1")
    assert len(calls[0][5]) == 36


def test_false_validator_blocks_save():
    client, calls, _ = make_client(published_template_validator=lambda desired, gateway_id: False)
    path = f"/api/iot/admin/v1/gateways/{GATEWAY_ID}/configuration"

    response = client.post(
        path,
        json=body(),
        headers=auth_headers(csrf=True, idempotency="save-1"),
    )
    assert response.status_code == 422
    assert reason(response) == "PUBLISHED_TEMPLATE_UNTRUSTED"
    assert calls == []


def test_missing_idempotency_key_is_rejected_before_repository_save():
    client, calls, _ = make_client(published_template_validator=lambda desired, gateway_id: True)
    path = f"/api/iot/admin/v1/gateways/{GATEWAY_ID}/configuration"

    response = client.post(path, json=body(), headers=auth_headers(csrf=True))
    assert response.status_code == 428
    assert reason(response) == "IDEMPOTENCY_KEY_REQUIRED"
    assert calls == []


def test_repository_domain_error_is_translated_without_raw_error_details():
    class Repo:
        def get(self, identifier):
            raise MetadataRepositoryError(
                409, "CONFIG_VERSION_CONFLICT", "internal SQL/detail must not escape"
            )

    client, _, _ = make_client(repository=Repo())
    path = f"/api/iot/admin/v1/gateways/{GATEWAY_ID}/configuration"
    response = client.get(path, headers=auth_headers())

    assert response.status_code == 409
    assert reason(response) == "CONFIG_VERSION_CONFLICT"
    assert "internal SQL" not in response.text
