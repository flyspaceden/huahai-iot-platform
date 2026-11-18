"""当前读数显式选择新只读入口；旧历史参数、范围和写入保持原样。"""
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
import pytest

from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.sensor_workspace_api import SensorWorkspaceRepository, install_sensor_workspace_routes


def test_latest_is_explicit_and_budgets_only_pond_current_reads():
    rows = [{"value": None, "quality": "SUSPECT", "control_eligible": False}]
    protected = Mock(return_value=rows)
    repo = SensorWorkspaceRepository(SimpleNamespace(_protected_rpc=protected))
    assert repo.observations("g", None, None, 200, None, "u", latest_only=True) is rows
    assert protected.call_args.args == (
        "telemetry.read", "SELECT admin_rpc.pond_channel_latest_telemetry(%s::uuid,%s::uuid,%s,%s)",
        ("u", "g", None, 200),
    )
    assert protected.call_args.kwargs == {"statement_timeout_ms": 6000}
    protected.reset_mock()
    assert repo.observations("g", None, None, 200, None, "u") is rows
    assert protected.call_args.args[1] == "SELECT admin_rpc.pond_channel_telemetry(%s::uuid,%s::uuid,%s,%s,%s,%s)"
    assert protected.call_args.args[2] == ("u", "g", None, None, 200, None)
    assert protected.call_args.kwargs == {"statement_timeout_ms": 6000}
    for since, until in ((0, None), (None, 0), (1, 2)):
        protected.reset_mock()
        assert repo.observations("g", "ch", since, 200, until, "u") is rows
        assert protected.call_args.kwargs == {"statement_timeout_ms": None}
        assert protected.call_args.args[2] == ("u", "g", "ch", since, 200, until)
    assert all("write" not in call.kwargs for call in protected.call_args_list)


@pytest.mark.parametrize("unit,since,until", [(None, None, None), ("u", 0, None), ("u", None, 0)])
def test_latest_rejects_missing_pond_or_mixed_history_before_rpc(unit, since, until):
    protected = Mock()
    repo = SensorWorkspaceRepository(SimpleNamespace(_protected_rpc=protected))
    with pytest.raises(MetadataRepositoryError) as caught:
        repo.observations("g", "ch", since, 200, until, unit, latest_only=True)
    assert caught.value.status_code == 422
    protected.assert_not_called()


def test_latest_permission_denial_propagates_without_empty_or_zero_substitute():
    error = MetadataRepositoryError(403, "SCOPE_FORBIDDEN", "无当前塘权限")
    repo = SensorWorkspaceRepository(SimpleNamespace(_protected_rpc=Mock(side_effect=error)))
    with pytest.raises(MetadataRepositoryError) as caught:
        repo.observations("g", None, None, 200, None, "u", latest_only=True)
    assert caught.value is error


def client(failure=None):
    app = FastAPI()
    calls = []

    def observations(*args, **kwargs):
        calls.append((args, kwargs))
        if failure is not None:
            raise MetadataRepositoryError(409, "DATABASE_OPERATION_REJECTED", "original") from failure
        return [{"value": None, "quality": "BAD", "source_type": "TEST_GENERATOR"}]

    install_sensor_workspace_routes(
        app, repository=SimpleNamespace(observations=observations),
        authenticated_dependency=Depends(lambda: SimpleNamespace(user=None)),
        write_dependency=Depends(lambda: SimpleNamespace(user=None)),
        api_error=lambda code, reason, message: HTTPException(code, {"reason_code": reason, "message": message}),
        success=lambda request, value: JSONResponse({"data": value}), require_pond_context=True,
    )
    return TestClient(app), calls


def test_route_default_history_and_explicit_latest_retain_identical_context():
    http, calls = client()
    gateway, unit = str(uuid4()), str(uuid4())
    path = "/api/iot/admin/v1/gateways/" + gateway + "/channel-telemetry"
    response = http.get(path, params={"unit_id": unit})
    assert response.status_code == 200
    assert calls[-1] == ((gateway, None, None, 200, None, unit), {})
    response = http.get(path, params={"unit_id": unit, "latest_only": "true"})
    assert response.status_code == 200 and response.json()["data"][0]["value"] is None
    assert calls[-1] == ((gateway, None, None, 200, None, unit), {"latest_only": True})
    response = http.get(path, params={"unit_id": unit, "channel_id": "ch", "since_ms": 1, "until_ms": 2})
    assert response.status_code == 200
    assert calls[-1] == ((gateway, "ch", 1, 200, 2, unit), {})
    before = len(calls)
    assert http.get(path, params={"unit_id": unit, "latest_only": "true", "since_ms": 0}).status_code == 422
    assert len(calls) == before


def test_read_budget_timeout_returns_temporary_failure_not_empty_or_zero():
    from psycopg.errors import QueryCanceled
    http, calls = client(QueryCanceled("statement timeout"))
    response = http.get("/api/iot/admin/v1/gateways/" + str(uuid4()) + "/channel-telemetry", params={"unit_id": str(uuid4()), "latest_only": "true"})
    assert response.status_code == 503
    assert response.json()["detail"] == {"reason_code": "TELEMETRY_QUERY_TIMEOUT", "message": "当前读数暂不可用，请稍后重试。"}
    assert "data" not in response.json() and len(calls) == 1
